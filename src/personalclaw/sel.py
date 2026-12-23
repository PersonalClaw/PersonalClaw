"""Security Event Log — immutable, tamper-evident audit trail for tool invocations.

Records structured JSON events for every tool/MCP action with:
- Timestamp (ISO 8601 UTC)
- Caller identity (session key, agent, source interface)
- Caller subsystem (``caller_scope``: which unattended pass invoked the call, read from
  the one shared attribution seam in ``guardrails.audit`` — see :class:`SecurityEvent`)
- Operation type (tool_call, tool_approved, tool_rejected, tool_denied, mcp_call)
- Resources affected (a shell call's command, the file a write changes, an arguments summary),
  stored masked and bounded (``audit_subject``)
- Outcome (approved, rejected, denied, completed, failed)
- Downstream service (MCP server name if applicable)
- HMAC-SHA256 integrity chain (each entry signs over previous hash)

Storage: ``<home>/security_events.jsonl`` (append-only JSONL), the home ``config_dir()`` names
Retention: configurable, default 365 days.
"""

import asyncio
import contextlib
import functools
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TypedDict

from personalclaw import memory_writes, session_keys
from personalclaw.atomic_write import atomic_write, write_new_private
from personalclaw.audit_subject import SUBJECT_MAX_CHARS, audit_text, subject_of

logger = logging.getLogger(__name__)


# The log's entries under its home. Each is declared, under the same name, with what the sandbox
# keeps from an agent-started process of it (`owner_only.AUDIT_FENCED`); a rail holds every name
# joined onto a home here to that declaration.
_SEL_FILE = "security_events.jsonl"
_RETENTION_DAYS = 365
_HMAC_KEY_FILE = "sel_hmac.key"
_MAX_ARG_LEN = SUBJECT_MAX_CHARS
# Default tamper-check window: verify the most recent N entries instead of the
# whole (unbounded, append-only) chain, so the audit UI stays responsive.
_VERIFY_WINDOW = 5000
#: Where a rotated log goes: ONE directory, declared in the durability inventory
#: (`security_events_archive`), so a rotated file is captured by `personalclaw snapshot` and
#: claimed by `audit_home()` exactly like the live one. The manual rotate used to rename the
#: log to `security_events.<ts>.bak.jsonl` beside it — a path no inventory entry claimed, so
#: the one copy of the pre-rotation audit trail was missing from every snapshot.
_ARCHIVE_DIR = "sel_archive"
#: What an earlier release's manual rotate left beside the log, which the log adopts into its
#: archive.
_LOOSE_ARCHIVES = "security_events.*.bak.jsonl"
#: Where a process that holds no key leaves the rows its gateway did not answer for
#: (:func:`report_rows_to_the_gateway`), one file a row, for the gateway to sign (``sel_intake``).
_SPOOL_DIR = "sel_spool"
#: The live file rotates into the archive once it reaches this size. The size bound is what
#: keeps reads and verification fast; rotating (rather than trimming the oldest rows out, as
#: the entry cap this replaced did) keeps the evidence until retention says it may go.
_ROTATE_BYTES = 16 * 1024 * 1024
#: The archive's ceiling on disk, a backstop behind the age retention: past it the OLDEST
#: rotated files are removed first, and the removal is itself recorded in the log.
_ARCHIVE_MAX_BYTES = 512 * 1024 * 1024
_ROTATE_LOCK = ".rotate.lock"
#: How many log lines ONE :meth:`SecurityEventLog.audit_page` request may read.
#:
#: A BUDGET, not a wall — and the distinction is the whole of issue #593's second half.
#: This used to be a 50,000-line scan cap: every page re-read the newest 50,000 lines and
#: nothing older was reachable at any page depth. Measured on a 63,653-entry log: 13,653 rows
#: (21.4%) unreachable, and 2.1s of server work for EVERY page including the first, because
#: the whole 50,000-line tail was read and split before the first row was chosen.
#:
#: Now the cursor carries a byte anchor, so a page reads only backward from where the previous
#: one stopped, and hitting this budget hands back an anchor instead of ending the walk. The
#: log is reachable end to end; the bound is on one request's work.
_AUDIT_PAGE_SCAN_BUDGET = 5000

#: The fields the audit read surface may filter on. A CLOSED set: the handler refuses an
#: unknown filter key instead of ignoring it, because a silently-dropped filter returns
#: MORE than the operator asked for while looking like it worked — the fail-open shape an
#: audit surface can least afford.
AUDIT_FILTER_FIELDS = ("caller_identity", "operation", "outcome", "downstream_service")


class AuditOutcomeFamily(TypedDict):
    """One outcome family: what it is called, how it reads, and which words it claims.

    Typed rather than a bare ``dict[str, object]`` so ``tone`` is not optional by accident and so
    consumers stop casting. The casts were the tell: the tone lived in the dashboard because a
    loosely-typed table here made it awkward to carry, and the dashboard's copy then drifted.
    """

    key: str
    label: str
    tone: str
    values: tuple[str, ...]


#: The audit surface's outcome filters, defined HERE because this module owns the log the
#: words are written into. The dashboard used to carry its own two-entry list — one literal
#: substring each, `denied` and `failed` — against a vocabulary of fourteen. Measured across
#: the writers in ``src/personalclaw``:
#:
#:     denied 163 · rejected 24 · blocked 5 · refused 1        the "Denied" pill saw 163 of 193
#:     failure 23 · error 21 · failed 4                        the "Failed" pill saw 4 of 48
#:
#: and confirmed live: a real ``DELETE /api/terminal/sessions/…`` recorded ``outcome=error``
#: was invisible to the "Failed" filter (``outcome=failed`` → 0 rows, ``outcome=error`` → 1).
#: On an audit surface a filter that quietly omits matching records is the worst shape there
#: is — the operator concludes nothing happened. A view over a vocabulary has to be defined
#: WITH the vocabulary, or it describes only the words that existed when someone typed it.
#:
#: ``values`` are matched any-of (see :func:`_audit_matches`), so a family stays one
#: server-side query and pagination keeps agreeing with the pill. Matching is per
#: :func:`_outcome_token_match` — the value, or the value as a whole ``_``-delimited token of a
#: longer word — which is what makes the prefixed variants fall in for free:
#: ``denied_running``/``denied_mismatch``/``denied_invalid`` under ``denied``,
#: ``rejected_spawn``/``rejected_invalid_cwd`` under ``rejected``, the five ``refused_*`` under
#: ``refused``, ``hook_blocked`` under ``blocked``, ``hook_error`` under ``error``. And every
#: value must be a word a writer actually emits — a filter offering a term nobody writes is the
#: same silent-zero defect from the other direction, so ``test_audit_outcome_families.py``
#: checks each one against the tree's real vocabulary.
#:
#: ``tone`` is how a row of this family READS, and it lives here for the same reason the values
#: do. The dashboard kept its own fourteen-entry ``outcome -> colour`` map, and it had drifted
#: from this table: ``not_found`` is in the ``failed`` family and had no entry, so a failure
#: rendered in neutral grey. A hand-maintained view over a vocabulary describes only the words
#: that existed when someone typed it. The server now stamps each row's tone with the matcher
#: below, and the panel maps tone -> design token and holds no outcome vocabulary at all.
AUDIT_OUTCOME_FAMILIES: tuple[AuditOutcomeFamily, ...] = (
    {
        # `declined` joins its siblings here (#3443). It is the losing arm of
        # `outcome="executed" if executed else "declined"` (handlers/proactive.py) — the SAME
        # statement whose winning arm `executed` is classified below, with a written note
        # about its other sibling `expired`. So the decision had been reasoned about and this
        # arm still rendered as nothing, for one reason: the ceiling's scanner read only
        # `outcome="LITERAL"`, so it never showed anyone the word. `rejected` is already here
        # and is the same act (an approval a human refused), which is what settles the tone.
        "key": "denied",
        "label": "Denied",
        "tone": "danger",
        "values": ("denied", "rejected", "blocked", "refused", "declined"),
    },
    {
        # ``not_found`` is included deliberately: the operation did not do what was asked, and
        # an operator scanning for what went wrong wants it. ``tampered`` is NOT — an integrity
        # break is not an operation failure and deserves its own surface, not a bucket.
        "key": "failed",
        "label": "Failed",
        "tone": "danger",
        "values": ("failure", "failed", "error", "not_found"),
    },
    {
        # The control stopped and asked. Not a refusal (nothing was denied) and not a fault
        # (nothing broke), so it gets its own pill rather than being forced into one of the two
        # above — and it is the one tone the panel's old local map carried that no family did.
        #
        # `needs_human` joins them (#3443) and it is the plainest case in the table: the
        # sentence above IS its definition. `guardrails/denylist.py` writes
        # `outcome="blocked" if decision.verdict == "block" else "needs_human"` — one decision,
        # two arms, and only the arm spelled as a bare literal was ever visible to the rail, so
        # a denylist verdict that stopped to ask a human rendered neutral beside a `blocked`
        # that rendered danger.
        "key": "needs_confirm",
        "label": "Needs confirmation",
        "tone": "warning",
        "values": ("needs_confirm", "needs_input", "needs_human"),
    },
    {
        # 🔴 THE PILLS COVERED 0.6% OF THE LOG (issue #535). Measured on a live 1,040-entry log:
        # `ok` alone was 1,021 rows (98.2%), and it matched NEITHER pill — so the two filters
        # together reached 6 rows. The vocabulary below was already classified (it is the list
        # the coverage rail uses) but was never OFFERED, so an operator could narrow to what
        # went wrong and never to what happened. A view that cannot select the bulk of the log
        # is not a filter, and on an audit surface "no matching events" reads as "nothing
        # happened".
        #
        # This family is why matching is token-bounded and not substring. Measured against the
        # tree's 66 emitted outcome words, a substring `ok` also captures `hook_blocked` and
        # `hook_error` — both of which belong to the families above — and `approved` captures
        # `not_auto_approved`, its own negation. A "Succeeded" pill returning a blocked hook is
        # the same silent lie as a "Failed" pill that misses one.
        "key": "ok",
        "label": "Succeeded",
        "tone": "success",
        "values": (
            "success",
            "ok",
            # Both emitters spell it as the SUCCESS arm of an explicit pair —
            # `outcome="executed" if executed else "declined"` (handlers/proactive.py) and
            # `"outcome": "executed" if ok else "failed"` (proactive/autoexec.py) — so a triage
            # reply's verb having been carried out is a working operation, not something a
            # failure pill should accuse. Its sibling `expired` is deliberately left
            # UNCLASSIFIED: nobody answered, which is not a refusal, and putting it in a denied
            # family would make the audit log assert a refusal that never happened. The own
            # note is the distinction — "you answered and it did nothing" must stay legible
            # against "you never answered".
            "executed",
            "allowed",
            "approved",
            "auto_approved",
            "completed",
            "granted",
            "enabled",
            "disabled",
        ),
    },
)

