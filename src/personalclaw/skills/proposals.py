"""Skill proposals — propose-only auto-skill evolution.

Auto-skill synthesis used to write straight into the live ``auto/`` skill namespace.
After the documented malicious-skill-drift risk, the stance is
**propose, never install**: synthesized skills land in a review QUEUE, and a human
accepts (moves to live) or rejects them. Nothing the system authored autonomously
runs until a person approves it.

A proposal is a JSON record under ``~/.personalclaw/skills/.proposals/<id>.json``
carrying the synthesized skill (slug/description/triggers/procedure) + provenance +
a **fenced** excerpt of the source trace (so the reviewer sees what drove it without
that text being executable if it's ever re-fed to a model). The id names that one file
whatever the skill is called (:func:`_make_id`); the skill's own name, slashes and all,
stays on the record. Accept installs the
proposal — a ``kind="new"`` proposal via the auto-skill writer, a ``kind="refine"``
proposal as a SIDECAR OVERLAY on its named target skill (``overlays.py``; the base
``SKILL.md`` is never rewritten, so a locked skill stays verifiable and revert is a
one-file delete) — and reject drops the record.
The queue is the single sink for autonomous synthesis — there is no auto-install
path (by design).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from personalclaw.atomic_write import atomic_write
from personalclaw.record_ids import is_safe_record_id, record_path

logger = logging.getLogger(__name__)

_PROPOSALS_DIRNAME = ".proposals"
_SOURCE_EXCERPT_MAX = 4_000
# Per-source cap so a chatty source can't flood the queue (mirrors evolution.py).
_MAX_PENDING = 100
#: The readable half of a proposal id is at most this long. The digest after it is what makes the
#: id unique; the label only has to say which skill a file in the folder is about.
_ID_LABEL_MAX = 48
#: An id as the store minted it before ids were built for the folder: the slug itself, a hyphen,
#: and twelve hex digits of digest (:func:`_successor`).
_OLD_ID = re.compile(r"(?P<slug>.+)-(?P<digest>[0-9a-f]{12})", re.DOTALL)


def _proposals_dir() -> Path:
    # Resolve config_dir dynamically (via the loader module) so a test that
    # repoints config_dir is honored — a module-level `from ... import config_dir`
    # would bind the original and leak writes into the real home dir.
    from personalclaw.skills import loader as _loader

    return _loader.config_dir() / "skills" / _PROPOSALS_DIRNAME


def _path(proposal_id: object) -> Path:
    """The ONE expression turning a proposal id into a file in this store.

    ``proposal_id`` reaches here from ``/api/skills/proposals/{id}`` unvalidated, which
    gave a traversal a read and an ``unlink`` outside the home (#459). ``UnsafeRecordId``
    is not an ``OSError``, so ``reject()``'s ``except OSError`` reports the refusal
    instead of swallowing it into ``False``.
    """
    return record_path(_proposals_dir(), proposal_id, kind="proposal_id")


def _last_review_path() -> Path:
    """Where the ladder's most recent pass records itself.

    Deliberately a SIBLING of ``.proposals/`` rather than a file inside it:
    :func:`list_pending` globs ``*.json`` in that directory and coerces every hit
    to a :class:`SkillProposal`, so a marker living there would be a sentinel
    sharing a namespace with real records — silently skipped today by the
    ``except (OSError, ValueError, TypeError)``, and a latent mis-parse the first
    time that constructor grows a default.
    """
    from personalclaw.skills import loader as _loader

    return _loader.config_dir() / "skills" / ".ladder_last_review.json"


def record_review(*, verdict: str, elapsed_ms: float, session_key: str, detail: str = "") -> None:
    """Record that a skill-ladder pass RAN, and how it ended.

    This exists because an empty proposals list is two different facts wearing one
    face: "the ladder ran and had nothing to propose" and "the ladder never ran"
    are the same observation from outside. The per-pass log line
    does not separate them on a shipped install either — the verdicts that
    mean the pass worked, ``no_action`` chief among them, log at INFO while the
    default ``log_level`` is WARNING, so the common success is invisible.

    Overwrites: one marker, always the latest pass. A history would be a second
    unbounded store to cap and prune, and the question this answers ("did it run
    at all, and what did it decide?") is answered by the most recent pass.

    Best-effort by construction. This is called from the ``finally`` of the pass,
    so a raising write here would replace the pass's real verdict with an
    unrelated failure — instrumentation must never be the thing that breaks the
    mechanism it observes.
    """
    rec = {
        "verdict": str(verdict),
        "elapsed_ms": int(elapsed_ms),
        "session_key": str(session_key or ""),
        "detail": str(detail or ""),
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    try:
        p = _last_review_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(p, json.dumps(rec, indent=2))
    except OSError:
        logger.debug("skill-ladder review: could not record the last-run marker", exc_info=True)


def last_review() -> dict | None:
    """The most recent ladder pass, or ``None`` if no pass has ever run.

    ``None`` is the load-bearing value: it is what distinguishes a home where the
    ladder has never fired from one where it fired and proposed nothing.
    """
    try:
        data = json.loads(_last_review_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass
class SkillProposal:
    """One pending, human-reviewable auto-skill."""

    id: str
    slug: str
    description: str
    triggers: str
    procedure_md: str
    session_key: str
    created_at: str
    kind: str = "new"  # "new" | "refine"
    refine_target: str = ""  # for kind="refine", the existing skill name
    # Which stumble produced this refine proposal (``after_turn_review.STUMBLE_TRIGGERS``), or
    # "" for a model-proposed one. Carried rather than inferred because it is what the review
    # surface answers "why am I being asked this?" with, and it rides through accept into the
    # overlay record so the applied refinement keeps saying where it came from.
    trigger: str = ""
    source_excerpt: str = ""  # FENCED excerpt of the driving trace (review only)
    status: str = "pending"  # pending | accepted | rejected

    def to_dict(self) -> dict:
        return asdict(self)

    def summary(self, *, resolves=None) -> dict:
        """The compact view for the inbox list (no full procedure body), its words masked for
        display as :meth:`shown`'s are, with its card (:func:`card_of`) and whether the skill it
        names is installed, worked out now. *resolves* is one :func:`_live_resolver` a list read
        shares across its rows."""
        from personalclaw.security import redact_for_display

        probe = resolves or _live_resolver()
        target = accept_target(self, resolves=probe)
        return {
            "card": card_of(self, resolves=probe),
            "accept_target": target,
            "target_resolves": bool(target),
            "id": self.id,
            "slug": self.slug,
            "description": redact_for_display(self.description),
            "triggers": redact_for_display(self.triggers),
            "kind": self.kind,
            "refine_target": self.refine_target,
            "trigger": redact_for_display(self.trigger),
            "session_key": self.session_key,
            "created_at": self.created_at,
            "status": self.status,
            "procedure_preview": redact_for_display(self.procedure_md)[:280],
        }

    def shown(self) -> dict:
        """The whole proposal as a read hands it out: :meth:`to_dict`, its words masked for display
        (``security.redact_for_display``).

        The procedure is masked when it is filed, but the description and triggers are filed as
        the model wrote them, and the excerpt quotes the reply or the message it was learned from.
        The record keeps them whole; an edit seeded from this read puts each marker it sends back
        (``security.keep_masked_spans``, at accept)."""
        from personalclaw.security import redact_for_display

        out = self.to_dict()
        for key in ("description", "triggers", "procedure_md", "trigger", "source_excerpt"):
            out[key] = redact_for_display(str(out.get(key) or ""))
        return out


def _id_label(slug: str) -> str:
    """The readable half of a proposal id: *slug* in lowercase letters, digits and hyphens.

    Built from that allowlist, never by removing what is unsafe, so no spelling of a name can
    bring a separator, a parent-folder segment or a drive into the id.
    """
    label = re.sub(r"[^a-z0-9]+", "-", slug.lower()).strip("-")[:_ID_LABEL_MAX].rstrip("-")
    return label or "proposal"


def _make_id(slug: str, session_key: str, created_at: str) -> str:
    """The id of a proposal for *slug*: the name of one file, directly in the proposals folder.

    *slug* is a skill's name, or a model's choice of one, and a skill is named by its folder in
    the library: ``imported/<source>/<name>`` for an imported skill, ``auto/<name>``, any folder
    a user made, in any characters. The id was the slug itself with the digest on the end, so a
    refinement of most skills got an id with slashes in it: the record went into a subfolder the
    listing never reads, the routes refused the id, and the anti-flood rail, which reads the same
    listing, filed the next stumble beside it. The name stays on the record (``slug``,
    ``refine_target``); the id only has to be unique, and to name a file.

    The digest covers the whole slug, so two names that read the same once flattened (``a/b`` and
    ``a-b``) still get two ids. It is SHA-256, since it covers the chat's key: an id is minted once
    and kept on its record, so a proposal filed before keeps the SHA-1 id it was given.
    """
    h = hashlib.sha256(f"{slug}|{session_key}|{created_at}".encode("utf-8")).hexdigest()[:12]
    return f"{_id_label(slug)}-{h}"


def _successor(old_id: object) -> str:
    """The id a proposal the store filed as *old_id* has now, or ``""`` when *old_id* is an id
    of today's shape, or not one the store ever minted.

    Only an id :func:`_make_id` used to mint and the store can no longer address qualifies: the
    slug, a hyphen and the twelve-digit digest, unsafe as a record id because of what the slug
    held. The successor keeps that digest, so it is :func:`_make_id`'s value for the same
    proposal: a re-filing of it after the move is the same record, not a second one. A function
    of the old id alone, because that is all an Inbox row holds of its proposal.
    """
    if not isinstance(old_id, str) or is_safe_record_id(old_id):
        return ""
    old = _OLD_ID.fullmatch(old_id)
    return f"{_id_label(old['slug'])}-{old['digest']}" if old else ""


# ── which skill is a proposal ABOUT ───────────────────────────────────────────


def _live_resolver():
    """A memoized ``(name) -> bool`` "does this skill exist" probe over ONE loader.

    Memoized because :func:`coalesce_reason` asks it once per pending proposal and the
    measured queue held twenty proposals naming the same two skills — an unmemoized probe
    would ``rglob`` the skills tree twenty times to learn one answer.

    ``load_skill(...) is not None`` and not ``skill_file(...)``, because that is the
    predicate :func:`accept` has always resolved its target with, and a rail that disagreed
    with accept about what exists would refuse a proposal accept could still apply.
    """
    from personalclaw.skills.loader import SkillsLoader

    loader = SkillsLoader(install_builtins=False)
    cache: dict[str, bool] = {}

    def _resolves(name: str) -> bool:
        if name not in cache:
            cache[name] = bool(name) and loader.load_skill(name) is not None
        return cache[name]

    return _resolves


def accept_target(prop: SkillProposal, *, resolves=None) -> str:
    """The EXISTING skill an :func:`accept` would apply *prop* to, or ``""`` to MINT one.

    🔴 THE single expression of "which skill is this proposal about", and it is single on
    purpose. #409's cycle survived three fixes because that question had two answers: the
    generator asked it (to label the ``kind``), ``accept`` asked it again (to pick overlay vs
    create), and nothing asked it at the point where a proposal ENTERS the queue — so twenty
    proposals about one skill were filed, each of them individually applicable and
    collectively untriageable. Deriving the coalescing key and the accept target from the same
    function is what makes "already awaiting review" mean the same thing as "would overlay the
    same skill".

    *resolves* is an injectable ``(name) -> bool`` existence probe (see
    :func:`_live_resolver`) so a caller resolving many proposals pays for one loader.
    """
    from personalclaw.skills.loader import AUTO_SKILL_NAMESPACE

    probe = resolves or _live_resolver()
    if prop.kind == "refine" and prop.refine_target and probe(prop.refine_target):
        return prop.refine_target
    own = _own_slug(prop)
    implied = f"{AUTO_SKILL_NAMESPACE}/{own}"
    return implied if own and probe(implied) else ""


def _own_slug(prop: SkillProposal) -> str:
    """The slug of the ``auto/`` skill *prop* names as the user's own, or ``""`` when its slug
    holds nothing the auto namespace can spell.

    It is what :func:`accept_target` overlays when no installed skill takes *prop* as a
    refinement, and what :func:`accept` creates when that skill does not exist either. A
    refinement's slug is its skill's whole name (``imported/<source>/<name>``, ``auto/<name>``)
    and a new skill's is a model's choice, while ``create_auto_skill`` takes one lowercase
    segment, so a refinement whose skill had since been removed — which the review surface says
    accepting "would add as a new skill instead" — could only fail. This is that new skill's
    name: the slug in the namespace's alphabet, without the ``auto/`` it may already carry, so a
    deleted ``auto/`` skill comes back under its own name.
    """
    from personalclaw.skills.loader import AUTO_SKILL_NAMESPACE, _auto_name_from_title

    return _auto_name_from_title(prop.slug.removeprefix(f"{AUTO_SKILL_NAMESPACE}/"))


def subject(prop: SkillProposal, *, resolves=None) -> str:
    """The skill *prop* is about, resolvable or not — :func:`accept_target`, or the ``auto/``
    skill accept would create (:func:`_own_slug`).

    Total where ``accept_target`` is partial, because the coalescing question ("is the user
    already being asked about this skill?") has an answer even for a slug nothing has
    installed yet: two proposals to create the same new skill are still one review. A slug with
    nothing the auto namespace can spell is its own subject.
    """
    from personalclaw.skills.loader import AUTO_SKILL_NAMESPACE

    own = _own_slug(prop) or prop.slug
    return accept_target(prop, resolves=resolves) or f"{AUTO_SKILL_NAMESPACE}/{own}"


#: How long an ACCEPTED refinement suppresses the next proposal for the same subject. A
#: ROLLING window, not a calendar day: a calendar day lets a stumble at 23:59 and another at
#: 00:01 both file, which is the burst this exists to prevent. (Lifted verbatim from
#: ``refine.REFINE_CAP_WINDOW``, whose rule this now IS — see :func:`coalesce_reason`.)
COALESCE_WINDOW = timedelta(hours=24)


def _parse_iso(value: object) -> datetime | None:
    """Parse an ISO 8601 stamp, tolerating a naive one by reading it as UTC.

    ``None`` for anything unparseable, and the caller treats ``None`` as "cannot prove this
    is old", i.e. it DOES suppress the next proposal. A record whose timestamp cannot be read
    must not become a hole in the rail.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)  # 3.12+ accepts a trailing `Z`
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def coalesce_reason(prop: SkillProposal, *, now: datetime | None = None) -> str:
    """``""`` when the queue may take *prop*, else why it must not — the ONE anti-flood rail.

    🔴 This rule already existed and covered ONE of three producers. ``refine.cap_reason``
    ("one refine per skill per day", reading both the pending queue and the accepted overlay)
    was consulted only by the stumble arm; the after-turn skill ladder
    (``after_turn_review._ladder_pass``) and the auto-skill synthesizer (``history.py``) went
    straight to :func:`enqueue`. Measured on this worktree before the move: twenty
    same-target proposals filed in twenty minutes, all twenty accepted by the queue, twenty
    open inbox rows for ONE skill — while ``cap_reason`` for that skill correctly answered
    "a refine proposal for auto/loop-worker is already pending". The rule was right; it was
    in the wrong place. It lives at the SINK now, so a fourth producer inherits it by
    construction rather than by remembering to ask.

    Two halves, and neither alone is enough:

    * **the pending queue** — a proposal about this subject is already awaiting review.
      Window-LESS, deliberately: an unanswered review IS the coalescing point, and #409's
      whole complaint is that the same target accrued twenty distinct reviews. (The stumble
      arm's version windowed this half too, which let a 25-hour-old unanswered proposal admit
      a second one — accretion without a ceiling.)
    * **the accepted overlay** — this subject already took a refinement inside
      :data:`COALESCE_WINDOW`. Needed because ``accept`` DELETES the queue entry, so the
      queue alone forgets a refinement the instant the user approves it, and the next
      proposal would land exactly when the user was engaged.

    Refuses the NEWCOMER rather than superseding the pending row: the row may already be open
    in front of the user, and a review that vanished mid-read is a worse failure than a
    refinement that waits for the next pass.
    """
    at = now or _parse_iso(prop.created_at) or datetime.now(timezone.utc)
    resolves = _live_resolver()
    mine = subject(prop, resolves=resolves)
    if not mine:  # pragma: no cover - `subject` is total; belt and braces
        return ""
    for other in list_pending(_surface=False):
        if other.id == prop.id:
            continue  # a re-enqueue of the SAME record is idempotent, not a flood
        if subject(other, resolves=resolves) == mine:
            return f"a proposal for {mine} is already awaiting review ({other.id})"
    from personalclaw.skills import overlays

    last = overlays.last_refinement(mine)
    if last is not None:
        stamp = _parse_iso(last.get("created_at"))
        if stamp is None or stamp >= at - COALESCE_WINDOW:
            return f"{mine} already took a refinement in the last 24h"
    return ""


def enqueue(
    *,
    slug: str,
    description: str,
    triggers: str,
    procedure_md: str,
    session_key: str,
    created_at: str,
    kind: str = "new",
    refine_target: str = "",
    trigger: str = "",
    source_excerpt: str = "",
) -> SkillProposal | None:
    """Add a synthesized skill to the review queue. Returns the proposal, or None
    if the queue is full, the inputs are empty, or the user is ALREADY being asked about this
    skill (:func:`coalesce_reason` — the one anti-flood rail every producer inherits here).
    The source excerpt is FENCED so a poisoned trace can't direct any model that later
    renders it."""
    if not (slug and description and procedure_md):
        return None
    d = _proposals_dir()
    if d.is_dir() and len(list(d.glob("*.json"))) >= _MAX_PENDING:
        logger.info("skill-proposal queue full (%d); dropping %r", _MAX_PENDING, slug)
        return None
    fenced = ""
    if source_excerpt:
        try:
            from personalclaw.security import fence_untrusted

            fenced = fence_untrusted(
                source_excerpt[:_SOURCE_EXCERPT_MAX], source="skill-synthesis-trace"
            )
        except Exception:
            fenced = ""  # never let fencing failure block the proposal
    pid = _make_id(slug, session_key, created_at)
    prop = SkillProposal(
        id=pid,
        slug=slug,
        description=description,
        triggers=triggers,
        procedure_md=procedure_md,
        session_key=session_key,
        created_at=created_at,
        kind=kind,
        refine_target=refine_target,
        trigger=trigger,
        source_excerpt=fenced,
    )
    # The rail sits AFTER the record is built and BEFORE it is written, because the coalescing
    # key is derived from the proposal itself (`subject`) — the same resolution `accept` runs.
    reason = coalesce_reason(prop)
    if reason:
        logger.info("skill-proposal coalesced: dropping %r — %s", slug, reason)
        return None
    try:
        atomic_write(_path(pid), json.dumps(prop.to_dict(), indent=2))
    except OSError:
        logger.debug("skill proposal write failed", exc_info=True)
        return None
    logger.info("Queued skill proposal %s (session %s)", pid, session_key)
    _surface_in_inbox(prop)
    return prop


#: A skill proposal's kind label, the tag its Inbox row and its notification carry.
LABELS = {"refine": "Refine a skill", "new": "New skill proposed"}


def card_of(prop: SkillProposal, *, resolves=None) -> dict:
    """A skill proposal's card: ``{headline, detail, name, accept: {verb, sentence}, label}``.

    A refinement leads with what it changes (``refine.refinement_gist``), its skill in the name
    slot, and its detail is "Refinement v<N> · <what drove it>". A new skill leads with what it
    does, its slug in the slot, and its detail is the words it fires on, else its procedure's
    first line. Accept says where it lands, worked out now: a refinement whose skill was removed
    since installs it as a new skill, and a new skill that joins an existing one says so. Masked,
    then cut on a word with the masks kept whole."""
    from personalclaw.security import redact_for_display
    from personalclaw.skills import overlays, refine
    from personalclaw.textfmt import clip_words

    probe = resolves or _live_resolver()
    target = accept_target(prop, resolves=probe)
    triggers = ", ".join(t.strip() for t in str(prop.triggers or "").split(",") if t.strip())
    if prop.kind == "refine":
        skill = prop.refine_target or prop.slug
        headline = refine.refinement_gist(prop)
        drove = refine.refinement_trigger_words(prop.trigger)
        version = overlays.next_version(skill) if target else 1
        tail = drove or (f"fires on: {triggers}" if triggers else "")
        detail = " · ".join(part for part in (f"Refinement v{version}", tail) if part)
        name = skill
        if target:
            accept = {
                "verb": "Add refinement",
                "sentence": (
                    f"Adds refinement v{version} to {skill}. Its own files stay as they are."
                ),
            }
        else:
            accept = {
                "verb": "Install skill",
                "sentence": f"{skill} is no longer installed, so accepting adds it as a new skill",
            }
    else:
        headline = prop.description or prop.slug
        first = next(
            (ln.strip() for ln in str(prop.procedure_md or "").splitlines() if ln.strip()), ""
        )
        detail = f"Fires on: {triggers}" if triggers else first
        name = prop.slug
        from personalclaw.skills.loader import AUTO_SKILL_NAMESPACE

        if target:
            accept = {"verb": "Install skill", "sentence": f"Adds this to the existing {target}"}
        else:
            own = _own_slug(prop) or prop.slug
            accept = {"verb": "Install skill", "sentence": f"Installs {AUTO_SKILL_NAMESPACE}/{own}"}
    return {
        "headline": clip_words(redact_for_display(headline), 120),
        "detail": clip_words(redact_for_display(detail), 160),
        "name": clip_words(redact_for_display(name), 120),
        "accept": {k: redact_for_display(v) for k, v in accept.items()},
        "label": LABELS.get(prop.kind, LABELS["new"]),
    }


def _surface_in_inbox(prop: SkillProposal) -> None:
    """Raise the proposal as a durable inbox item.

    A proposal is a standing request: it waits until the user decides. Before this it lived
    only in the skills page's approval tab, so a proposal synthesized while the user was
    away was invisible unless they went looking. Deduped by proposal id so a re-enqueue of
    the same synthesis can't stack rows.

    Best-effort: if the inbox is unreachable the proposal still exists in its own store and
    the skills page still shows it — surfacing must never be able to fail the enqueue.
    """
    try:
        from personalclaw.inbox import ItemKind, emit_attention_item

        state = None
        try:
            # The same process-wide accessor the inbox service uses; None when headless.
            from personalclaw.inbox_providers.native_source import get_dashboard_state

            state = get_dashboard_state()
        except Exception:
            logger.debug("proposal inbox surface: no dashboard state", exc_info=True)

        # The row leads with what it asks (`card_of`), its kind's label the tag its body opens
        # with. Masked as the proposal's own read is (`SkillProposal.shown`): the row's words
        # are copied into its notification, the notification log and the digest.
        card = card_of(prop)
        emit_attention_item(
            state,
            source="skills",
            kind="proposal",
            item_kind=ItemKind.PROPOSAL.value,
            title=card["headline"] or card["label"],
            body=" · ".join(part for part in (card["label"], card["detail"]) if part),
            refs={"skill_proposal": prop.id, "session": prop.session_key, "card": card},
            dedup_key=f"skill_proposal:{prop.id}",
        )
    except Exception:
        logger.debug("proposal inbox surface failed", exc_info=True)


def _inbox_store_for_write() -> Any:
    """The inbox store a writer in this module must use, or ``None``.

    The RUNNING service's store when one is up, else a fresh file-backed `InboxStore` (headless: a
    CLI accept, a test, a background pass with no gateway — there the file IS the truth).

    🔴 This exists because both writers here constructed `InboxStore()` unconditionally, against
    `inbox.live_store`'s own warning that a writer doing so "writes a row the API cannot see … and
    that the service's next save silently overwrites". Measured on a live instance: three orphan
    rows, each referencing a proposal already accepted, still open and un-clearable, because the
    resolve wrote to a detached copy the service then overwrote (#336).

    The right accessor was already in this file — `_surface_in_inbox`, the WRITE path, goes through
    `get_dashboard_state()` + `emit_attention_item`. Only the RESOLVE path was left behind, which is
    the one-sided shape: whoever fixed the writer did not fix the reader of the same rows.
    """
    from personalclaw.inbox import InboxStore, live_store

    state = _dashboard_state()
    live = live_store(state) if state is not None else None
    if live is not None:
        return live
    store = InboxStore()
    store.load()
    return store


def _dashboard_state() -> Any:
    """The running dashboard, or ``None`` headless (a CLI accept, a test, a background pass)."""
    try:
        from personalclaw.inbox_providers.native_source import get_dashboard_state

        return get_dashboard_state()
    except Exception:  # noqa: BLE001 — headless is normal, not an error
        logger.debug("proposal inbox write: no dashboard state", exc_info=True)
        return None


def _resolve_inbox_item(pid: str, status: str) -> None:
    """Move the inbox item for *pid* to a terminal status once the user decides.

    Without this the row would sit unresolved forever after the user accepted or rejected
    the proposal on either surface — the inbox would keep claiming attention for work
    already done, which is precisely the "second attention store" problem to avoid.

    Accepts a transition FROM a terminal status, because ``accept()`` runs after
    ``reject()`` has already marked the item dismissed and needs to correct it to handled.
    Never moves an item backwards into an open state, which would resurrect it.
    """
    from personalclaw.inbox import set_item_status

    open_or_resolved = ("pending", "seen", "dismissed", "handled")
    try:
        store = _inbox_store_for_write()
        rows = [
            item
            for item in store.items.values()
            if item.refs.get("skill_proposal") == pid and item.status in open_or_resolved
        ]
        set_item_status(_dashboard_state(), store, rows, status)
    except Exception:
        logger.debug("proposal inbox resolve failed", exc_info=True)


def withdraw_sessions(spelled: Callable[[str], bool]) -> list[str]:
    """Withdraw every pending proposal filed from a chat *spelled* names (its ``session_key``), as
    a deleted chat leaves. Returns the ids withdrawn.

    A proposal's excerpt quotes the reply or the message it was learned from, so deleting the chat
    takes what is still waiting on your answer with it: its file, its Inbox row, dismissed, and the
    words that row's notification copied. Withdrawn, not rejected: you decided nothing."""
    from personalclaw.inbox import set_item_status
    from personalclaw.learning.proposals import withdrawn_words

    gone: list[str] = []
    for prop in list_pending(_surface=False):
        if not prop.session_key or not spelled(prop.session_key):
            continue
        try:
            _path(prop.id).unlink()
        except OSError:
            logger.warning("could not remove skill proposal %s", prop.id, exc_info=True)
            continue
        try:
            state = _dashboard_state()
            store = _inbox_store_for_write()
            rows = [i for i in store.items.values() if i.refs.get("skill_proposal") == prop.id]
            words = withdrawn_words(rows)
            if rows and not set_item_status(state, store, rows, "dismissed"):
                store.save()  # already dismissed: its new words are still written
            retext = getattr(state, "retext_item_notifications", None)
            if words and callable(retext):
                retext(words)
        except Exception:  # noqa: BLE001 — the proposal is gone; its row keeps its words
            logger.warning(
                "could not withdraw skill proposal %s from the Inbox", prop.id, exc_info=True
            )
        gone.append(prop.id)
    return gone


def _load(pid: str) -> SkillProposal | None:
    try:
        data = json.loads(_path(pid).read_text(encoding="utf-8"))
        return SkillProposal(**data)
    except (OSError, ValueError, TypeError):
        return None


def list_pending(*, _surface: bool = True) -> list[SkillProposal]:
    """All pending proposals, newest-first by created_at.

    A record an older id put where the listing does not look is moved first
    (:func:`_move_old_records`), in both modes, so the anti-flood rail sees it too.

    ``_surface=False`` skips the inbox backfill. Private-by-underscore because exactly one
    caller wants it: :func:`coalesce_reason` runs INSIDE :func:`enqueue`, and surfacing rows
    from the middle of an enqueue would raise inbox items for other proposals as a side effect
    of filing this one — and would re-enter the inbox store while ``enqueue`` is mid-write.
    """
    d = _proposals_dir()
    if not d.is_dir():
        return []
    _move_old_records(d)
    out: list[SkillProposal] = []
    for p in d.glob("*.json"):
        try:
            rec = SkillProposal(**json.loads(p.read_text(encoding="utf-8")))
            if rec.status == "pending":
                out.append(rec)
        except (OSError, ValueError, TypeError):
            continue
    out.sort(key=lambda r: r.created_at, reverse=True)
    if _surface:
        backfill_inbox_items(out)
    return out


def _move_old_records(d: Path) -> int:
    """Move every record filed under an id the store cannot address to its :func:`_successor`,
    directly in the folder. Returns how many moved.

    An idempotent backfill keyed on what is on disk, run by the read path. Before ids were built
    for the folder, a proposal about a namespaced skill was written at
    ``.proposals/<namespace>/…/<name>-<digest>.json``, where no listing looks, and a slug with a
    backslash or an over-long one gave a top-level record no route would open. Those are
    proposals still waiting on the user, and nothing expires them, so they are moved rather than
    left behind: each is rewritten under its successor id, the old file goes, and so do the
    folders it leaves empty. A record is moved only from where the old store wrote it (the file's
    path is its id), and a file that does not read as a proposal is left alone.

    The successor is a function of the old id, so two readers moving the same record write the
    same file, and a record whose old file cannot be removed is not left beside its twin: the
    twin would outlive the user's decision on it and bring the proposal back.
    """
    moved = 0
    emptied: set[Path] = set()
    try:
        found = sorted(d.rglob("*.json"))
    except OSError:
        logger.debug("skill proposals: could not walk %s", d, exc_info=True)
        return 0
    for old_file in found:
        if old_file.parent == d and is_safe_record_id(old_file.stem):
            continue
        if old_file.is_symlink() or not old_file.is_file():
            continue
        try:
            rec = SkillProposal(**json.loads(old_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
        new_id = _successor(rec.id)
        if not new_id or old_file.relative_to(d).as_posix() != f"{rec.id}.json":
            continue
        old_id, rec.id = rec.id, new_id
        target = _path(new_id)
        try:
            atomic_write(target, json.dumps(rec.to_dict(), indent=2))
        except OSError:
            logger.debug("skill proposal %r: could not write it as %s", old_id, new_id)
            continue
        try:
            old_file.unlink()
        except FileNotFoundError:
            pass  # another reader moved it first
        except OSError:
            logger.debug("skill proposal %r: could not remove its old file", old_id)
            with contextlib.suppress(OSError):
                target.unlink()
            continue
        emptied.update(p for p in old_file.parents if d in p.parents)
        moved += 1
    for folder in sorted(emptied, key=lambda p: len(p.parts), reverse=True):
        try:
            folder.rmdir()
        except OSError:
            pass  # still holds something, which is not this backfill's to remove
    if moved:
        logger.info("moved %d skill proposal(s) to ids the store can address", moved)
    return moved


def _point_rows_at_moved_records(store: Any) -> list[Any]:
    """Point every Inbox row that names its proposal by an old id at the id the record was moved
    to (:func:`_successor`), its dedup key with it. Returns the rows it changed.

    The row is the same request, so it keeps its place, its status and its one notification;
    pointed at the moved record, it opens, accepts and rejects it like any other. Keyed on the
    rows themselves, not on what :func:`_move_old_records` moved in this pass, so a row whose
    record an earlier read moved is still found.
    """
    changed: list[Any] = []
    for row in store.items.values():
        old_id = row.refs.get("skill_proposal")
        new_id = _successor(old_id)
        if not new_id:
            continue
        row.refs["skill_proposal"] = new_id
        if row.refs.get("dedup_key") == f"skill_proposal:{old_id}":
            row.refs["dedup_key"] = f"skill_proposal:{new_id}"
        changed.append(row)
    return changed


def _announce_rows(rows: list[Any]) -> None:
    """Send each changed row to every open surface, as every other writer of a row does."""
    state = _dashboard_state()
    if state is None:
        return
    from personalclaw.inbox import redact_item

    for row in rows:
        try:
            state.broadcast_ws("inbox_item_updated", redact_item(row.to_dict()))
        except Exception:  # noqa: BLE001 — a surface missing a frame re-reads; the row is saved
            logger.debug("proposal row %s: could not announce it", row.id, exc_info=True)


def backfill_inbox_items(pending: "list[SkillProposal] | None" = None) -> int:
    """Give every pending proposal an inbox item if it doesn't have one. Returns how many.

    An **idempotent backfill keyed on data inspection** rather than a
    `lifecycle/migrations/m_*.py` file. Proposals enqueued before the inbox surfacing
    existed have no item; without this they'd stay invisible in the inbox forever
    while `enqueue` only covers new ones.

    Idempotent **by pid**: `emit_attention_item`'s dedup key is the proposal id, so an
    existing OPEN item is reused and no second notification fires. A proposal the user
    already resolved is deliberately skipped — re-creating an item for it would resurrect a
    decision they'd made.

    A row that still names its proposal by an old id is pointed at the id the record was moved to
    (:func:`_point_rows_at_moved_records`) before anything is surfaced, so the moved record is
    found to have its row rather than given a second one.

    Runs from `list_pending()` (the read path both the skills page and the API use), so the
    first look at either surface after an upgrade is already correct.
    """
    props = pending if pending is not None else list_pending(_surface=False)
    if not props:
        return 0

    try:
        # The SAME store the resolve path writes: reading a detached copy would miss every row the
        # running service holds in memory, and the backfill would re-surface a duplicate for a
        # proposal that already has a live row.
        store = _inbox_store_for_write()
        repointed = _point_rows_at_moved_records(store)
        if repointed:
            store.save()
            _announce_rows(repointed)
            logger.info("pointed %d inbox row(s) at their moved skill proposals", len(repointed))
        # Any item referencing the pid counts as "has one", INCLUDING a resolved one —
        # otherwise every read would re-raise items for proposals the user has answered.
        seen = {
            i.refs.get("skill_proposal")
            for i in store.items.values()
            if i.refs.get("skill_proposal")
        }
    except Exception:
        logger.debug("proposal backfill: inbox read failed", exc_info=True)
        return 0

    made = 0
    for prop in props:
        if prop.id in seen:
            continue
        _surface_in_inbox(prop)
        made += 1
    if made:
        logger.info("surfaced %d pre-existing skill proposal(s) in the inbox", made)
    return made


def get(pid: str) -> SkillProposal | None:
    return _load(pid)


def reject(pid: str) -> bool:
    """Drop a proposal (never installed). Returns True if it existed.

    ``accept()`` also calls this to clear the queue entry, so the inbox resolution here is
    deliberately DISMISSED and `accept()` overwrites it with HANDLED afterwards — the
    distinction matters because "I said no" and "I installed it" are different answers, and
    the item's terminal status is the only record of which one the user gave.
    """
    try:
        _path(pid).unlink()
        logger.info("Rejected skill proposal %s", pid)
        _resolve_inbox_item(pid, "dismissed")
        return True
    except OSError:
        return False


class AcceptError(Exception):
    """Raised when a proposal can't be accepted (invalid / write failed)."""


class ProposalGone(AcceptError):
    """The proposal is not in the queue: it was answered or ended somewhere else. Apart from a
    refused install, which leaves the proposal waiting, so a client can tell the two apart."""


@dataclass(frozen=True)
class AcceptResult:
    """What an accept DID — the skill it touched and, for a refine, which version it wrote.

    ``accept`` used to return the bare name, so the one question a refinement raises — "which
    version of this skill did I just approve?" — had no answer anywhere on the accept path.
    ``version`` is the 1-based overlay refinement version (see ``overlays.Refinement``), and
    ``0`` for a ``kind="new"`` accept, which creates a skill rather than versioning one.
    """

    name: str
    version: int = 0


def accept(
    pid: str, *, description: str | None = None, procedure_md: str | None = None
) -> AcceptResult:
    """Accept a pending proposal and clear it from the queue.

    A ``kind="refine"`` proposal that names a resolvable ``refine_target`` applies as a SIDECAR
    OVERLAY on that skill (``skills/overlays.py``) — a single file merged onto the base body at
    load time, never a rewrite of ``SKILL.md``. This is a clean break from the old
    in-body append: the base bytes (and a marketplace skill's ``.pclaw-lock.json`` hashes) stay
    intact, and reverting the refinement is the deletion of exactly one file. Everything else —
    ``kind="new"``, or a refine whose target no longer exists — CREATES a new ``auto/`` skill.

    Optional ``description``/``procedure_md`` apply reviewer edits. Returns an
    :class:`AcceptResult` naming the written/updated skill AND, for a refine, the refinement
    version it wrote. Raises ``AcceptError`` on failure, :class:`ProposalGone` for a proposal that
    is no longer waiting."""
    prop = _load(pid)
    if prop is None:
        raise ProposalGone(f"no proposal {pid!r}")
    from personalclaw.skills import overlays
    from personalclaw.skills.loader import AutoSkillProvenance, SkillsLibraryBusy, SkillsLoader

    loader = SkillsLoader(install_builtins=False)
    eff_description = description or prop.description
    eff_procedure = procedure_md or prop.procedure_md

    # ── overlay an EXISTING skill, or mint a new one ──
    #
    # ONE decision, asked once, by `accept_target` — which the enqueue-time coalescing rail
    # also derives its key from, so "already awaiting review" and "would overlay the same
    # skill" cannot drift apart:
    #
    #   * `kind="refine"` names its target explicitly. This is #303, fixed earlier: accept() used to
    #     route EVERY proposal through `create_auto_skill(slug)`, so a refine of an existing skill
    #     returned falsy and 409'd forever.
    # * `kind="new"` for a slug that ALREADY EXISTS is the same situation without the label, and it
    #     was still 409ing (#323). The generator files `kind="new"` by default and its only
    # duplicate guard is `find_similar(description)` — a similarity check on the DESCRIPTION, not
    #     on whether the slug exists — so a differently-worded proposal for an installed skill sails
    #     through and then cannot be accepted, ever. 26 of 30 pending
    #     proposals targeted an already-installed slug, 20 of them the same one.
    #
    # A 21st proposal for `loop-worker` IS a refinement of `loop-worker`, whatever the row is
    # labelled, so it overlays. That is also the recovery path for a queue the bug already filled:
    # no generator fix can reach a proposal already on disk.
    target = accept_target(prop)
    if target and target != prop.refine_target:
        logger.info(
            "proposal %s is labelled %r but %s already exists; overlaying it",
            pid,
            prop.kind,
            target,
        )
    elif not target and prop.kind == "refine" and prop.refine_target:
        # Target vanished (deleted since proposal) — create instead of 500'ing, so the Accept
        # button still resolves the proposal.
        logger.info(
            "refine target %r for proposal %s no longer exists; creating new skill",
            prop.refine_target,
            pid,
        )

    if target:
        try:
            version = overlays.apply_overlay(
                target,
                description=eff_description,
                procedure_md=eff_procedure,
                created_at=prop.created_at,
                trigger=prop.trigger,
            )
        except SkillsLibraryBusy:
            # Nothing was written and the proposal still waits; the request boundary answers it
            # in its own sentence, that the library is busy.
            raise
        except (OSError, ValueError) as exc:
            raise AcceptError(f"could not overlay skill {target!r}: {exc}") from exc
        reject(pid)  # clear the now-accepted proposal
        _resolve_inbox_item(pid, "handled")
        logger.info("Accepted proposal %s → overlaid %s v%d", pid, target, version)
        return AcceptResult(target, version)

    # ── nothing to refine: create a fresh auto/ skill, named as `accept_target` probed it ──
    prov = AutoSkillProvenance(session_key=prop.session_key, created_at=prop.created_at)
    created = loader.create_auto_skill(
        _own_slug(prop),
        description=eff_description,
        triggers=prop.triggers,
        procedure_md=eff_procedure,
        provenance=prov,
    )
    if not created:
        raise AcceptError(f"could not write skill {prop.slug!r} (invalid, oversized, or exists)")
    reject(pid)  # clear the now-accepted proposal
    # reject() marked the item DISMISSED; correct it to HANDLED. Order matters: doing this
    # before reject() would let reject() overwrite it back to dismissed.
    _resolve_inbox_item(pid, "handled")
    logger.info("Accepted skill proposal %s → %s", pid, created)
    return AcceptResult(created)
