"""One proposal queue for every kind of autonomous synthesis.

**The invariant this module exists to enforce: autonomous synthesis PROPOSES; the
human installs.** It is the flywheel's trust anchor — the system may notice
anything, and change nothing on its own.

Generalized from `skills/proposals.py`, which held exactly this shape for one kind
(synthesized skills). Six kinds now share it, because they share the property that
matters: each is a durable change to how the system will behave, inferred from
evidence rather than instructed.

## Why a queue rather than direct writes

The per-kind write policy is deliberate, not uniform:

- **Direct write** for facets, voice aspects, procedural priors, episodic/semantic
  memory. Reversible, decaying, low blast radius — a queue would cost more attention
  than the change is worth.
- **Direct write** for a lesson from an *explicit user correction*: the user just
  said it, so asking them to confirm it is noise.
- **Proposal** for a lesson *inferred* from consolidation or a run failure. This is a
  change from prior behaviour, where consolidation lessons wrote live — and it
  closes a real hole: a prompt injection that reached a transcript could otherwise
  become a standing instruction with no human in the loop.
- **Proposal, always** for skills, templates, and template diffs. These execute.

## Decision memory — the anti-nag machinery

A proposer that re-files a rejected suggestion trains the user to ignore the queue,
which destroys the queue's value faster than a wrong proposal does. So every
proposal carries a content fingerprint, and every proposer consults the decision
store *before* filing:

- a fingerprint matching a prior ACCEPTED or REJECTED decision is silently skipped;
- an exact duplicate of something PENDING **reinforces** it (a counter and a fresh
  timestamp) rather than inserting a second row;
- a rejected proposal is kept as a negative exemplar, with escalating cooldowns,
  because "no" is information worth keeping.

The resolve cascade (`resolve`) is the deterministic pre-LLM triage that decides
which of those four things is happening. It runs contradiction detection BEFORE the
reinforce shortcut, because near-identical text with opposite polarity ("always use
X" vs "never use X") must REPLACE, not reinforce — reinforcing it would average two
opposite instructions into one confident wrong one.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable

from personalclaw import record_files
from personalclaw.atomic_write import atomic_write
from personalclaw.learning.hygiene import MIN_EVIDENCE_DEFAULT, fingerprint
from personalclaw.record_ids import record_path

logger = logging.getLogger(__name__)

_DIRNAME = "proposals"
_DECISIONS_FILE = "decisions.json"
_EXCERPT_MAX = 4_000

#: Pending-queue cap. Beyond this the oldest expire — an unbounded queue is an
#: unread queue, and a proposal nobody will ever reach is worse than none.
MAX_PENDING = 100

#: Per-run cap on how many proposals one pass may file. A pass that files twenty
#: is not being thorough, it is being unreadable.
DEFAULT_QUOTA_PER_RUN = 5

#: Cosine bands for the resolve cascade. Below NEW it is a new thing; at or above
#: REINFORCE it is the same thing said again; between them it is a variant that
#: specializes its parent rather than replacing it.
SIM_NEW = 0.85
SIM_REINFORCE = 0.92
#: The subject guard: two statements about DIFFERENT subjects are never the same
#: proposal however similar their wording.
SIM_SUBJECT = 0.60

#: Re-propose cooldown after a rejection, in days, escalating per rejection.
_COOLDOWN_DAYS = (7, 30, 90, 365)


class Kind(str, Enum):
    """The proposal kinds. Closed, so a typo cannot invent an unlisted one.

    The three ``project_*`` kinds are the review's typed output: a self-updating
    project context that PROPOSES rather than writes, so a run's learnings reach the
    project's overview/ledger/inlined-file/skill only through the same human gate every
    other kind clears.

    ``KNOWLEDGE_DRAFT`` is the same bargain for
    the knowledge store: a gap-healing or schema-edit draft reaches
    ``workspace/knowledge`` only after a human accepts it. Before this kind existed the
    gap-healing template had no way to file one — ``enqueue`` SKIPS an unlisted kind and
    logs at debug — so the template wrote a TTL'd probe straight into the store instead,
    which is the self-citation anti-pattern the template's own doctrine warns about.

    ``PROMPT`` and ``AGENT`` are the prompt-card importer's other two
    typed outputs. A pasted card maps onto a ``PromptTemplate``, a ``WorkflowDef`` (already
    ``TEMPLATE``) or an ``AgentDefinition``, and each has to reach its own store through this
    gate — filing all three as ``TEMPLATE`` would label an agent "New template proposed" in
    the inbox and hand the wrong installer a payload it cannot write.
    """

    SKILL = "skill"
    LESSON_BATCH = "lesson_batch"
    TEMPLATE = "template"
    TEMPLATE_DIFF = "template_diff"
    RETIREMENT = "retirement"
    TIER_MIGRATION = "tier_migration"
    PROJECT_INSTRUCTION = "project_instruction"
    PROJECT_FILE = "project_file"
    PROJECT_SKILL = "project_skill"
    KNOWLEDGE_DRAFT = "knowledge_draft"
    PROMPT = "prompt"
    AGENT = "agent"


class Status(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    #: "later" — kept for the next pass rather than decided.
    DRAFT = "draft"
    SUPERSEDED = "superseded"


class Verdict(str, Enum):
    """The four outcomes of the deterministic resolve cascade."""

    NEW = "new"
    REINFORCE = "reinforce"
    REPLACE = "replace"
    MERGE = "merge"
    #: Not a cascade outcome but a gate one: a prior decision forbids re-filing.
    SKIP = "skip"


@dataclass
class ChangeManifest:
    """Why this change, and what it is predicted to fix.

    Validation is lenient-but-recording: a missing or thin manifest yields
    ``manifest_valid=False`` on the record and a warning in the inbox, never a
    hard reject. A proposal blocked for a metadata problem is a proposal the user
    never gets to judge, and the judgment is the point.
    """

    component: str = ""
    files: list[str] = field(default_factory=list)
    failure_pattern: str = ""
    evidence_refs: list[str] = field(default_factory=list)
    root_cause: str = ""
    # A prose description for most kinds; for a `template_diff` it carries the refiner's TYPED
    # ops list (the inbox's `_tier_for` reads exactly this to stamp a risk tier, and the accept
    # path applies it), so the type is honestly either.
    targeted_fix: str | list[dict[str, Any]] = ""
    predicted_fixes: list[str] = field(default_factory=list)
    risk_tasks: list[str] = field(default_factory=list)

    def issues(self) -> list[str]:
        """What's missing. Empty means complete."""
        missing = []
        if not self.component:
            missing.append("component")
        if not self.failure_pattern:
            missing.append("failure_pattern")
        if not self.evidence_refs:
            missing.append("evidence_refs")
        if not self.root_cause:
            missing.append("root_cause")
        if not self.targeted_fix:
            missing.append("targeted_fix")
        return missing

    def is_valid(self) -> bool:
        return not self.issues()