#: The success vocabulary, DERIVED from the family above rather than kept beside it. It was a
#: second tuple, and a second copy of a vocabulary is how the two drift; consumers
#: (``browse/grant.py``, the coverage rail) want the words, and there is now one place holding
#: them.
AUDIT_OUTCOME_SUCCESS: tuple[str, ...] = next(
    f["values"] for f in AUDIT_OUTCOME_FAMILIES if f["key"] == "ok"
)

#: The tones a row may be stamped with. A CLOSED set: the frontend maps each to a design token,
#: so a family declaring a tone nobody renders would silently fall back to neutral — the
#: hand-maintained-list failure this whole table exists to end. Checked at import.
AUDIT_OUTCOME_TONES = ("danger", "warning", "success", "neutral")

_DECLARED_TONES = {f["tone"] for f in AUDIT_OUTCOME_FAMILIES}
if not _DECLARED_TONES <= set(AUDIT_OUTCOME_TONES):
    raise RuntimeError(
        "an outcome family declares a tone the renderers do not know: "
        f"{sorted(_DECLARED_TONES - set(AUDIT_OUTCOME_TONES))}"
    )

#: Structural fields :func:`redact_event` leaves byte-identical. Each is machine-generated
#: and cannot carry a user/tool payload, so there is nothing in them to redact — while
#: rewriting them would be actively harmful: mangling ``entry_hash``/``prev_hash`` makes an
#: exported record unverifiable by anyone holding the key, which is the whole point of a
#: tamper-evident log. (``_B64_CHUNK_RE`` in the redactor matches any 40+ char run of the
#: base64 alphabet, and a 64-char hex digest qualifies; it only rewrites when the decoded
#: bytes look like a credential, so today it spares them by luck. This makes it by rule.)
_UNREDACTED_FIELDS = frozenset({"event_id", "timestamp", "event_type", "prev_hash", "entry_hash"})


@dataclass
class SecurityEvent:
    """A single auditable security event."""

    event_id: str
    timestamp: str  # ISO 8601 UTC
    event_type: str  # tool_invocation, tool_approval, tool_denial, mcp_call, api_access
    caller_identity: str  # session key or user identifier
    agent: str  # agent name (personalclaw, custom, etc.)
    source: str  # channel, dashboard, cli, cron, subagent, background
    operation: str  # tool name or API operation
    tool_kind: str = ""  # execute_bash, fs_write, mcp, etc.
    outcome: str = ""  # approved, rejected, denied, completed, failed
    resources: str = ""  # affected resources summary (truncated)
    downstream_service: str = ""  # MCP server name if applicable
    request_id: str = ""  # ACP permission request ID
    error: str = ""
    #: WHICH SUBSYSTEM's pass was running when this event was recorded — one of
    #: :data:`personalclaw.guardrails.audit.CALLERS`, or "" when nothing bound one.
    #: ``caller_identity`` above answers "whose SESSION" (a security
    #: ACTOR — a session key / ``user`` / a remote address); this answers "whose PASS", the
    #: per-call caller the actor alone cannot carry. Filled by :meth:`SecurityEventLog.log`
    #: from the SAME ``guardrails.audit.caller_scope`` seam that stamps the model-call
    #: ledger's ``caller`` column, so the two surfaces name a caller ONE way, not two.
    #: 🔴 WHY IT EXISTS. Before this, a SEL row written inside ``caller_scope("skill_ladder")``
    #: was byte-for-byte identical (bar its unique id/timestamp/hash) to one written outside
    #: it, so a ladder pass that RAN and declined and one that NEVER FIRED were the same
    #: observation from the log — the instrumentation gap the ACP parity audit was blocked
    #: on. Named ``caller_scope`` (not ``caller``) deliberately: SEL already overloads
    #: ``caller``/``caller_identity`` for the actor, so a second ``caller`` here would collide.
    caller_scope: str = ""
    prev_hash: str = ""  # HMAC chain — hash of previous entry
    entry_hash: str = ""  # HMAC of this entry (computed on write)
    metadata: dict = field(default_factory=dict)


def redact_event(record: dict) -> dict:
    """Deep-redact one SEL record: the credential masking :func:`row_for_outside` starts from.

    The log stores a truncated summary of real tool arguments, so a record can carry a
    secret a user pasted into a command. Every path that hands a record to something
    other than the on-disk log goes through :func:`row_for_outside`, which is this and
    more, so there is exactly ONE answer to "what does a SEL record look like once it
    leaves". A second copy of this walk is how the export and the table would end up
    disagreeing about which fields are safe.

    Structural fields (:data:`_UNREDACTED_FIELDS`) pass through untouched; everything
    else, at any nesting depth, goes through :func:`personalclaw.security.redact`. The
    input is not mutated. It masks a credential by its shape or its name, so a web address's
    query value of neither (``?token=``, ``?code=``, ``?sig=``) passes it, and only
    :func:`row_for_outside` masks that.
    """
    from personalclaw.security import redact

    return _texts_changed(record, redact)


def row_for_outside(record: dict) -> dict:
    """*record* as it may leave this process: :func:`redact_event`'s masking, then each query value
    and the fragment of every address in it, whatever its scheme (:func:`_url_queries_masked`),
    and the user's home folder, where a path starts with it, written as ``~``. The forward
    callback, the Audit page, :func:`rows_since` and :meth:`SecurityEventLog.recent` hand rows
    out through here, so a row reads one way wherever it is shown or sent. The input is not
    mutated."""
    from personalclaw.security import redact

    at_home = _home_pattern()

    def outside(text: str) -> str:
        masked = _url_queries_masked(redact(text))
        return masked if at_home is None else at_home.sub("~", masked)

    return _texts_changed(record, outside)


#: An address with any scheme (RFC 3986: a letter, then letters, digits, ``+``, ``.`` or ``-``,
#: then ``:``), as a row's text holds it: from its scheme to whitespace, a quote, ``<``, ``>`` or a
#: backtick, a backslash taken with the character it escapes unless that is a quote, as in JSON
#: text. ``ftp://``, ``file://``, an app's own scheme and one written without ``//`` (``data:``,
#: ``mailto:``, ``about:``) are read as ``https://`` is: the egress guard audits a refused address
#: whole, whatever its scheme. A mask an earlier pass left in it (``[REDACTED: ...]``) is read as
#: part of it, or the mask's spaces would end the address there and leave its query unread
#: (``https://[REDACTED: url credential]@host/?token=...``). The scheme is read to at most 32
#: characters back from its ``:`` and a mask to its ``]`` within a bounded stretch, so the scan is
#: linear on any text; a longer run in front of ``:`` stays outside the address, and its query is
#: still masked. Text with a colon and no ``?`` or ``#`` after it is matched and left as it is.
_WEB_ADDRESS_RE = re.compile(
    r"[A-Za-z][A-Za-z0-9+.-]{0,31}+:" r"(?:\[REDACTED:[^\]\n]{0,300}+\]|[^\s\"'<>`\\]|\\[^\s\"'])*+"
)
#: Where one query parameter ends and the next begins, kept by the split.
_QUERY_SEPARATOR_RE = re.compile(r"([&;])")
#: What stands in for a query value and for a fragment. No quote or backslash, so text that holds
#: JSON still parses once masked.
_URL_QUERY_MASK = "[REDACTED: url query]"
_URL_FRAGMENT_MASK = "[REDACTED: url fragment]"
#: A whole value that is one of the masks a mask pass writes, ``[REDACTED: ...]``.
_ONE_MASK_RE = re.compile(r"\[REDACTED: [^\]\n]{0,300}\]")


def _url_queries_masked(text: str) -> str:
    """*text* with each query value and the fragment of every address in it masked. A query
    value or a fragment of no known shape, under the length the exfiltration check reads as a blob,
    is what a page puts in a link it hands out (``?token=``, ``?key=``, ``?code=``, ``?sig=``), and
    :func:`personalclaw.security.redact` keeps it. The scheme, the host and port, the path and each
    parameter's name stay, so a row still says where it went. Run on text that pass has already
    masked, so a login in front of the host is a mask here; a value or a fragment that is already
    one is kept, and a second run changes nothing."""
    if ":" not in text or ("?" not in text and "#" not in text):
        return text
    return _WEB_ADDRESS_RE.sub(_web_address_masked, text)


def _web_address_masked(found: "re.Match[str]") -> str:
    """One address of :func:`_url_queries_masked`, its query values and fragment masked."""
    return address_masked(found.group())


def address_masked(url: str) -> str:
    """*url* with each of its query values and its fragment masked, in the mask text
    :func:`row_for_outside` writes, whatever form it has. For a writer whose text holds an address
    the reader would not find, since it finds one by its scheme: a request target with none
    (``/p?token=...``). A value or a fragment that is already a whole mask is kept, so a second
    run changes nothing."""
    hash_at = url.find("#")
    query_end = len(url) if hash_at == -1 else hash_at
    query_at = url.find("?", 0, query_end)
    parts = [url[: query_end if query_at == -1 else query_at]]
    if query_at != -1:
        pieces = _QUERY_SEPARATOR_RE.split(url[query_at + 1 : query_end])
        parts.append("?" + "".join(_query_piece_masked(piece) for piece in pieces))
    if hash_at != -1:
        parts.append("#" + _masked_unless_empty(url[hash_at + 1 :], _URL_FRAGMENT_MASK))
    return "".join(parts)


def _query_piece_masked(piece: str) -> str:
    """One piece of a query split on its separators: a separator as it is, ``name=value`` with its
    value masked, and a piece with no ``=``, which is all value, masked whole."""
    if piece in ("&", ";"):
        return piece
    name, assigned, value = piece.partition("=")
    if not assigned:
        return _masked_unless_empty(piece, _URL_QUERY_MASK)
    return f"{name}={_masked_unless_empty(value, _URL_QUERY_MASK)}"


def _masked_unless_empty(value: str, mask: str) -> str:
    """*mask* in place of *value*, unless *value* is empty or is already a whole mask."""
    return value if not value or _ONE_MASK_RE.fullmatch(value) else mask


def _home_pattern() -> "re.Pattern[str] | None":
    """The user's home folder where a path starts with it, or ``None`` when it can't be told or
    is the root."""
    try:
        home = str(Path.home()).rstrip("/")
    except (RuntimeError, KeyError):
        return None
    if not home:
        return None
    return re.compile(re.escape(home) + r"(?![\w.-])")


def _texts_changed(record: dict, change: Callable[[str], str]) -> dict:
    """*record* with *change* applied to every string at any depth, outside the structural
    fields (:data:`_UNREDACTED_FIELDS`). The input is not mutated."""

    def _deep(obj: object) -> object:
        if isinstance(obj, str):
            return change(obj)
        if isinstance(obj, dict):
            return {k: (v if k in _UNREDACTED_FIELDS else _deep(v)) for k, v in obj.items()}
        if isinstance(obj, (list, tuple)):
            return type(obj)(_deep(i) for i in obj)
        return obj

    return {k: (v if k in _UNREDACTED_FIELDS else _deep(v)) for k, v in record.items()}


def _outcome_token_match(value: str, word: str) -> bool:
    """Whether ``word`` belongs to the outcome ``value``, matched on ``_`` token boundaries.

    ``outcome`` is the one filterable field whose vocabulary WE write (:data:`SecurityEvent`),
    so it gets a matcher that understands the shape of those words instead of the plain
    substring the free-text fields use. A value matches a word it equals, or of which it is a
    whole underscore-delimited token: ``error`` matches ``hook_error``, ``denied`` matches
    ``denied_running``, ``refused`` matches ``refused_low_memory``.

    The two things it deliberately does NOT match, both measured against the tree's 66 emitted
    outcome words and both of which a substring match got wrong:

    * ``ok`` does not match ``hook_blocked``/``hook_error``/``invoked``. Under substring, the
      ``ok`` success family captured a blocked hook and a hook error — rows that belong to the
      denied and failed families — so a "Succeeded" pill would have asserted success for both.
    * a positive value does not match a ``not_``-prefixed word: ``approved`` does not match
      ``not_auto_approved``. Capturing a negation as its own affirmative is the same lie in a
      subtler form. ``not_found`` still matches itself, because the value carries the prefix.
    """
    if not value.startswith("not_") and word.startswith("not_"):
        return False
    return (
        word == value
        or word.startswith(f"{value}_")
        or word.endswith(f"_{value}")
        or f"_{value}_" in word
    )


def audit_outcome_tone(outcome: str) -> str:
    """The tone one outcome word READS as: one of :data:`AUDIT_OUTCOME_TONES`.

    Stamped onto every row by :meth:`SecurityEventLog.audit_page` so the tone and the filter
    pills come from the SAME table and the same matcher. The dashboard used to hold its own
    ``outcome -> colour`` map; it was missing ``not_found`` (a member of the ``failed`` family)
    and five success words, so those rows rendered neutral while the pill called them failures.

    An unclassified word is ``"neutral"`` on purpose. Guessing a tone for a word nobody
    classified is how the audit log would come to assert a verdict no one decided.
    """
    word = outcome.strip().lower()
    if not word:
        return "neutral"
    for family in AUDIT_OUTCOME_FAMILIES:
        if any(_outcome_token_match(v, word) for v in family["values"]):
            return family["tone"]
    return "neutral"