@dataclass
class Proposal:
    """One pending, human-reviewable change."""

    id: str
    kind: str
    title: str
    body: str
    target: str = ""
    fingerprint: str = ""
    status: str = Status.PENDING.value
    created_at: str = ""
    updated_at: str = ""
    #: How many times this exact content has been independently observed. The
    #: evidence floor (``MIN_EVIDENCE_DEFAULT``) applies to INFERRED proposals.
    reinforcements: int = 1
    #: A variant links to the proposal it narrows rather than merging into it —
    #: merging would lose the distinction that made it worth filing.
    specializes: str = ""
    supersedes: str = ""
    #: "human" outranks "inferred" in scoring and decays slower: a correction the
    #: user actually made is gold, a pattern the system noticed is a hypothesis.
    provenance: str = "inferred"
    source_cadence: str = ""
    session_key: str = ""
    run_id: str = ""
    #: FENCED excerpt of the driving evidence — review-only, never executable.
    source_excerpt: str = ""
    evidence_refs: list[str] = field(default_factory=list)
    #: The captures this was compiled from, by their identities in the learning log
    #: (``StagingEntry.uid``), which are theirs in every home the proposal and they reach.
    staging_refs: list[str] = field(default_factory=list)
    change_manifest: dict[str, Any] = field(default_factory=dict)
    manifest_valid: bool = True
    manifest_issues: list[str] = field(default_factory=list)
    #: Labeled "correlated" unless a causal link was actually established. A
    #: proposal that claims causation from co-occurrence is a confident lie.
    evidence_strength: str = "correlated"
    confidence: float = 0.0
    tags: list[str] = field(default_factory=list)
    #: The Loop-2 gate's ``{before, after, pin}`` for this change
    #: (:mod:`personalclaw.evals.gate`). EMPTY means no gate run stands behind this proposal,
    #: which the card renders as "ungated" — never as a zero score, and never as a reason to
    #: refuse the accept. `accept` deliberately does not read this field: a gate that could
    #: block would stop a user shipping a change because the *gate* broke.
    gate: dict[str, Any] = field(default_factory=dict)
    #: The local A/B replay harness's ``{cases, candidate_mean, baseline_mean, verdict}`` for
    #: this change (:mod:`personalclaw.learning.replay`). A SECOND evidence field beside
    #: ``gate`` rather than a reuse of it: the gate measures the candidate against the shipped
    #: scenario library, this measures it against turns from the user's OWN captured sessions,
    #: and writing both into one field would leave the card unable to say which corpus a number
    #: came from. Same contract in every other respect — EMPTY renders as "not replayed", never
    #: as a zero score, and ``accept`` deliberately does not read it. A ``regressed`` verdict is
    #: a sentence on the card and nothing more; see :func:`replay.attach`.
    replay: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self) -> dict:
        """The compact list view — no full body."""
        return {
            "id": self.id,
            "kind": self.kind,
            "title": self.title,
            "target": self.target,
            "status": self.status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "reinforcements": self.reinforcements,
            "provenance": self.provenance,
            "confidence": self.confidence,
            "evidence_strength": self.evidence_strength,
            "manifest_valid": self.manifest_valid,
            "manifest_issues": self.manifest_issues,
            "specializes": self.specializes,
            "gate": dict(self.gate),
            "replay": dict(self.replay),
            "body_preview": self.body[:280],
        }


@dataclass
class Decision:
    """A remembered accept/reject, keyed by fingerprint.

    Rejections are kept, not deleted. A store that forgets its rejections re-files
    the same suggestion forever, and the user's only defence is to stop reading.
    """

    fingerprint: str
    verdict: str  # accepted | rejected
    kind: str
    title: str
    decided_at: str
    rejections: int = 0
    cooldown_until: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


def content_fingerprint(kind: str, target: str, body: str) -> str:
    """Order-independent fingerprint of (kind, target, normalized body).

    The target is part of it because the same advice about two different templates
    is two proposals; the body is normalized (via ``hygiene.fingerprint``) so a
    reflowed paragraph is recognised as the same content rather than as a new one.
    """
    return fingerprint(f"{kind}\x1f{target}\x1f{body}")


# ── Storage ──


def _dir() -> Path:
    """Resolve the config dir dynamically so a test repointing it is honored.

    A module-level ``from ... import config_dir`` would bind the original and leak
    writes into the real home — the mistake the skills queue documents.
    """
    from personalclaw.config.loader import config_dir

    return Path(config_dir()) / "learning" / _DIRNAME


def _path(proposal_id: object) -> Path:
    """The ONE expression turning a proposal id into a file in this store.

    ``proposal_id`` reaches here from ``/api/learning/proposals/{id}`` unvalidated, and
    the six sites that used to inline ``_dir() / f"<pid>.json"`` gave a traversal both a
    read and an ``unlink`` outside the home (#459). :func:`record_path` raises
    ``UnsafeRecordId`` — deliberately not a ``ValueError``, so ``_load``'s
    ``except (OSError, ValueError, TypeError)`` cannot turn the refusal back into the
    ``404`` that made this class look validated.
    """
    return record_path(_dir(), proposal_id, kind="proposal_id")


def _decisions_path() -> Path:
    return _dir() / _DECISIONS_FILE


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_decisions(*, strict: bool = False) -> dict[str, Decision]:
    """Every accept and reject remembered, by the content's fingerprint. A file that cannot be
    read holds none for a lookup (the read keeps a copy of it and says so once); a write reads it
    *strict*, and is refused with ``record_files.Unreadable`` rather than replace every decision
    and cooldown it could not read with its one."""
    try:
        raw = record_files.read(_decisions_path(), dict)
    except record_files.Unreadable:
        if strict:
            raise
        return {}
    out: dict[str, Decision] = {}
    for fp, data in (raw or {}).items():
        try:
            out[str(fp)] = Decision(**data)
        except (TypeError, ValueError):
            continue
    return out