def _audit_cursor(offset: int, record: dict) -> str:
    """Encode a resumable audit anchor: ``"<byte offset>.<event_id>"``.

    Both halves are load-bearing. The offset is what makes the next page an O(page) read
    instead of a re-scan from the tail; the ``event_id`` is what lets
    :meth:`SecurityEventLog._resolve_audit_cursor` prove the offset still points at the record
    the client was given, so a cursor stale from a ``prune()`` fails closed instead of quietly
    resuming somewhere else in the log.
    """
    return f"{offset}.{record.get('event_id', '')}"


def _audit_matches(data: dict, filters: dict[str, str], since: str, until: str) -> bool:
    """Whether one record satisfies every active filter (AND across fields).

    Free-text fields (``caller_identity``/``operation``/``downstream_service``) are
    case-insensitive SUBSTRING matches — you type ``terminal`` and it finds
    ``DELETE /api/terminal/sessions/x``. ``outcome`` is matched on token boundaries instead
    (:func:`_outcome_token_match`), because it is a closed vocabulary this module writes and a
    substring over it mis-classifies real words: ``ok`` inside ``hook_error``.

    The time bounds are lexicographic over the ISO-8601 UTC timestamp, which is
    ordering-correct because every writer formats it identically
    (``datetime.now(tz=utc).isoformat()``).

    A comma in a needle means ANY-OF: ``outcome=failure,error,failed`` matches a record
    whose outcome is any one of them. That is what lets an outcome FAMILY
    (:data:`AUDIT_OUTCOME_FAMILIES`) stay a single server-side query, so the filter pill and
    the pagination cursor cannot disagree — the reason these filters became server-side in
    the first place. AND still holds ACROSS fields; the OR is only within one field.
    """
    for field_name, needle in filters.items():
        haystack = str(data.get(field_name, "")).lower()
        alternatives = [part.strip().lower() for part in needle.split(",") if part.strip()]
        if not alternatives:
            continue
        if field_name == "outcome":
            if not any(_outcome_token_match(alt, haystack) for alt in alternatives):
                return False
        elif not any(alt in haystack for alt in alternatives):
            return False
    ts = str(data.get("timestamp", ""))
    if since and ts < since:
        return False
    if until and ts > until:
        return False
    return True


def _backward_lines(path: Path, end: int) -> "Iterator[tuple[int, str]]":
    """Yield ``(start_offset, text)`` for every non-empty line of *path* strictly before byte
    ``end``, NEWEST FIRST, reading the file backward in chunks: the log's one backward reader
    (:meth:`SecurityEventLog._lines_backward`), which :func:`rows_since` reads without opening
    the log as a writer."""

    if end <= 0 or not path.exists():
        return
    try:
        with open(path, "rb") as f:
            pos = end
            # Bytes of a line whose start lies before `pos`; resolved by the next chunk.
            carry = b""
            while pos > 0:
                step = min(65536, pos)
                pos -= step
                f.seek(pos)
                buf = f.read(step) + carry
                parts = buf.split(b"\n")
                carry = parts[0]
                offset = pos + len(parts[0]) + 1
                complete: list[tuple[int, bytes]] = []
                for part in parts[1:]:
                    complete.append((offset, part))
                    offset += len(part) + 1
                for line_offset, part in reversed(complete):
                    if part.strip():
                        yield line_offset, part.decode("utf-8", "replace")
            if carry.strip():
                yield 0, carry.decode("utf-8", "replace")
    except OSError:
        return


class SecurityEventLog:
    """Append-only, HMAC-chained security event log.

    Thread-safe. Singleton pattern — all callers share one instance.
    """

    _instance: "SecurityEventLog | None" = None
    _init_lock = threading.Lock()
    _initialized: bool = False

    def __new__(cls, base_dir: Path | None = None) -> "SecurityEventLog":
        if cls._instance is None:
            with cls._init_lock:
                if cls._instance is None:
                    inst = super().__new__(cls)
                    inst._initialized = False
                    cls._instance = inst
        return cls._instance

    def __init__(self, base_dir: Path | None = None) -> None:
        if self._initialized:
            return
        # Built once, however many threads ask at once: async code writes from worker threads
        # (sel_log_async), and two first builds would each make a lock and read the last hash,
        # so rows written through the two could fork the chain.
        with type(self)._init_lock:
            if self._initialized:
                return
            # The home, from the one resolver — so the log moves wherever the home is moved: a
            # container's mounted `PERSONALCLAW_HOME`, a dev home, a test's `config_dir`
            # isolation.
            from personalclaw.config.loader import config_dir

            self._dir = base_dir or config_dir()
            self._path = self._dir / _SEL_FILE
            self._archive_dir = self._dir / _ARCHIVE_DIR
            self._lock = threading.Lock()
            self._forward_callback: Callable[[dict], None] | None = None
            if _REPORTER is not None:
                # A process that hands its rows to its gateway holds no key and signs nothing,
                # so it reads neither the key nor the chain it would sign onto.
                self._hmac_key = b""
                self._last_hash = ""
            else:
                self._hmac_key = self._load_or_create_hmac_key()
                self._last_hash = self._read_last_hash()
                self._adopt_loose_archives()
            self._initialized = True

    def _adopt_loose_archives(self) -> None:
        """Move archives an earlier manual rotate left beside the log into the archive directory.

        Idempotent, and safe to race: several processes construct this log, and whichever moves
        a file first wins while the others find nothing to move. Only the exact name the old
        rotate wrote (`security_events.<ts>.bak.jsonl`) is adopted.
        """
        try:
            loose = sorted(self._dir.glob(_LOOSE_ARCHIVES))
        except OSError:
            return
        for path in loose:
            try:
                self._archive_dir.mkdir(parents=True, exist_ok=True)
                target = self._archive_dir / path.name
                if not target.exists():
                    path.rename(target)
            except OSError:
                logger.debug("could not adopt the loose SEL archive %s", path, exc_info=True)

    def set_forward_callback(self, callback: Callable[[dict], None] | None) -> None:
        """Register an optional callback to forward events to a centralized log system."""
        with self._lock:
            self._forward_callback = callback

    def _load_or_create_hmac_key(self) -> bytes:
        return read_or_make_key(self._dir)

    def _size(self) -> int:
        try:
            return self._path.stat().st_size
        except OSError:
            return 0

    def _lines_backward(self, end: int) -> "Iterator[tuple[int, str]]":
        """Yield ``(start_offset, text)`` for every non-empty line strictly before byte ``end``,
        NEWEST FIRST, reading the file backward in chunks.

        THE one backward reader. There used to be three hand-rolled reverse chunk scans in this
        class — ``_read_last_hash``, ``_tail_lines`` and (through the latter) ``audit_page`` —
        and only the last of them needed a line's POSITION, which is why it could not have one:
        the other two threw the offsets away, so pagination had nothing to anchor on and every
        page restarted from the tail. Yielding the offset costs nothing and is what makes an
        audit cursor resumable (see :meth:`audit_page`).

        The offset is the byte at which the line's first character sits, so passing it back as
        ``end`` resumes strictly older than that line — the line itself is never re-served.
        """
        yield from _backward_lines(self._path, end)

    def _read_last_hash(self) -> str:
        try:
            for _offset, line in self._lines_backward(self._size()):
                return str(json.loads(line).get("entry_hash", ""))
        except Exception:
            return ""
        return ""

    def _tail_lines(self, max_lines: int) -> list[str]:
        """Return up to ``max_lines`` trailing non-empty lines, reading only the
        end of the file. The SEL log is append-only and grows without bound (every
        gateway/channel/mcp action appends), so reads MUST stay O(tail) — never load
        the whole file just to show recent events or sample-verify the chain.
        """
        out: list[str] = []
        for _offset, line in self._lines_backward(self._size()):
            out.append(line)
            if len(out) >= max_lines:
                break
        out.reverse()
        return out

    def newest_event_ids(self, count: int) -> set[str]:
        """The ids of the log's newest *count* rows, read from the tail only: how a gateway that
        took a spooled row and stopped before it removed the row's file knows, once it starts
        again, not to take that row twice (``sel_intake.take_in_spool``)."""
        found: set[str] = set()
        with self._lock:
            for seen, (_offset, line) in enumerate(self._lines_backward(self._size())):
                if seen >= count:
                    break
                try:
                    event_id = json.loads(line).get("event_id")
                except (ValueError, AttributeError):
                    continue
                if isinstance(event_id, str):
                    found.add(event_id)
        return found

    def _record_is_authentic(self, data: dict) -> bool:
        """Whether one parsed record's stored HMAC matches its recomputed digest.

        ONE definition of "is this record authentic", shared by :meth:`verify_integrity`
        (the aggregate the banner shows) and :meth:`audit_page` (the per-row badge). Two
        copies would let the summary and the row disagree about the same entry, and the
        operator would have no way to tell which one lied.
        """
        stored = data.get("entry_hash", "")
        payload = {k: v for k, v in data.items() if k != "entry_hash"}
        expected = hmac.new(
            self._hmac_key, json.dumps(payload, sort_keys=True).encode(), hashlib.sha256
        ).hexdigest()
        return bool(stored) and hmac.compare_digest(str(stored), expected)

    def _compute_hash(self, event: SecurityEvent) -> str:
        # Hash over all fields except entry_hash itself
        d = asdict(event)
        d.pop("entry_hash", None)
        payload = json.dumps(d, sort_keys=True).encode()
        return hmac.new(self._hmac_key, payload, hashlib.sha256).hexdigest()

    def log(self, event: SecurityEvent) -> None:
        """Append an event to the log with HMAC chain integrity."""
        # Stamp the subsystem whose pass is running when this event is recorded,
        # read from the ONE shared attribution seam (`guardrails.audit.caller_scope`) that
        # also stamps the model-call ledger's `caller` column. This is what lets an audit
        # tell "a ladder ran and declined" from "a ladder never fired": two otherwise
        # identical calls from the same session now differ by who invoked them. An explicit
        # value on the event wins (only an unset field is filled), and reading a ContextVar
        # changes nothing about the call itself — so a call that already ran is unaffected.
        # Set before `_compute_hash` so the field is inside the tamper-evident HMAC.
        if not event.caller_scope:
            from personalclaw.guardrails.audit import current_caller

            event.caller_scope = current_caller()
        reporter = _REPORTER
        if reporter is not None:
            self._report(event, reporter)
            return
        with self._lock:
            event.prev_hash = self._last_hash
            event.entry_hash = self._compute_hash(event)
            self._dir.mkdir(parents=True, exist_ok=True)
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(event)) + "\n")
                full = f.tell() >= _ROTATE_BYTES
            self._last_hash = event.entry_hash
            callback = self._forward_callback
        if full:
            self._rotate_when_full()
        if callback:
            try:
                callback(row_for_outside(asdict(event)))
            except Exception:
                logger.warning("forward_callback failed", exc_info=True)

    def _report(self, event: SecurityEvent, send: Callable[[dict], bool]) -> None:
        """Hand *event* to the gateway through *send* (:func:`report_rows_to_the_gateway`),
        unsigned; on no answer leave it in the spool for the gateway to take; and if neither takes
        it, say it in this process's own log, masked. What wrote it goes on either way: the row is
        the record of a call, never the call."""
        row = asdict(event)
        for name in ("prev_hash", "entry_hash"):
            row.pop(name, None)
        try:
            if send(row):
                return
        except Exception:  # noqa: BLE001 — an unreachable gateway is what the spool is for
            logger.debug("the gateway did not take a security-log row", exc_info=True)
        try:
            spool_row(self._dir, row, process=_REPORTED_BY_PROCESS)
        except OSError as exc:
            logger.warning(
                "The security log's gateway did not take this row and its spool could not (%s), "
                "so it is kept here: %s",
                exc.strerror or type(exc).__name__,
                json.dumps(row_for_outside(row)),
            )

    def _rotate_when_full(self) -> None:
        """Rotate the live file into the archive once it reached `_ROTATE_BYTES`, then record it.

        Several processes append to this file without IPC, so the decision is re-made under a
        cross-process lock: whoever takes it first rotates, and the rest find a small file and
        do nothing. Never raises — a failed rotation must not cost the event that triggered it,
        which is already on disk. The rotation is itself a security-relevant state change, so it
        is logged, into the fresh file, after every lock is released.
        """
        try:
            with self._lock, self._rotation_lock():
                if self._size() < _ROTATE_BYTES:
                    return
                archived = self._archive_live()
                expired = self._expire_archives()
        except Exception:
            logger.warning(
                "SEL rotation failed; the log keeps growing until it succeeds", exc_info=True
            )
            return
        if archived is not None:
            self.log_api_access(
                caller="sel",
                operation="sel.rotated",
                outcome="archived",
                resources=f"{_ARCHIVE_DIR}/{archived.name}",
                metadata={"expired_archives": expired} if expired else None,
            )

    @contextlib.contextmanager
    def _rotation_lock(self) -> "Iterator[None]":
        """The cross-process lock every rotation and archive expiry holds (`fcntl.flock`, the
        established primitive — see `personalclaw.concurrency`)."""
        import fcntl

        from personalclaw.durability.home_paths import open_lock

        self._archive_dir.mkdir(parents=True, exist_ok=True)
        with open_lock(self._archive_dir / _ROTATE_LOCK) as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _archive_live(self) -> Path | None:
        """Move the live file into the archive under a UTC timestamp, starting a fresh chain.

        Caller holds both locks. Returns the archive's path, or None when there was no file.
        """
        if not self._path.exists():
            return None
        self._archive_dir.mkdir(parents=True, exist_ok=True)
        # Microseconds, so names sort in the order the files were rotated — a person listing the
        # directory reads the trail oldest to newest, and two rotations never share a second.
        ts = datetime.now(tz=timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        target = self._archive_dir / f"{self._path.stem}.{ts}{self._path.suffix}"
        n = 1
        while target.exists():  # a clock that did not advance
            n += 1
            target = self._archive_dir / f"{self._path.stem}.{ts}.{n:03d}{self._path.suffix}"
        self._path.rename(target)
        self._last_hash = ""
        return target

    def _archives(self) -> list[Path]:
        """Rotated files, oldest first (by modification time: the moment each was rotated)."""
        try:
            files = [p for p in self._archive_dir.glob(f"{self._path.stem}.*{self._path.suffix}")]
        except OSError:
            return []
        return sorted(files, key=lambda p: p.stat().st_mtime)

    def _expired_archives(self, keep_days: int = _RETENTION_DAYS) -> list[Path]:
        """The rotated files retention says may go: every file rotated more than *keep_days*
        ago, then the oldest remaining ones until the archive fits under `_ARCHIVE_MAX_BYTES`."""
        archives = self._archives()
        cutoff = time.time() - keep_days * 86400
        expired = [p for p in archives if p.stat().st_mtime < cutoff]
        remaining = [p for p in archives if p not in expired]
        total = sum(p.stat().st_size for p in remaining)
        while remaining and total > _ARCHIVE_MAX_BYTES:
            oldest = remaining.pop(0)
            total -= oldest.stat().st_size
            expired.append(oldest)
        return expired

    def _expire_archives(self, keep_days: int = _RETENTION_DAYS) -> list[str]:
        """Remove what `_expired_archives` names. Caller holds the rotation lock. Returns the
        removed files' names, for the event that records the removal."""
        removed: list[str] = []
        for path in self._expired_archives(keep_days):
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                logger.debug("could not remove the expired SEL archive %s", path, exc_info=True)
        return removed

    def log_tool_invocation(
        self,
        *,
        session_key: str,
        agent: str = "personalclaw",
        source: str = "",
        tool_name: str,
        tool_kind: str = "",
        outcome: str,
        request_id: str | int = "",
        downstream_service: str = "",
        resources: str = "",
        tool_input: object = None,
        error: str = "",
        metadata: dict | None = None,
    ) -> None:
        """Log one tool invocation.

        ``tool_input`` is the call's arguments as its runtime handed them, and the row records
        from them what the call ran or changed (``audit_subject.subject_of``): a shell call's
        command, the file a write names. ``resources`` is what a row with no such subject records
        instead. That text, the tool's name (an agent CLI's title can be its command) and
        ``error`` are stored masked, on one line, and cut at a bound that says so
        (``audit_subject.audit_text``). ``tests/test_sel_subject_census.py`` holds every row
        whose tool is named at run time to handing its call's arguments over.
        """
        subject = subject_of(tool_name, tool_kind, tool_input) or resources
        self.log(
            SecurityEvent(
                event_id=uuid.uuid4().hex[:16],
                timestamp=datetime.now(tz=timezone.utc).isoformat(),
                event_type="tool_invocation",
                caller_identity=session_key,
                agent=agent,
                source=source or _infer_source(session_key),
                operation=audit_text(tool_name),
                tool_kind=tool_kind,
                outcome=outcome,
                request_id=str(request_id),
                downstream_service=downstream_service,
                resources=audit_text(subject) if subject else "",
                error=audit_text(error) if error else "",
                metadata=metadata or {},
            )
        )

    def log_api_access(
        self,
        *,
        caller: str,
        operation: str,
        outcome: str,
        source: str = "dashboard",
        resources: str = "",
        error: str = "",
        metadata: dict | None = None,
    ) -> None:
        """Convenience: log a dashboard/API access event.

        ``error`` is for why an access FAILED; it has no meaning on a successful
        outcome and a reader (``personalclaw security events``) treats any non-empty
        value as evidence something went wrong. A caller that wants to record WHY a
        successful access was allowed (e.g. "local-network bypass") belongs in
        ``metadata`` instead — the same field :meth:`log_tool_invocation` callers
        already use for this (see ``subagent.py``'s ``metadata={"reason": ...}``
        convention) — never in ``error``.
        """
        self.log(
            SecurityEvent(
                event_id=uuid.uuid4().hex[:16],
                timestamp=datetime.now(tz=timezone.utc).isoformat(),
                event_type="api_access",
                caller_identity=caller,
                agent="",
                source=source,
                operation=operation,
                outcome=outcome,
                resources=resources[:_MAX_ARG_LEN] if resources else "",
                error=error[:_MAX_ARG_LEN] if error else "",
                metadata=metadata or {},
            )
        )

    def verify_integrity(self, max_entries: int | None = _VERIFY_WINDOW) -> tuple[int, int]:
        """Verify the per-entry HMAC chain. Returns (checked_entries, valid_entries).

        An entry is counted as valid when its standalone HMAC matches the
        recomputed payload digest. We tolerate `prev_hash` mismatches (chain
        breaks) silently because PersonalClaw's gateway, channel, and mcp
        processes each write to the same log without IPC; their writes
        interleave and the per-process ``_last_hash`` doesn't survive
        cross-process ordering. The HMAC over each individual record is still
        verifiable so a single tampered record stands out clearly.

        The SEL log is append-only and unbounded — every gateway/channel/mcp action
        appends an entry — so a full walk is O(n) and grows without limit (it had
        reached >1M entries, taking 20s+ and hanging the audit UI). By default we
        verify only the most recent ``max_entries`` (the live-tamper-detection
        window); pass ``max_entries=None`` for an exhaustive offline check.
        """
        if not self._path.exists():
            return 0, 0
        if max_entries is None:
            lines: list[str] = [
                ln.strip()
                for ln in self._path.read_text(encoding="utf-8").splitlines()
                if ln.strip()
            ]
        else:
            lines = self._tail_lines(max_entries)
        checked = 0
        valid = 0
        for line in lines:
            checked += 1
            try:
                if self._record_is_authentic(json.loads(line)):
                    valid += 1
                else:
                    logger.warning("SEL HMAC mismatch at entry %d", checked)
            except (json.JSONDecodeError, Exception):
                logger.warning("SEL parse error at entry %d", checked)
        return checked, valid

    def rotate(self, archive: bool = True) -> dict:
        """Rotate the SEL log to start a fresh HMAC chain — the same rotation the size bound
        triggers, on demand.

        When ``archive`` is True (default) the existing log moves into the archive directory
        under a UTC timestamp, where retention and snapshots cover it; otherwise it is deleted.
        Use this to clear a chain break and start a clean HMAC chain. Returns a dict with the
        before/after entry count and the archive path (if any). An archive that cannot be
        written leaves the live log in place and says so — it used to delete it, which turned a
        failed rename into the loss of the whole audit trail.
        """
        with self._lock, self._rotation_lock():
            entries_before = 0
            archive_path: Path | None = None
            if self._path.exists():
                try:
                    entries_before = sum(
                        1
                        for line in self._path.read_text(encoding="utf-8").splitlines()
                        if line.strip()
                    )
                except OSError:
                    entries_before = 0
                if archive:
                    try:
                        archive_path = self._archive_live()
                    except OSError:
                        logger.warning("SEL archive failed; the live log is kept", exc_info=True)
                        return {
                            "rotated": False,
                            "entries_before": entries_before,
                            "entries_after": entries_before,
                            "archive_path": "",
                        }
                else:
                    self._path.unlink(missing_ok=True)
            self._last_hash = ""
        return {
            "rotated": True,
            "entries_before": entries_before,
            "entries_after": 0,
            "archive_path": str(archive_path) if archive_path else "",
        }

    def recent(
        self, limit: int = 100, *, match: Callable[[dict], bool] | None = None
    ) -> list[dict]:
        """The newest *limit* rows, newest first, as they may leave this process
        (:func:`row_for_outside`), reading only the file's tail. *match*, when given, keeps the
        rows it accepts and drops the rest before they are masked; it answers only whether a row
        is kept."""
        return [
            row_for_outside(row)
            for row in self._stored_rows(limit)
            if isinstance(row, dict) and (match is None or match(row))
        ]

    def _stored_rows(self, limit: int = 100) -> list[dict]:
        """The newest *limit* rows, newest first, as stored, reading only the file's tail. This
        module's own: a row handed out goes through :func:`row_for_outside` first."""
        result: list[dict] = []
        for line in reversed(self._tail_lines(limit)):
            try:
                result.append(json.loads(line))
            except json.JSONDecodeError:
                continue
            if len(result) >= limit:
                break
        return result

    def _resolve_audit_cursor(self, cursor: str) -> int | None:
        """Byte offset an audit cursor anchors at, or ``None`` if it no longer holds.

        The token is ``"<offset>.<event_id>"``. Both halves are checked, and a failure of
        either is a refusal rather than a fallback: the offset must still be the START of a
        line, and the record there must still be the one the cursor names. A ``prune()`` or
        ``rotate()`` rewrites the file, so a stale offset lands mid-record or on a different
        one — exactly the case that must fail CLOSED, because restarting from the newest
        record would re-serve the whole trail as if it were a fresh page.
        """
        raw_offset, _, event_id = cursor.partition(".")
        if not _:  # no separator — a bare id (the pre-#593 token) or junk
            return None
        try:
            offset = int(raw_offset)
        except ValueError:
            return None
        if offset < 0 or offset > self._size():
            return None
        try:
            with open(self._path, "rb") as f:
                if offset:
                    # A line START, or the cursor is pointing into the middle of a record.
                    f.seek(offset - 1)
                    if f.read(1) != b"\n":
                        return None
                else:
                    f.seek(0)
                line = f.readline()
        except OSError:
            return None
        if not line.strip():
            return None
        try:
            data = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return None
        if not isinstance(data, dict) or str(data.get("event_id", "")) != event_id:
            return None
        return offset

    def audit_page(
        self,
        *,
        limit: int = 50,
        cursor: str = "",
        filters: dict[str, str] | None = None,
        since: str = "",
        until: str = "",
        scan_budget: int | None = None,
    ) -> dict:
        """Return one filtered page of audit records, newest first, redacted.

        **Why a cursor and not an offset.** The log is append-only and this surface reads
        it newest-first, so a row ``offset`` is unstable by construction: append *k* entries
        between page 1 and page 2 and every element shifts *k* places toward the tail, so
        page 2 re-serves *k* rows the operator already saw — and a concurrent ``prune()``
        shifts the other way and SKIPS rows. Skipping rows in an audit trail is the
        failure that matters: the surface would omit events while looking complete.

        ``cursor`` is an opaque ``"<byte offset>.<event_id>"`` anchor on the last line the
        previous page looked at. A page is the next ``limit`` matching records strictly OLDER
        than that anchor. Appends land strictly newer than it, so they cannot enter or shift
        any page taken after it — pages 2..N are stable under concurrent writes, while page 1
        (no cursor) still shows the true live tail. An anchor that no longer holds returns
        ``cursor_found=False`` and the caller REFUSES.

        **The budget is not a wall (issue #593).** The anchor carries the byte position, so a
        page reads backward only from where the previous one stopped instead of re-reading the
        tail. ``scan_budget`` bounds ONE request's work; when it stops the walk early the page
        comes back with an anchor at the stopping point and ``truncated=True``, so the operator
        continues from there. This used to be a 50,000-line scan cap, bounding the whole
        LOG: measured on a 63,653-entry log, 13,653 rows (21.4%) were unreachable at any page
        depth, and every page — including the first — cost 2.1s because the newest 50,000 lines
        were read and split before the first row was chosen.

        Per-record ``integrity_ok`` is computed on the RAW line, before redaction — redacting
        first would rewrite the payload the HMAC covers and report every record as tampered.
        ``outcome_tone`` comes from the same table the filter pills do
        (:func:`audit_outcome_tone`), so a row cannot read green while a pill calls it a
        failure.
        """
        # Resolved at CALL time, not bound as a default: a default argument freezes the module
        # constant at import, which silently made the reachability rails below pass without the
        # budget ever biting. A bound already read by nobody is not a bound.
        budget = _AUDIT_PAGE_SCAN_BUDGET if scan_budget is None else scan_budget
        empty = {
            "events": [],
            "next_cursor": "",
            "scanned": 0,
            "truncated": False,
            "cursor_found": True,
        }
        if not self._path.exists():
            return empty
        end = self._size()
        if cursor:
            resolved = self._resolve_audit_cursor(cursor)
            if resolved is None:
                return {**empty, "cursor_found": False}
            end = resolved

        active = {k: v for k, v in (filters or {}).items() if v}
        page: list[tuple[int, dict]] = []
        next_cursor = ""
        truncated = False
        scanned = 0
        for offset, line in self._lines_backward(end):
            scanned += 1
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                data = None
            if isinstance(data, dict) and _audit_matches(data, active, since, until):
                if len(page) >= limit:
                    # One match BEYOND the page proves a next page exists, so a cursor is
                    # only ever handed out when it leads somewhere.
                    next_cursor = _audit_cursor(*page[-1])
                    break
                authentic = self._record_is_authentic(data)
                row = row_for_outside(data)
                row["integrity_ok"] = authentic
                row["outcome_tone"] = audit_outcome_tone(str(data.get("outcome", "")))
                page.append((offset, row))
            if scanned >= budget and offset > 0:
                # Out of budget with older bytes still on disk. Hand back an anchor here —
                # a bounded read that ENDS the walk is what made 21% of the log unreachable.
                truncated = True
                next_cursor = _audit_cursor(
                    offset, data if isinstance(data, dict) else {"event_id": ""}
                )
                break
        return {
            "events": [row for _offset, row in page],
            "next_cursor": next_cursor,
            "scanned": scanned,
            # This request stopped on its scan budget, not on the start of the log. Always
            # paired with a usable ``next_cursor``: reported so a consumer can say "still
            # looking" rather than "that is everything".
            "truncated": truncated,
            "cursor_found": True,
        }

    def _prune_plan(self, keep_days: int) -> tuple[list[str], int]:
        """Compute ``(kept_lines, removed_count)`` for the LIVE file without writing anything.
        Shared by ``prune`` and ``count_prunable`` so the measured deficit is exactly the number
        of entries a prune would drop."""
        if not self._path.exists():
            return [], 0
        from datetime import timedelta

        cutoff_str = (datetime.now(tz=timezone.utc) - timedelta(days=keep_days)).isoformat()

        lines = self._path.read_text(encoding="utf-8").splitlines()
        kept: list[str] = []
        removed = 0
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                if json.loads(line).get("timestamp", "") < cutoff_str:
                    removed += 1
                    continue
            except json.JSONDecodeError:
                removed += 1
                continue
            kept.append(line)
        return kept, removed

    @staticmethod
    def _entries_in(path: Path) -> int:
        try:
            with open(path, encoding="utf-8") as fh:
                return sum(1 for line in fh if line.strip())
        except OSError:
            return 0

    def count_prunable(self, keep_days: int = _RETENTION_DAYS) -> int:
        """Read-only count of entries a ``prune()`` would remove — aged-out rows of the live file
        plus every row of an archive retention would expire (the remediation engine's measured
        deficit for the SEL prune)."""
        live = self._prune_plan(keep_days)[1]
        return live + sum(self._entries_in(p) for p in self._expired_archives(keep_days))

    def prune(self, keep_days: int = _RETENTION_DAYS) -> int:
        """Apply retention. Returns the number of entries removed.

        Age is the only bound here: rows older than ``keep_days`` leave the live file, and a
        rotated file retention has expired leaves the archive. SIZE is the rotation's job
        (`_ROTATE_BYTES`), which bounds the live file by MOVING rows into the archive — the
        entry cap this used to apply bounded it by deleting the oldest rows, so a busy week
        erased the audit trail well inside the retention it claims. An archive removal is a
        state change of the audit trail itself, so it is recorded.
        """
        kept, removed = self._prune_plan(keep_days)
        if removed:
            with self._lock:
                atomic_write(self._path, "\n".join(kept) + "\n" if kept else "")
                self._last_hash = self._read_last_hash()
        with self._lock, self._rotation_lock():
            doomed = self._expired_archives(keep_days)
            archived_rows = sum(self._entries_in(p) for p in doomed)
            expired = self._expire_archives(keep_days)
        if expired:
            self.log_api_access(
                caller="sel",
                operation="sel.archive_expired",
                outcome="removed",
                resources=", ".join(expired)[:500],
                metadata={"keep_days": keep_days, "entries": archived_rows},
            )
        total = removed + (archived_rows if expired else 0)
        if total:
            logger.info("SEL pruned %d entries (keep_days=%d)", total, keep_days)
        return total


#: The interface a security-log row records work under, by the kind of its session key, when the
#: row names none. A run-owned stage session (``workflow``) is here because this is the table
#: ``log_tool_call`` actually reads: a helper elsewhere that returned "workflow" would have been a
#: parallel path the audit log never consults, leaving every run-owned tool call recorded as
#: ``channel``, the catch-all where unrecognized keys silently land, and "what did the run do"
#: unanswerable from the log even though every event is in it. A room member's own session
#: (``rooms.turn.session_key``) is the room's, which the catch-all would record as a chat
#: channel's. Any other key is a chat channel's.
_SOURCE_OF_KIND: tuple[tuple[session_keys.SessionKind, str], ...] = (
    (session_keys.WORKFLOW_STEP, "workflow"),
    (session_keys.DASHBOARD, "dashboard"),
    (session_keys.TRIGGER, "cron"),
    (session_keys.SUBAGENT, "subagent"),
    (session_keys.ROOM, "room"),
)


def _infer_source(session_key: str) -> str:
    """The interface a security-log row records *session_key*'s work under: its kind's
    (:data:`_SOURCE_OF_KIND`, ``session_keys.kind_of``), else a chat channel's."""
    kind = session_keys.kind_of(session_key or "")
    return next((source for row, source in _SOURCE_OF_KIND if row is kind), "channel")


def sel() -> SecurityEventLog:
    """Module-level accessor for the singleton SEL instance."""
    return SecurityEventLog()


def rows_since(operation: str, since: str, *, limit: int = 50) -> list[dict]:
    """This home's audit rows of *operation* at or after *since* (ISO-8601 UTC), newest first, at
    most *limit*, redacted. The log is written in time order, so the walk stops at its first row
    older than *since* and reads only that tail. It reads the file and nothing else: no key is
    made and no archive moved, so a Doctor on a fresh home writes nothing."""
    from personalclaw.config.loader import resolve_config_dir

    path = resolve_config_dir() / _SEL_FILE
    try:
        end = path.stat().st_size
    except OSError:
        return []
    found: list[dict] = []
    for _offset, line in _backward_lines(path, end):
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        if str(data.get("timestamp", "")) < since:
            break
        if data.get("operation") == operation:
            found.append(row_for_outside(data))
            if len(found) >= limit:
                break
    return found


def _writer() -> memory_writes.ScopeCarryingExecutor:
    """A thread of the log's own for the writes async code makes (:func:`sel_log_async`). Each
    write runs in its caller's context, so the row names the caller's scope."""
    return memory_writes.ScopeCarryingExecutor(
        max_workers=1, thread_name_prefix="ThreadPoolExecutor-security-log"
    )


#: The one thread every write from async code runs on, in the order asked. The writes take the
#: log's lock one at a time anyway, so one thread costs them nothing, and they leave the loop's
#: default executor to everything else: on a 4-CPU runner that pool is 8 threads, and a burst of
#: writes held up on the disk could hold every one of them while a file read or an upload waited.
#: A process forked from this one has none of its threads, so it makes its own.
_WRITER = _writer()


def _a_writer_of_its_own() -> None:
    global _WRITER
    _WRITER = _writer()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_a_writer_of_its_own)