def save_decisions(decisions: dict[str, Decision]) -> None:
    try:
        atomic_write(
            _decisions_path(),
            json.dumps({fp: d.to_dict() for fp, d in decisions.items()}, indent=2),
        )
    except OSError:
        logger.debug("decision store write failed", exc_info=True)


def record_decision(prop: Proposal, verdict: str) -> None:
    """Remember an accept/reject so the same content is never re-filed.

    A repeat rejection escalates the cooldown rather than resetting it: the second
    "no" to the same idea means more than the first.
    """
    decisions = load_decisions(strict=True)
    existing = decisions.get(prop.fingerprint)
    rejections = (existing.rejections if existing else 0) + (1 if verdict == "rejected" else 0)
    cooldown = 0.0
    if verdict == "rejected":
        days = _COOLDOWN_DAYS[min(rejections, len(_COOLDOWN_DAYS)) - 1]
        cooldown = time.time() + days * 86400
    decisions[prop.fingerprint] = Decision(
        fingerprint=prop.fingerprint,
        verdict=verdict,
        kind=prop.kind,
        title=prop.title,
        decided_at=_now(),
        rejections=rejections,
        cooldown_until=cooldown,
    )
    save_decisions(decisions)


def _load(pid: str) -> Proposal | None:
    try:
        data = json.loads(_path(pid).read_text(encoding="utf-8"))
        return Proposal(**data)
    except (OSError, ValueError, TypeError):
        return None


def _save(prop: Proposal) -> bool:
    try:
        atomic_write(_path(prop.id), json.dumps(prop.to_dict(), indent=2))
        return True
    except OSError:
        logger.debug("proposal write failed", exc_info=True)
        return False


def _all() -> list[Proposal]:
    d = _dir()
    if not d.is_dir():
        return []
    out: list[Proposal] = []
    for p in sorted(d.glob("*.json")):
        if p.name == _DECISIONS_FILE:
            continue
        try:
            out.append(Proposal(**json.loads(p.read_text(encoding="utf-8"))))
        except (OSError, ValueError, TypeError):
            continue
    return out


def list_pending(kind: str = "") -> list[Proposal]:
    """Pending proposals, newest first."""
    props = [p for p in _all() if p.status == Status.PENDING.value]
    if kind:
        props = [p for p in props if p.kind == kind]
    props.sort(key=lambda r: r.created_at, reverse=True)
    return props


def get(pid: str) -> Proposal | None:
    return _load(pid)


#: The parts of a proposal a producer wrote in words: what a reader is shown masked (:func:`shown`).
SHOWN_TEXT = ("title", "body", "source_excerpt")


def shown(prop: Proposal) -> dict[str, Any]:
    """*prop* as a read hands it out: :meth:`Proposal.to_dict`, its words masked for display
    (``security.redact_for_display``), as every other view of what an agent wrote is.

    A producer files its title, body and excerpt as written, and an excerpt quotes what the
    proposal was learned from, often your own message. The record keeps them whole, since accepting
    one installs what it says; a read never shows a credential in them. The change manifest and the
    reasons it failed validation carry the producer's words too, so they are masked value by value.
    """
    from personalclaw.security import redact_for_display, redact_values_for_display

    out = prop.to_dict()
    for key in SHOWN_TEXT:
        out[key] = redact_for_display(str(out.get(key) or ""))
    out["change_manifest"] = redact_values_for_display(out.get("change_manifest") or {})
    out["manifest_issues"] = [redact_for_display(str(i)) for i in out.get("manifest_issues") or []]
    return out


def newest_gate_for_target(target: str) -> dict | None:
    """The most recent gate report attached to ANY proposal for ``target``, or ``None``.

    The Loop-2 column: the Learning tab's per-subject row shows the newest gate
    verdict a change to this subject earned, whatever became of the proposal — an
    accepted change's gate run is exactly the "before" the field trend is measured
    against, so pending-only would hide the row's most load-bearing entry.
    """
    best: Proposal | None = None
    for p in _all():
        if p.target != target or not p.gate:
            continue
        if best is None or p.created_at > best.created_at:
            best = p
    return dict(best.gate) if best is not None else None


# ── The resolve cascade ──


def _polarity(text: str) -> int:
    """Crude negation polarity: -1 negated, +1 otherwise.

    Deliberately lexical and zero-cost. It only has to catch the case that matters
    — "always X" vs "never X" — and it runs on every write, so an LLM call here
    would tax the whole pipeline for a distinction a word list resolves.
    """
    lowered = f" {text.lower()} "
    negations = (
        " never ",
        " don't ",
        " do not ",
        " avoid ",
        " stop ",
        " no longer ",
        " not ",
        " without ",
    )
    return -1 if any(n in lowered for n in negations) else 1


#: Words that carry no subject information. Stripped before taking the subject span
#: because they are exactly what shifts when a statement is negated: "always use uv"
#: vs "always never use uv" have different first-two-words but the SAME subject, and
#: measuring showed that shift silently defeated contradiction detection — the pair
#: resolved as NEW, so two opposite instructions both stayed pending.
_SUBJECT_STOPWORDS = frozenset(
    {
        "a",
        "always",
        "an",
        "avoid",
        "dont",
        "don't",
        "do",
        "never",
        "no",
        "not",
        "prefer",
        "should",
        "stop",
        "the",
        "to",
        "use",
        "using",
        "we",
        "you",
    }
)


def _subject_span(text: str) -> str:
    """The first two CONTENT words — a cheap stand-in for "what is this about".

    Polarity and modal words are stripped first, so negating a statement does not
    change its subject. Without that, the guard meant to prevent cross-subject
    matches instead prevented same-subject contradiction detection.
    """
    words = [w.strip(".,;:!?\"'") for w in (text or "").lower().split()]
    content = [w for w in words if w and w not in _SUBJECT_STOPWORDS]
    return " ".join(content[:2])


def _numbers(text: str) -> set[str]:
    return {tok for tok in (text or "").replace(",", " ").split() if tok.replace(".", "").isdigit()}


#: How similar two statements must be before a NUMBER difference counts as a
#: contradiction rather than as two unrelated facts. Four distinct
#: lessons that merely contained different digits ("… number 0 about topic0" vs
#: "… number 1 about topic1") scored 0.6 similarity and were all judged
#: contradictory, so each replaced the last and the queue collapsed to ONE row.
#: Polarity needs no such guard — a negation barely moves the tokens, which is
#: exactly why it must be caught at low similarity.
_NUMBER_CONFLICT_MIN_SIM = 0.75