async def sel_log_async(write: Callable[..., object], /, *args: object, **kwargs: object) -> None:
    """Write a security event from async code: ``write(*args, **kwargs)``, a
    :class:`SecurityEventLog` method or a helper that calls one, on the log's own thread
    (:data:`_WRITER`), awaited.

    A write is disk work: the log's file opened, appended to and closed, and on a home's first
    event its key made with an fsync. On the event loop that held every other request for as long
    as the disk took (0.35 s once, beside a large upload). Awaited, the caller still goes on only
    once the event is on disk, as a sync write lets it, so no event is lost to a process that
    dies after answering. The writes run one at a time in the order asked, so the HMAC chain
    follows the order the handlers wrote in, and each carries its caller's context, so the row
    names the same caller scope (:meth:`SecurityEventLog.log`). A caller cancelled while its
    write waits its turn goes on at once, and the write is still made: an event is not dropped
    because the request that caused it was given up.
    """
    call = functools.partial(write, *args, **kwargs)
    await asyncio.shield(asyncio.get_running_loop().run_in_executor(_WRITER, call))


def sel_log_soon(write: Callable[..., object], /, *args: object, **kwargs: object) -> None:
    """Hand a security event to the log's own thread (:data:`_WRITER`) and go on, from code that
    must not wait for the disk and cannot await: a supervisor's sync callback that may run on the
    event loop or on a reader thread. In the order asked, with its caller's context, like
    :func:`sel_log_async`; unlike it, a process that dies before the thread runs it loses the
    row, so it is only for a row nothing depends on being on disk before the caller goes on."""
    _WRITER.submit(functools.partial(write, *args, **kwargs))