def contradicts(a: str, b: str) -> bool:
    """True if two statements assert opposite things about the same subject.

    Checked BEFORE the reinforce shortcut. Near-identical wording with flipped
    polarity is the dangerous case: reinforcing "always use X" with "never use X"
    would produce one confidently wrong instruction out of two correct ones.
    """
    if _subject_span(a) != _subject_span(b):
        return False
    if _polarity(a) != _polarity(b):
        return True
    na, nb = _numbers(a), _numbers(b)
    if not (na and nb and na != nb):
        return False
    # Same subject, same polarity, different numbers — a conflict only if the rest
    # of the statement is substantially the same. Otherwise two unrelated facts
    # that happen to mention different quantities would supersede each other.
    return _similarity(a, b) >= _NUMBER_CONFLICT_MIN_SIM


def _similarity(a: str, b: str) -> float:
    """Token-overlap similarity in [0, 1].

    Jaccard rather than embeddings: the cascade runs on EVERY proposal write, so it
    must not depend on an embedder being configured — the no-embedder path is a
    supported configuration, and a cascade that silently degrades to "everything is
    new" there would fill the queue with duplicates exactly where nobody notices.
    """
    ta = set((a or "").lower().split())
    tb = set((b or "").lower().split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def resolve(candidate: Proposal, existing: list[Proposal]) -> tuple[Verdict, Proposal | None]:
    """Decide what this candidate IS relative to what's already pending.

    Returns the verdict and the row it applies to (None for NEW). Deterministic and
    LLM-free, so it can run on every write.
    """
    best: Proposal | None = None
    best_sim = 0.0
    for other in existing:
        if other.kind != candidate.kind or other.status != Status.PENDING.value:
            continue
        # A different target is a different proposal, full stop. The same advice
        # about two templates is two changes to make, and the fingerprint already
        # includes the target — comparing bodies across targets would let one
        # template's fix silently supersede another's.
        if other.target != candidate.target:
            continue
        if other.fingerprint == candidate.fingerprint:
            return Verdict.REINFORCE, other
        # Contradiction is checked on SUBJECT match, not on similarity rank, and
        # before any threshold. "always use uv …" vs "always avoid uv …"
        # scores 0.80 by token overlap — below SIM_NEW — so a similarity-gated
        # check would file the opposite instruction as a NEW proposal and leave
        # both pending. Negation barely changes the tokens but completely changes
        # the meaning, which is what makes overlap the wrong gate here.
        if contradicts(candidate.body, other.body):
            return Verdict.REPLACE, other
        sim = _similarity(candidate.body, other.body)
        if sim > best_sim:
            best_sim, best = sim, other

    if best is None or best_sim < SIM_NEW:
        return Verdict.NEW, None

    if _subject_span(candidate.body) != _subject_span(best.body):
        return Verdict.NEW, None

    if best_sim >= SIM_REINFORCE:
        return Verdict.REINFORCE, best
    return Verdict.MERGE, best


# ── Filing ──


def _prior_decision_blocks(fp: str, decisions: dict[str, Decision]) -> str:
    """Why a prior decision forbids re-filing this, or "" if it doesn't."""
    prior = decisions.get(fp)
    if prior is None:
        return ""
    if prior.verdict == "accepted":
        return "already accepted"
    if prior.cooldown_until and time.time() < prior.cooldown_until:
        return f"rejected {prior.rejections}x, cooling down"
    return "previously rejected"


def enqueue(
    *,
    kind: str,
    title: str,
    body: str,
    target: str = "",
    provenance: str = "inferred",
    source_cadence: str = "",
    session_key: str = "",
    run_id: str = "",
    source_excerpt: str = "",
    evidence_refs: list[str] | None = None,
    staging_refs: list[str] | None = None,
    change_manifest: ChangeManifest | dict | None = None,
    evidence_strength: str = "correlated",
    confidence: float = 0.0,
    tags: list[str] | None = None,
    occurrences: int = 0,
    min_evidence: int = MIN_EVIDENCE_DEFAULT,
) -> tuple[Verdict, Proposal | None]:
    """File a proposal, honoring decision memory and the resolve cascade.

    Returns ``(verdict, proposal)``. A SKIP means a prior decision forbids it and
    nothing was written — the caller should treat that as success, not failure:
    not nagging is the feature.

    The evidence floor applies to INFERRED proposals only. A human correction is
    evidence by itself; requiring three occurrences of it would mean ignoring the
    user twice before listening.

    Refused first, for the work of an Incognito or Temporary chat (``lasting_work.Refused``): a
    proposal is kept after the chat, and what is accepted of it is read by every chat's model.
    """
    from personalclaw import lasting_work

    lasting_work.refuse(lasting_work.PROPOSAL, lasting_work.CREATE)
    if not (kind and title and body):
        return Verdict.SKIP, None
    try:
        Kind(kind)
    except ValueError:
        logger.debug("unknown proposal kind %r", kind)
        return Verdict.SKIP, None

    if provenance != "human" and occurrences and occurrences < max(1, min_evidence):
        logger.debug(
            "proposal below evidence floor (%d < %d): %s", occurrences, min_evidence, title
        )
        return Verdict.SKIP, None

    fp = content_fingerprint(kind, target, body)
    decisions = load_decisions()
    blocked = _prior_decision_blocks(fp, decisions)
    if blocked:
        logger.info("skipping re-file of %r (%s)", title, blocked)
        return Verdict.SKIP, None

    manifest = change_manifest
    if isinstance(manifest, ChangeManifest):
        issues = manifest.issues()
        manifest_dict = asdict(manifest)
    elif isinstance(manifest, dict) and manifest:
        try:
            issues = ChangeManifest(**manifest).issues()
        except (TypeError, ValueError):
            issues = ["malformed"]
        manifest_dict = manifest
    else:
        manifest_dict, issues = {}, []
        if kind in (Kind.TEMPLATE_DIFF.value, Kind.SKILL.value):
            issues = ["missing"]

    fenced = ""
    if source_excerpt:
        try:
            from personalclaw.security import fence_untrusted

            fenced = fence_untrusted(source_excerpt[:_EXCERPT_MAX], source=f"{kind}-evidence")
        except Exception:
            fenced = ""  # fencing failure must never block the proposal

    now = _now()
    candidate = Proposal(
        id="",
        kind=kind,
        title=title,
        body=body,
        target=target,
        fingerprint=fp,
        created_at=now,
        updated_at=now,
        provenance=provenance,
        source_cadence=source_cadence,
        session_key=session_key,
        run_id=run_id,
        source_excerpt=fenced,
        evidence_refs=list(evidence_refs or []),
        staging_refs=list(staging_refs or []),
        change_manifest=manifest_dict,
        manifest_valid=not issues,
        manifest_issues=issues,
        evidence_strength=evidence_strength,
        confidence=float(confidence),
        reinforcements=max(1, int(occurrences or 1)),
        tags=list(tags or []),
    )

    existing = _all()
    verdict, match = resolve(candidate, existing)

    if verdict is Verdict.REINFORCE and match is not None:
        match.reinforcements += 1
        match.updated_at = now
        from personalclaw.learning.template_install import keep_single_valued

        # A single-valued tag (a template's name, the workflow a path was mined from) keeps the
        # value it was filed with.
        match.tags = keep_single_valued(match.tags, candidate.tags)
        # Human provenance wins on merge: a pattern later confirmed by the user is
        # human-originated from then on, and outranks inferred rows accordingly.
        if provenance == "human":
            match.provenance = "human"
        _save(match)
        return Verdict.REINFORCE, match

    candidate.id = f"{kind}-{fp[:12]}"

    if verdict is Verdict.REPLACE and match is not None:
        candidate.supersedes = match.id
        match.status = Status.SUPERSEDED.value
        match.updated_at = now
        _save(match)
        # A superseded proposal can never be acted on — it no longer appears in the
        # queue — so its inbox row has to be resolved here. Found by driving the real
        # dev home: the row sat PENDING forever, claiming attention for a decision
        # the user could not reach from any surface.
        _resolve_inbox_item(match.id, "dismissed")
    elif verdict is Verdict.MERGE and match is not None:
        # A variant SPECIALIZES its parent rather than merging into it — merging
        # would erase the narrower case that justified filing it.
        candidate.specializes = match.id

    if len(existing) >= MAX_PENDING:
        _expire_oldest(existing)

    if not _save(candidate):
        return Verdict.SKIP, None
    logger.info("Queued %s proposal %s (%s)", kind, candidate.id, verdict.value)
    _surface_in_inbox(candidate)
    if verdict is Verdict.REPLACE:
        prune_superseded()
    return verdict, candidate


#: How many superseded records to keep. They are the supersession lineage — "what
#: did this replace" — so they cannot be deleted on sight, but they are also never
#: actionable, so an unbounded pile is pure disk growth.
_SUPERSEDED_KEEP = 50


def prune_superseded(keep: int = _SUPERSEDED_KEEP) -> int:
    """Drop the oldest superseded records beyond *keep*. Returns how many went.

    Found by driving the real dev home: a REPLACE left its predecessor's file on
    disk with no path that ever removes it. Lineage is worth keeping, an unbounded
    pile is not.
    """
    superseded = sorted(
        (p for p in _all() if p.status == Status.SUPERSEDED.value),
        key=lambda p: p.updated_at or p.created_at,
    )
    removed = 0
    for prop in superseded[: max(0, len(superseded) - max(0, keep))]:
        try:
            (_path(prop.id)).unlink()
            removed += 1
        except OSError:
            logger.debug("superseded prune failed for %s", prop.id, exc_info=True)
    if removed:
        logger.info("pruned %d superseded proposal record(s)", removed)
    return removed


def _expire_oldest(existing: list[Proposal]) -> None:
    """Drop the oldest pending proposal to make room.

    Oldest rather than newest: a proposal that has waited longest without a
    decision is the one the user is least likely to ever act on.
    """
    pending = sorted(
        (p for p in existing if p.status == Status.PENDING.value), key=lambda p: p.created_at
    )
    if not pending:
        return
    victim = pending[0]
    try:
        _path(victim.id).unlink()
        logger.info("proposal queue full; expired oldest %s", victim.id)
    except OSError:
        logger.debug("proposal expiry failed", exc_info=True)
        return
    # Its Inbox row and its notification go with it: a row whose proposal is gone would wait on
    # an answer nothing can take.
    _resolve_inbox_item(victim.id, "dismissed")


# ── Inbox surfacing ──

_KIND_LABELS = {
    Kind.SKILL.value: "New skill proposed",
    Kind.LESSON_BATCH.value: "Lessons to review",
    Kind.TEMPLATE.value: "New template proposed",
    Kind.TEMPLATE_DIFF.value: "Template change proposed",
    Kind.RETIREMENT.value: "Something to retire",
    Kind.TIER_MIGRATION.value: "Move to a different tier",
    Kind.PROJECT_INSTRUCTION.value: "Project instruction proposed",
    Kind.PROJECT_FILE.value: "Project context update proposed",
    Kind.PROJECT_SKILL.value: "Project skill proposed",
    Kind.KNOWLEDGE_DRAFT.value: "Knowledge entry drafted for review",
    Kind.PROMPT.value: "New prompt proposed",
    Kind.AGENT.value: "New agent proposed",
}

# Totality, asserted at import rather than trusted: a new `Kind` with no label would surface
# in the inbox as the generic "Proposal", which reads like a bug the user cannot explain.
_unlabelled = {k.value for k in Kind} - set(_KIND_LABELS)
if _unlabelled:  # pragma: no cover - import-time guard
    raise RuntimeError(f"proposal kinds without an inbox label: {sorted(_unlabelled)}")


#: How much of a proposal's body its Inbox row carries as the preview: the row is copied into the
#: log and the digest, and the whole body is the proposal's own read.
PREVIEW_CHARS = 2000


def _preview(text: str) -> str:
    """*text* up to :data:`PREVIEW_CHARS`, cut at the last paragraph break before it (else a line
    break), never inside a mask."""
    from personalclaw.textfmt import cut_outside_masks

    if len(text) <= PREVIEW_CHARS:
        return text
    head = text[:PREVIEW_CHARS]
    for brk in ("\n\n", "\n"):
        at = head.rfind(brk)
        if at >= PREVIEW_CHARS // 2:
            head = head[:at]
            break
    return head[: cut_outside_masks(text, len(head))].rstrip() + "\n\n…"


def _surface_in_inbox(prop: Proposal) -> None:
    """Raise the proposal as a durable inbox item.

    A proposal is a standing request: it waits until the user decides. Best-effort —
    surfacing must never fail the enqueue, because the proposal still exists in its
    own store and the Proposal Inbox reads from there.
    """
    try:
        from personalclaw.inbox import ItemKind, emit_attention_item

        state = None
        try:
            from personalclaw.inbox_providers.native_source import get_dashboard_state

            state = get_dashboard_state()
        except Exception:
            logger.debug("proposal inbox surface: no dashboard state", exc_info=True)

        # The row carries the proposals-contract payload, so approving it dispatches through the
        # ONE proposals contract (`apply.skill_promotion` → this module's `accept`) instead
        # of the inbox handler hard-wiring this queue by name. `refs["learning_proposal"]`
        # stays for the existing readers — the contract is additive, not a replacement.
        from personalclaw.learning.cards import card_for
        from personalclaw.proposals_contract import REFS_KEY, Proposal
        from personalclaw.security import redact_for_display

        # The row leads with what the proposal asks (`learning.cards`): its headline is the
        # row's title and the bell's, and its kind's label is the tag, which a notification's body
        # opens with ("New template proposed · 5 steps: …"). Every copy is masked as the
        # proposal's own read is: the row's text is copied into its notification, the log and the
        # digest, and accepting goes through the stored proposal, never this copy
        # (`editable=False`).
        card = card_for(prop)
        label = card["label"]
        headline = card["headline"] or redact_for_display(prop.title or "") or label
        line = " · ".join(part for part in (label, card["detail"]) if part)
        payload = Proposal(
            title=headline,
            preview=_preview(redact_for_display(prop.body or prop.title or "")),
            preview_kind="text",
            provenance="learning",
            editable=False,
            apply={"skill_promotion": {"pid": prop.id}},
        )
        emit_attention_item(
            state,
            source="learning",
            kind="proposal",
            item_kind=ItemKind.PROPOSAL.value,
            title=headline,
            body=line,
            refs={
                "learning_proposal": prop.id,
                "session": prop.session_key,
                "card": card,
                REFS_KEY: payload.to_dict(),
            },
            dedup_key=f"learning_proposal:{prop.id}",
        )
    except Exception:
        logger.debug("proposal inbox surface failed", exc_info=True)


def _inbox_rows(pid: str) -> tuple[Any, Any, list[Any]]:
    """The dashboard state, the Inbox store and the proposal's rows in it. The LIVE store when the
    service is running: the running InboxService holds items in memory and never re-reads the
    file, so writing only to disk would leave the row visible in the UI until a restart."""
    from personalclaw.inbox import InboxStore, live_store

    state = None
    try:
        from personalclaw.inbox_providers.native_source import get_dashboard_state

        state = get_dashboard_state()
    except Exception:
        state = None

    store = live_store(state) if state is not None else None
    if store is None:
        store = InboxStore()
        store.load()
    return state, store, [i for i in store.items.values() if i.refs.get("learning_proposal") == pid]


def _resolve_inbox_item(pid: str, status: str) -> None:
    """Move the proposal's inbox item to a terminal status once decided.

    Without this the row claims attention forever for work already done.
    """
    try:
        from personalclaw.inbox import set_item_status

        state, store, rows = _inbox_rows(pid)
        set_item_status(state, store, rows, status)
    except Exception:
        logger.debug("proposal inbox resolve failed", exc_info=True)


# ── Decide ──


def _audit(operation: str, prop: Proposal, outcome: str) -> None:
    """SEL-audit an accept/reject, like a skill install.

    Accepting a proposal installs autonomously-authored behaviour. That is exactly
    the class of act the security event log exists to make reviewable after the
    fact, so it is audited whether the decision came from the UI, the API, or chat.
    """
    try:
        from personalclaw.sel import SecurityEvent, sel

        sel().log(
            SecurityEvent(
                event_id=os.urandom(8).hex(),
                timestamp=_now(),
                event_type="api_access",
                caller_identity=prop.session_key or os.environ.get("USER", "owner"),
                agent="personalclaw",
                source="dashboard",
                operation=operation,
                outcome=outcome,
                resources=f"{prop.kind}:{prop.id} target={prop.target or '-'}",
                metadata={
                    "kind": prop.kind,
                    "provenance": prop.provenance,
                    "reinforcements": prop.reinforcements,
                    "fingerprint": prop.fingerprint,
                },
            )
        )
    except Exception:
        logger.debug("proposal SEL audit failed", exc_info=True)


def reject(pid: str, *, actor: str = "user") -> bool:
    """Reject a proposal and REMEMBER it. Returns True if it existed.

    The remembering is the point: the record outlives the row, so the same content
    is skipped rather than re-filed on the next pass.

    ``actor`` is gated for a subtler reason than accepting: an agent that could
    reject would clear its own bad proposals out of the queue before a human ever
    read them — and the rejection exemplars the flywheel learns from would silently stop
    accumulating. Returns False on a refusal rather than raising, matching the
    not-found path: a caller that cannot reject and a row that does not exist are
    the same outcome from the caller's side.
    """
    from personalclaw.learning.inbox import require_human

    prop = _load(pid)
    if prop is None:
        return False
    gate = require_human(action="reject", actor=actor, status=prop.status)
    if not gate.allowed:
        _audit("learning_proposal_reject", prop, "blocked")
        logger.warning("Blocked %s reject of %s: %s", actor, pid, gate.reason)
        return False
    prop.status = Status.REJECTED.value
    prop.updated_at = _now()
    record_decision(prop, "rejected")
    try:
        _path(pid).unlink()
    except OSError:
        logger.debug("proposal delete failed", exc_info=True)
    _resolve_inbox_item(pid, "dismissed")
    _audit("learning_proposal_reject", prop, "rejected")
    logger.info("Rejected %s proposal %s", prop.kind, pid)
    return True


def attach_gate(pid: str, report: dict) -> bool:
    """Persist a Loop-2 gate report onto a PENDING proposal. Returns True if it landed.

    The proposal file is the read surface — the inbox row and the detail view both project from
    it — so persisting here is what lets the card render ``{before, after, pin}`` without
    re-running a gate that costs money. Overwrites any prior report on purpose: a re-run over a
    newer library or a rebound model is the CURRENT evidence, and keeping a stale pair beside it
    would make the card ambiguous about which numbers describe the change.

    Deliberately does not touch ``status`` or ``updated_at``: a measurement is not a decision,
    and bumping the timestamp would re-sort a queue for something the user did not do.
    """
    prop = _load(pid)
    if prop is None:
        return False
    prop.gate = dict(report or {})
    return _save(prop)


def attach_replay(pid: str, report: dict) -> bool:
    """Persist a replay report onto a PENDING proposal. Returns True if it landed.

    The sibling of :func:`attach_gate`, with the same three deliberate properties and the same
    reasons: the proposal file is the read surface so the card can render the A/B without
    re-spending on a replay; a re-run OVERWRITES because the newer measurement over a newer
    capture corpus is the CURRENT evidence and keeping a stale pair beside it makes the card
    ambiguous; and neither ``status`` nor ``updated_at`` moves, because a measurement is not a
    decision.

    It is emphatically NOT a gate. Nothing in :func:`accept` reads ``replay``, so a
    ``regressed`` verdict cannot refuse an accept — the human reads the sentence and decides.
    ``test_a_regressed_verdict_still_accepts`` is the regression that keeps it that way.
    """
    prop = _load(pid)
    if prop is None:
        return False
    prop.replay = dict(report or {})
    return _save(prop)


def defer(pid: str) -> bool:
    """ "Later" — keep the row as a DRAFT for the next pass, decide nothing.

    Deliberately records NO decision: a deferral is not a rejection, and treating
    it as one would suppress a proposal the user meant to revisit.
    """
    prop = _load(pid)
    if prop is None:
        return False
    prop.status = Status.DRAFT.value
    prop.updated_at = _now()
    return _save(prop)


def withdraw_compiled(uids: Iterable[str]) -> list[tuple[str, list[str]]]:
    """Withdraw every proposal compiled from a capture *uids* names (its ``staging_refs``), as a
    deleted chat's captures leave the learning log. Returns, for each one still waiting (pending,
    or deferred to the next pass), its marker on the captures it holds
    (:func:`personalclaw.learning.staging.compiled_by`) and the other captures it was compiled
    from, which the caller gives back to the queue where that batch still holds them
    (``StagingStore.release``), so the next batch pass files them again without the deleted
    chat's. A record that is not waiting gives nothing back: a superseded one, kept for lineage,
    names captures its replacement may hold, and a decided one's were decided.

    Withdrawn, not rejected: nobody decided against the rest of the batch, so no decision is
    recorded and its content may be filed again. The proposal's file goes, whatever its status, and
    its Inbox row is dismissed with the row's copy of the body (its preview) cleared first, so the
    gone capture's words leave the Inbox at once rather than when dismissed rows age out. Called
    on the gateway's loop by a chat's delete, which its caller audits, so it writes no security
    log row of its own.
    """
    from personalclaw.learning.staging import compiled_by

    gone = {str(u) for u in uids if u}
    if not gone:
        return []
    waiting = {Status.PENDING.value, Status.DRAFT.value}
    given: list[tuple[str, list[str]]] = []
    for prop in _all():
        refs = [str(ref) for ref in prop.staging_refs]
        if gone.isdisjoint(refs):
            continue
        if prop.status in waiting:
            given.append((compiled_by(prop.id), [ref for ref in refs if ref and ref not in gone]))
        try:
            _path(prop.id).unlink()
        except OSError:
            logger.warning("could not remove learning proposal %s", prop.id, exc_info=True)
        _withdraw_inbox_item(prop.id)
    return given


def withdraw_sessions(spelled: Callable[[str], bool]) -> list[str]:
    """Withdraw every proposal still waiting that was learned from a chat *spelled* names (its
    ``session_key``), as a deleted chat leaves. Returns the ids withdrawn.

    A proposal quotes the chat it was learned from, in its title, body and excerpt, so deleting
    the chat takes what is still waiting on your answer with it, its Inbox row and that row's
    notification text too (:func:`_withdraw_inbox_item`). Withdrawn, not rejected: you decided
    nothing. A decided proposal is the record of your decision and stays. Called on the gateway's
    loop by a chat's delete, which its caller audits, as :func:`withdraw_compiled` is.
    """
    waiting = {Status.PENDING.value, Status.DRAFT.value}
    gone: list[str] = []
    for prop in _all():
        if prop.status not in waiting or not prop.session_key or not spelled(prop.session_key):
            continue
        try:
            _path(prop.id).unlink()
        except OSError:
            logger.warning("could not remove learning proposal %s", prop.id, exc_info=True)
            continue
        _withdraw_inbox_item(prop.id)
        gone.append(prop.id)
    return gone


#: What a withdrawn proposal's notification says in place of the words it copied from its row.
WITHDRAWN_NOTE = "Withdrawn: a chat it was learned from was deleted."


def withdrawn_words(rows: Iterable[Any]) -> dict[str, tuple[str, str]]:
    """Give each withdrawn proposal's Inbox row in *rows* the kind's label as its title and
    :data:`WITHDRAWN_NOTE` as its body, its card blanked to that label, and return each row's new
    words for its notifications (``DashboardState.retext_item_notifications``).

    The label, never the row's own title: a row leads with the proposal's headline
    (``learning.cards``), which quotes what it was learned from. A row filed before the card
    led with the label, which its first paragraph still is."""
    from personalclaw.security import redact_for_display

    out: dict[str, tuple[str, str]] = {}
    for row in rows:
        card = row.refs.get("card") if isinstance(row.refs, dict) else None
        if isinstance(card, dict):
            title = str(card.get("label") or "")
            row.refs["card"] = {"label": title} if title else {}
        else:
            title = redact_for_display(str(row.message or "").partition("\n\n")[0])
        row.message = f"{title}\n\n{WITHDRAWN_NOTE}" if title else WITHDRAWN_NOTE
        out[row.id] = (title, WITHDRAWN_NOTE)
    return out


def _withdraw_inbox_item(pid: str) -> None:
    """Dismiss the withdrawn proposal's Inbox row, its copy of the proposal's title and body
    cleared, and give the row's notifications, in the log and waiting for the digest,
    :data:`WITHDRAWN_NOTE` in place of the words they copied."""
    try:
        from personalclaw.inbox import set_item_status
        from personalclaw.notification_rules import retext_digest_queue
        from personalclaw.proposals_contract import REFS_KEY

        state, store, rows = _inbox_rows(pid)
        words = withdrawn_words(rows)
        for row in rows:
            # The proposal's own copy on the row (the Inbox's proposals view reads its title)
            # keeps none of its words either: its title is the label the row now has.
            payload = row.refs.get(REFS_KEY)
            if isinstance(payload, dict):
                payload["preview"] = ""
                payload["title"] = words.get(row.id, ("", ""))[0]
        if rows and not set_item_status(state, store, rows, "dismissed"):
            store.save()  # already dismissed: the cleared copy is still written
        retext = getattr(state, "retext_item_notifications", None)
        if words and callable(retext):
            retext(words)
        # A note waiting for the digest copied the row's words too.
        retext_digest_queue(words)
    except Exception:
        logger.warning("could not withdraw learning proposal %s from the Inbox", pid, exc_info=True)


class AcceptError(Exception):
    """Raised when a proposal cannot be accepted."""


class NotInstalledError(AcceptError):
    """The install ran and failed: a taken name, a store that refused the write. Nothing changed,
    no decision is recorded, and the row stays pending. Its message is the installer's sentence,
    which the route answers as 409 ``learning_proposal_not_installed``."""


class NotAppliedError(NotInstalledError):
    """A template change that could not be applied: its definition gone, an op that no longer
    fits, a step it would let do more. Nothing changed and the row stays pending; the route
    answers 409 ``learning_proposal_not_applied``."""


class NoProposalInstallerError(AcceptError):
    """Nothing in this build can install this proposal's kind.

    A distinct type because it is not a failure and not a permission decision — the accept was
    REFUSED because there is no writer, so the surface reporting it should say "not supported
    yet" rather than "forbidden" or "it broke". An ``AcceptError`` subclass so every existing
    ``except AcceptError`` caller keeps the property that matters: the row stays pending.
    """


def accept(pid: str, *, installer=None, actor: str = "user") -> Proposal:
    """Accept a proposal: install it, then remember the decision.

    This module still owns no write. The dispatch lives in
    :mod:`personalclaw.learning.installers` — one owner, delegating to whichever module owns the
    entity being written — and is RESOLVED here rather than injected by callers.

    It used to be injected, with ``installer=None`` skipping the install entirely. The separation
    was right and the default was the defect: the dashboard route called this with no installer at
    all, so accepting a proposal wrote nothing, answered 200, and recorded a decision that
    permanently suppressed a change never applied. An optional dependency every real caller must
    remember to pass is a defect waiting to recur, so nothing has to remember it now.

    ``installer`` remains as an explicit OVERRIDE for a caller that owns its own write —
    ``knowledge.updates.propose_update`` closes over the item it is updating. Passing one replaces
    the resolved dispatch entirely; that caller owns reporting whether its write landed.

    The decision is recorded ONLY after the install succeeds. Recording first would
    mean a failed install permanently suppresses its own retry. A kind nothing can install raises
    :class:`NoProposalInstallerError` for the same reason: no decision is recorded, so the
    proposal is still in the queue when an installer for it lands.

    ``actor`` gates the call. Measured before it existed:
    NOTHING here knew who was accepting, so "the model cannot accept its own
    proposals" held only because no agent tool happened to call this — an absence,
    not a control, and one new MCP tool would have removed it silently. It defaults
    to ``user`` so every existing human-facing caller is unaffected, and an agent or
    engine caller is refused outright regardless of trust mode.
    """
    from personalclaw.learning.inbox import audit_denial, require_human

    prop = _load(pid)
    if prop is None:
        raise AcceptError(f"no proposal {pid!r}")

    gate = require_human(action="accept", actor=actor, status=prop.status)
    if not gate.allowed:
        row = audit_denial(action="accept", actor=actor, pid=pid, gate=gate)
        _audit("learning_proposal_accept", prop, "blocked")
        logger.warning("Blocked %s accept of %s: %s", actor, pid, row["reason"])
        raise AcceptError(gate.reason)
    if installer is None:
        from personalclaw.learning import installers

        installer = installers.installer_for()
    # The decision is written after the install, so the store must be writable first: refused
    # here, nothing is installed, where refused after it the change would be in and still waiting.
    load_decisions(strict=True)
    try:
        installer(prop)
    except NoProposalInstallerError:
        # Not a failure and not a permission decision: nothing here writes this kind. Recording
        # no decision is the whole point — the row stays pending and re-filable.
        _audit("learning_proposal_accept", prop, "unsupported")
        logger.warning("Cannot install a %s proposal (%s); accept refused", prop.kind, pid)
        raise
    except NotInstalledError:
        # Already said in the installer's words (a template change that was not applied).
        _audit("learning_proposal_accept", prop, "failed")
        raise
    except AcceptError as exc:
        # An installer's own refusal is its sentence: a taken name, a store that refused the write.
        _audit("learning_proposal_accept", prop, "failed")
        raise NotInstalledError(str(exc)) from exc
    except Exception as exc:
        from personalclaw.skills.loader import SkillsLibraryBusy

        _audit("learning_proposal_accept", prop, "failed")
        if isinstance(exc, SkillsLibraryBusy):
            # The skills library's lock stayed held past its deadline, so nothing was written:
            # its sentence alone, that the library is busy.
            raise NotInstalledError(str(exc)) from exc
        raise NotInstalledError(
            f"It could not be installed ({exc}), so nothing changed and the proposal still waits."
        ) from exc

    prop.status = Status.ACCEPTED.value
    prop.updated_at = _now()
    record_decision(prop, "accepted")
    # Snapshot the bet for predict-then-verify grading. This is the ONLY moment
    # the change's predicted_fixes + target + pre-acceptance failure rates are still knowable: the
    # proposal file is unlinked below and only a manifest-less Decision survives. Best-effort and
    # self-guarded: recording a change for LATER grading must never fail the accept just made.
    try:
        from personalclaw.learning import attribution

        attribution.record_accepted_change(prop)
    except Exception:
        logger.debug("attribution record failed for %s", pid, exc_info=True)
    try:
        _path(pid).unlink()
    except OSError:
        logger.debug("proposal delete failed", exc_info=True)
    _resolve_inbox_item(pid, "handled")
    _audit("learning_proposal_accept", prop, "completed")
    logger.info("Accepted %s proposal %s", prop.kind, pid)
    return prop


def quota_remaining(filed: int, quota: int | None = None) -> int:
    """How many more proposals this pass may file.

    Reads ``learning.propose_quota_per_run`` when no explicit quota is given, so the
    owner's knob is what actually bounds a pass — a module constant that config
    cannot override is a knob that does nothing.
    """
    if quota is None:
        try:
            from personalclaw.config.loader import AppConfig

            quota = int(getattr(AppConfig.load().learning, "propose_quota_per_run", 0) or 0)
        except Exception:
            quota = 0
        if quota <= 0:
            quota = DEFAULT_QUOTA_PER_RUN
    return max(0, quota - max(0, filed))