class AuditKeyUnusable(OSError):
    """The security log's key cannot be read, or is empty, so this process signs no row: no row
    is ever signed with a key the gateway does not hold, and no process that cannot read the key
    makes one (:func:`read_or_make_key`)."""


def read_or_make_key(home: Path) -> bytes:
    """The key that signs the rows of *home*'s security log: read, and made only when there is
    none at all.

    A new key is written whole, 0600 from its first byte, and linked into place
    (``atomic_write.write_new_private``), so a key another process made first is never replaced:
    renamed over, it put every row the first had signed past the log's check. A key that cannot be
    read raises :class:`AuditKeyUnusable` instead of being made again: the sandbox keeps it from
    an agent-started process (``owner_only.AUDIT_FENCED``), which on macOS reads "not permitted"
    and on Linux an empty file in its place, and a key such a process made would sign rows the
    gateway's check refuses, or replace the gateway's own. An empty key raises too."""
    path = Path(home) / _HMAC_KEY_FILE
    for _attempt in range(2):
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            key = os.urandom(32)
            try:
                if write_new_private(path, key, fsync=True):
                    return key
            except OSError as exc:
                raise AuditKeyUnusable(
                    f"the security log's key {path} could not be made "
                    f"({exc.strerror or type(exc).__name__}), so no row is signed here"
                ) from exc
            continue  # another process made it first: its key is the one
        except OSError as exc:
            raise AuditKeyUnusable(
                f"the security log's key {path} cannot be read "
                f"({exc.strerror or type(exc).__name__}), so no row is signed here and no other "
                "key is made in its place"
            ) from exc
        if not key:
            raise AuditKeyUnusable(
                f"the security log's key {path} is empty, so no row is signed here and no other "
                "key is made in its place"
            )
        return key
    raise AuditKeyUnusable(f"the security log's key {path} came and went while it was read")


#: How this process hands a security-log row to its gateway, when it holds no key
#: (:func:`report_rows_to_the_gateway`): the row's fields in, whether the gateway took it out.
_REPORTER: Callable[[dict], bool] | None = None
#: What this process says it is, in each row it reports (``sel_intake.REPORTED_BY``).
_REPORTED_BY_PROCESS = ""


def report_rows_to_the_gateway(send: Callable[[dict], bool], *, process: str) -> None:
    """From now on this process holds no key and writes no row: each row is handed, unsigned, to
    the gateway through *send*, which signs it and records that *process* reported it
    (``sel_intake``); a row the gateway did not take is left in the spool for it to take later
    (:func:`spool_row`); and a row neither takes is said in this process's own log, masked.

    For the tool server an agent CLI runs (``mcp_core.run_mcp_core_server``), alone: it runs in
    the CLI's sandbox, which keeps the log's key from it and the log and its archive unchangeable
    by it (``owner_only.AUDIT_FENCED``). Called before its first row."""
    global _REPORTER, _REPORTED_BY_PROCESS
    _REPORTER = send
    _REPORTED_BY_PROCESS = process


def spool_row(home: Path, row: dict, *, process: str) -> Path:
    """Leave *row*, which the gateway did not take, in *home*'s spool, one file a row, written
    whole: the gateway takes it in, signs it and records it as reported through the spool
    (``sel_intake.take_in_spool``). Raises when the spool cannot take it.

    A process a wrapped launch runs writes into that launch's own folder of the spool, the one
    its environment names (``owner_only.AUDIT_SPOOL_LAUNCH_ENV``) and the only one its sandbox
    lets it write; a process run without a sandbox writes into the spool itself."""
    from personalclaw.owner_only import AUDIT_SPOOL_LAUNCH_ENV, spool_launch

    spool = Path(home) / _SPOOL_DIR
    launch = spool_launch(os.environ.get(AUDIT_SPOOL_LAUNCH_ENV))
    if launch:
        spool = spool / launch
    name = f"{os.getpid()}-{time.time_ns()}-{uuid.uuid4().hex[:12]}.json"
    payload = {"row": row, "process": process, "pid": os.getpid()}
    atomic_write(spool / name, json.dumps(payload, sort_keys=True))
    return spool / name
