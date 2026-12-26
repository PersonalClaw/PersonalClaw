"""Inbox — persisted message state read by the dashboard Inbox page.

Holds the inbox entity (items, per-user/channel state, retention) that the
dashboard inbox handlers read and mutate. Live message ingestion is provided
separately by the message-source providers in ``personalclaw.inbox_providers``.
"""

import json
import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable

from personalclaw import notification_addressing, notification_kinds, record_files
from personalclaw.atomic_write import atomic_write
from personalclaw.config import loader as config_loader
from personalclaw.security import redact_for_display


def config_dir() -> Path:
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()


logger = logging.getLogger(__name__)

__all__ = [
    "Classification",
    "Confidence",
    "ItemStatus",
    "InboxStore",
    "InboxItem",
    "InboxState",
    "UserResolver",
    "ItemKind",
    "OPEN_STATUSES",
    "NON_CHANNEL_KINDS",
    "SOURCE_DECLARABLE_KINDS",
    "make_item_id",
    "emit_attention_item",
    "set_item_status",
    "evaluate_alert",
    "notify_inbox_alert",
    "owner_view",
    "redact_item",
    "judgment_producers",
    "FEEDBACK_TARGETS",
]


def _local_username() -> str:
    """The local owner's attribution handle, or ``""``. Imported lazily, never raises.

    Lazy for the reason ``config_dir`` above is defined rather than imported: this module is
    imported early and ``identity`` reads config.
    """
    try:
        from personalclaw.identity import current_username

        return current_username()
    except Exception:  # noqa: BLE001 — attribution must never fail an inbox write
        logger.debug("inbox: username unreadable — storing without attribution")
        return ""


def _local_harness() -> str:
    """This harness's stable id, or ``""``. Reuses ``durability``'s, never mints a new one."""
    try:
        from personalclaw.durability.shards import machine_id

        return machine_id(config_dir())
    except Exception:  # noqa: BLE001 — same posture as the username above
        logger.debug("inbox: machine id unreadable — storing without origin")
        return ""


def owner_view(items: "Iterable[InboxItem]", owner: str) -> "list[InboxItem]":
    """The subset of *items* that counts as *owner*'s — the ONE owner-counter scope.

    Every "my items" count and the ``?mine=1`` filter go through this, so the counter and
    the filter cannot disagree about what "mine" means. It is a thin wrapper over
    :meth:`InboxItem.belongs_to` on purpose: the conformance kit
    (``personalclaw.sdk.shared_store``) asserts a provider's owner view agrees with its
    ``belongs_to`` on EVERY record, and the cheapest way to guarantee that is to have no
    second implementation to diverge.
    """
    return [i for i in items if i.belongs_to(owner)]


_STATE_FILE = "inbox_state.json"
_ITEMS_FILE = "inbox.json"
_USER_CACHE_TTL = 86400  # 24 hours


# ── Models ──


class ItemStatus(str, Enum):
    """The attention lifecycle: PENDING → SEEN → HANDLED | DISMISSED | EXPIRED.

    SENT predates the others and is specific to reply-drafts (a draft was sent at the
    source); it stays because those items exist on disk and it means something the other
    four don't.

    FILTERED is a fifth terminal-until-restored state: a verifiable kind whose rule
    opted into verification was REFUTED by the second-opinion pass, so its row was persisted
    but its notification withheld. Restore flips it back to PENDING and fires the withheld
    notification once — so a false positive is recoverable, never a silent drop. A decision
    (``NotificationKind.decision``) is never verifiable, so it is never FILTERED.
    """

    PENDING = "pending"
    SEEN = "seen"  # surfaced to the user but not yet acted on — the read/unread boundary
    SENT = "sent"
    DISMISSED = "dismissed"
    HANDLED = "handled"  # user replied at the source (or via inbox reply routing)
    FILTERED = "filtered"  # withheld by verification; restorable to PENDING
    #: The request ended before anyone answered it, and ``refs.ended`` says why: an approval that
    #: ran out of time, or whose work stopped first (its loop was stopped, the gateway restarted).
    #: Not HANDLED: nobody decided anything, and "Handled" claimed a decision nobody made.
    EXPIRED = "expired"


#: **The one definition of "open"** — a row that still wants the user. Every count, filter,
#: chip, badge, sweep, dedup check and digest lane in the product reads THIS set, and nothing
#: re-spells it (`test_inbox_open_status_is_one_owner` counts the spellings and fails at two).
#:
#: 🔴 It exists because two definitions coexisted on one screen. `/api/inbox/status` published
#: `pending_count` (PENDING only) while every filter and kind chip used `pending|seen` — measured
#: on a seeded store: header **33**, Open filter **37**, four `seen` rows apart. Neither number
#: was wrong on its own terms, so neither side looked broken. Worse: the UI marks a row SEEN the
#: moment you open it, so merely GLANCING at an item decremented the header (33 → 32, measured)
#: without resolving anything, and the destructive `dismiss-all` confirm sized itself from the
#: same field — it offered to "dismiss all 33 pending items" and swept 37 (issue 493).
#:
#: SEEN is IN, and that is the whole decision: "I have looked at this" is not "I have dealt with
#: this". Attention state must change when the user ACTS, never because they read a row — a count
#: that falls when you look at it teaches the user the count means nothing. The read/unread
#: distinction is real and keeps its own surface: the row-level accent rail and unread dot key off
#: `status == PENDING` (see `InboxPage`), which is where "new" belongs — a row, not a total.
#:
#: It is a POSITIVE set rather than "everything except the resolved ones": the complement lives in
#: `test_inbox_open_status_is_one_owner`, which asserts the two PARTITION :class:`ItemStatus`
#: exactly. A new member therefore fails a test until someone decides which side it falls on,
#: instead of silently defaulting into whichever half a subtraction happened to pick — and no
#: second constant sits here with only a test to read it.
#:
#: Two functions also turn on it in OPPOSITE directions and must agree exactly:
#: :func:`_find_open_by_dedup` SUPPRESSES a re-emission while a row is open, and
#: :func:`resolve_attention_items` CLOSES rows that are open. If those sets ever diverged a row
#: could be "resolved" and still swallow the next occurrence — the compounding failure #335
#: measured (a stale demand that cannot be cleared, plus a real later demand that never
#: arrives). One constant makes resolution and re-arming the same event by construction.
OPEN_STATUSES: frozenset[str] = frozenset({ItemStatus.PENDING.value, ItemStatus.SEEN.value})

#: Why a request the previous gateway process was holding ended (``refs.ended``): an approval's
#: answer is awaited in memory, so none outlives a restart.
GATEWAY_RESTARTED = "the gateway restarted before anyone answered"


class ItemKind(str, Enum):
    """What kind of thing is asking for attention.

    ``MESSAGE`` is the default so every item written before this existed stays valid —
    the inbox began as a channel-message surface, and that is exactly what those items are.
    """

    MESSAGE = "message"
    MENTION = "mention"
    EMAIL = "email"
    AGENT_REQUEST = "agent_request"
    PROPOSAL = "proposal"
    NEEDS_INPUT = "needs_input"
    DIGEST = "digest"
    SYSTEM = "system"
    #: A note the USER wrote. Every other member above is synthesized by the
    #: system — a rule fired, a run needs input, a source polled something in — so the
    #: value spells out the provenance rather than leaving it to be inferred from
    #: ``source``: a consumer that reads ``item_kind == "user_note"`` knows the text is
    #: the user's own words without a second field lookup. Named ``user_note`` and not
    #: ``note`` for exactly that reason; the system could one day write a note too.
    USER_NOTE = "user_note"


#: Kinds with no channel behind them: no draft, no reply routing, no send affordance.
#: The UI uses this to decide whether a row gets reply machinery at all.
NON_CHANNEL_KINDS = frozenset(
    {
        ItemKind.AGENT_REQUEST.value,
        ItemKind.PROPOSAL.value,
        ItemKind.NEEDS_INPUT.value,
        ItemKind.DIGEST.value,
        ItemKind.SYSTEM.value,
        # A note has no sender to reply TO — the user wrote it. Rendering the reply
        # machinery would offer to send the note back to whoever typed it.
        ItemKind.USER_NOTE.value,
    }
)

#: The kinds a MESSAGE SOURCE may declare for its own items (``IncomingMessage.kind``).
#:
#: Exactly the channel-shaped kinds — everything in :class:`ItemKind` that is NOT in
#: :data:`NON_CHANNEL_KINDS`. Enumerated literally rather than computed by subtraction so
#: both ends read as a closed set at a glance; ``test_inbox_item_kind_seam`` asserts the
#: two stay equal, so adding an enum member cannot silently skip this decision.
#:
#: The narrowing is the point: the non-channel kinds are core's OWN attention vocabulary,
#: raised only through :func:`emit_attention_item` with the ``refs`` that make them
#: actionable. A source that could claim ``proposal`` would produce a row with no refs,
#: no deep-link and no reply — a dead row wearing a live kind's chip.
SOURCE_DECLARABLE_KINDS = frozenset(
    {
        ItemKind.MESSAGE.value,
        ItemKind.MENTION.value,
        ItemKind.EMAIL.value,
    }
)


def make_item_id(kind: str, *, now: float | None = None) -> str:
    """An id for a non-channel item: ``{kind}_{uuid8}_{ts}``.

    **The trailing ``_{ts}`` is load-bearing.** ``InboxItem.ts`` rsplits the id on the last
    underscore, and sorting/retention both read that property — an id without a numeric
    tail would silently sort as if it had no timestamp. The uuid8 in the middle is what
    keeps two same-second items of the same kind distinct, which ``{channel}_{ts}`` got for
    free from the channel's own message ids.
    """
    stamp = time.time() if now is None else now
    return f"{kind}_{uuid.uuid4().hex[:8]}_{stamp:.6f}"


class Classification(str, Enum):
    NEEDS_REPLY = "needs_reply"
    FYI = "fyi"
    NOISE = "noise"


class Confidence(str, Enum):
    HIGH = "high"
    NEEDS_REVIEW = "needs_review"
    ESCALATE = "escalate"
    # A manual reclassification: the verdict is the USER's, so no machine confidence
    # describes it. Written by the dashboard's Reclassify control alongside the new
    # classification — the pair travels together so the UI never shows the model's
    # confidence in a verdict the user has overridden.
    USER = "user"


#: The type each externally-updatable item field must hold.
#:
#: `isinstance`, deliberately, NOT `type(v) is` — every one of the four string fields is
#: legitimately written with a `str`-subclassing enum member by callers inside this package
#: (`handlers_inbox` passes `ItemStatus.DISMISSED` itself, not its `.value`), and an exact-type
#: check would refuse the codebase's own writes.
#:
#: Every field here HAS a dataclass default, which is what lets :meth:`InboxItem.from_dict`
#: repair a wrong-typed stored value by dropping it. Adding a field with no default would
#: break that, so the pairing is pinned by a test rather than left to be remembered.
_UPDATABLE_FIELD_TYPES: dict[str, type] = {
    "status": str,
    "draft": str,
    "classification": str,
    "confidence": str,
    "favorited": bool,
}

#: Python type → the word a client understands, so a refusal names the wire shape it
#: expected instead of leaking `dict`/`NoneType` at an HTTP boundary.
_WIRE_TYPE_NAMES: dict[type, str] = {
    str: "string",
    bool: "boolean",
    int: "number",
    float: "number",
    dict: "object",
    list: "array",
    type(None): "null",
}


def _wire_type_name(t: type) -> str:
    return _WIRE_TYPE_NAMES.get(t, t.__name__)


class InboxFieldTypeError(ValueError):
    """An item-field write named a value of the wrong type.

    Raised BEFORE anything is persisted. The value is never echoed back — only the type
    names — because the caller controls it and it may be arbitrarily large.
    """

    def __init__(self, field: str, expected: type, value: Any) -> None:
        self.field = field
        super().__init__(
            f"{field} must be a {_wire_type_name(expected)}, " f"got {_wire_type_name(type(value))}"
        )


def validate_updatable_fields(fields: dict[str, Any]) -> None:
    """Raise :class:`InboxFieldTypeError` on the first wrong-typed field.

    One implementation, two call sites: the HTTP handler runs it *before* its dismiss /
    mute / favorite side effects (so a refused request mutates nothing), and
    :meth:`InboxStore.update` runs it again for the three callers that never touch HTTP.
    """
    for key, value in fields.items():
        expected = _UPDATABLE_FIELD_TYPES.get(key)
        if expected is not None and not isinstance(value, expected):
            raise InboxFieldTypeError(key, expected, value)


@dataclass
class InboxItem:
    """A message surfaced by Inbox with an optional draft reply."""

    #: Unique, and ends ``_{ts}`` (:attr:`ts`). A polled row's is ``inbox_service.polled_item_id``.
    id: str
    channel: str
    channel_name: str
    thread_ts: str | None
    message: str
    sender_id: str
    sender_name: str
    thread_context: list[dict[str, str]] = field(default_factory=list)
    # The VALUES, as a row read back from the file holds them. With the enum members as defaults,
    # a row raised in this process differed from the same row after a restart: `str()` of a member
    # is "ItemStatus.PENDING", so a reader comparing `str(item.status)` (the triage digest's
    # collector) skipped every row raised since the gateway started.
    #: The triage verdict (:class:`Classification`), or ``""`` while nobody has made one: a
    #: message waiting for the sorter (:mod:`personalclaw.inbox_sorting`), and every row that is
    #: not a message. The default used to be ``needs_reply``, so every row read "Needs reply"
    #: before anything had read it.
    classification: str = ""
    draft: str = ""
    #: How sure the verdict's maker was (:class:`Confidence`), ``user`` for her own verdict, or
    #: ``""`` where nobody made one or a machine certainty would describe nothing.
    confidence: str = ""
    status: str = ItemStatus.PENDING.value
    created_at: float = 0.0
    context_summary: str = ""  # what context the LLM used for drafting
    # Which source provider produced this item — its ``source_name`` (native /
    # filesystem / an app-contributed channel source / …).
    source: str = "native"
    # Whether this item's source supports a user reply (drives the UI Send gate).
    # Native agent-posted questions route the reply back to the posting agent's
    # session (reply_target); poll-based sources reply through their provider.
    can_reply: bool = False
    #: Where a reply to this row goes. Native: the posting agent's session key. Polled: the
    #: source's own id for the message (``IncomingMessage.id``), which ``send_reply`` is given.
    reply_target: str = ""
    #: When the reply in ``draft`` was sent (``POST /api/inbox/send``), epoch seconds; 0 while
    #: none was. What lets the detail panel say "Sent" of a handled row's text, which a row marked
    #: handled with an unsent draft must not.
    replied_at: float = 0.0
    # Whether the user favorited this item — a strong positive engagement signal
    # feeding the engagement-ranking multiplier (tolerant from_dict makes it back-compat).
    favorited: bool = False
    # What kind of attention this item wants. Defaults to `message` so every item written
    # before the inbox became a general attention store stays valid and unchanged.
    item_kind: str = ItemKind.MESSAGE.value
    # Ids of the things this item is ABOUT: {"session":…, "loop":…, "skill_proposal": pid,
    # "workflow":…}. Deep-linking is what makes a needs_input row actionable rather than a
    # notification with extra steps.
    refs: dict = field(default_factory=dict)
    #: The files the message came with, as `attachments.keep` listed them: ``{"id", "name",
    #: "mimetype", "size"}`` and ``"file"`` when kept, or ``"not_kept"`` saying why. Set when the
    #: row is made and never by a client, so it is not an updatable field.
    attachments: list = field(default_factory=list)
    # ── Attribution ──────────────────────────────────────────────────────────────────
    # WHO this item is for, and WHICH harness minted it. Same two fields, same names and
    # same defaults as `WorkflowRun` (`workflows/models.py:942-943`) — a shared inbox that
    # invented its own attribution vocabulary would be a second dialect of a question `WorkflowRun`
    # already answered. Stamped once, in `InboxStore.add`, from the same two primitives
    # (`identity.current_username()` and `durability.shards.machine_id`).
    #
    # Deliberately NOT in `_UPDATABLE_FIELD_TYPES`: that set is pinned equal to the HTTP
    # allowlist `handlers_inbox._UPDATABLE_FIELDS`, so putting attribution there would let
    # `PUT /api/inbox/{id}` re-attribute somebody else's item to the owner — laundering
    # foreign content into owner intent, which is the one thing this change's fencing exists to
    # prevent. Attribution is set at creation and never by a client.
    owner_username: str = ""
    origin_harness: str = ""
    #: The prompt that produced ``classification`` (its ref, ``provider:name``), written by the
    #: sorter with the verdict and cleared when anyone else sets one. A verdict on the row is
    #: rated against this, and only this (:func:`judgment_producers`).
    classified_by: str = ""
    #: Why the sorter could not sort this message, in a sentence; ``""`` when it did or has not
    #: tried. Sorting it again (``POST /api/inbox/{id}/sort``) clears it.
    classify_error: str = ""
    #: The prompt that wrote ``draft`` (its ref), or ``""`` when the text on the row is not that
    #: prompt's: written or saved by her, or put there by anything else.
    drafted_by: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = self.ts
        return d

    def belongs_to(self, username: str) -> bool:
        """Whether this item counts as *username*'s for a "my items" counter.

        Mirrors :meth:`personalclaw.workflows.models.WorkflowRun.belongs_to` exactly, and
        for the same reason: an UNATTRIBUTED item reads as the local owner's (that is the
        shipped bargain — every item written before the inbox knew about attribution stays
        the owner's), an item attributed to somebody ELSE does not count, and an empty
        *username* counts everything (a single-user install with no username configured
        behaves exactly as it did before this field existed).

        This is the predicate the owner-scoped counters and ``?mine=1`` share, so a
        hand-rolled scope cannot diverge from it on the empty-attribution edge — the F3
        failure mode ``docs/architecture/shared-store-provider-conformance.md`` names.
        """
        owner = (username or "").strip().lower()
        if not owner:
            return True
        author = (self.owner_username or "").strip().lower()
        return not author or author == owner

    def authored_by(self, username: str) -> bool:
        """Whether this item is EXACTLY attributed to *username*.

        Distinct from :meth:`belongs_to`, and both are needed — they answer two different
        questions and one key cannot answer both. "Is this mine?" (``belongs_to``) treats an
        unattributed item as the owner's; "show me only Dana's items" (``authored_by``) must
        not, or every unattributed row would appear under every owner's filter in the shared
        view. Using ``belongs_to`` for per-owner filtering is the bug this pair prevents.
        """
        who = (username or "").strip().lower()
        return bool(who) and (self.owner_username or "").strip().lower() == who

    @property
    def ts(self) -> str:
        """Message timestamp: the tail of the item id, which every id ends with (``…_{ts}``)."""
        return self.id.rsplit("_", 1)[-1]

    @property
    def thread_key(self) -> str:
        """What muting this row's thread mutes: the thread it is in, or, for the first message
        of one, what the rest of that thread will name as their thread.

        That is the message's own id at its source (a chat message's ts, a mail's Message-ID),
        which a polled row keeps as its ``reply_target``. The id was parsed out of the row id
        instead, whose tail is a float's spelling of the time, so a mute of a chat message whose
        ts ended in a zero named no thread at all. A row with neither mutes itself only.

        THE derivation: ``PUT /api/inbox/{id}``'s ``mute_thread`` and the inbox-op action's both
        read it, since a mute written under another key is one the other cannot find."""
        if self.thread_ts:
            return str(self.thread_ts)
        if self.source != "native" and self.reply_target:
            return self.reply_target
        return self.id

    @classmethod
    def from_dict(cls, d: dict) -> "InboxItem":
        """Rebuild an item from stored JSON, dropping what it cannot hold.

        Already tolerant of *unknown* keys (that is what kept `favorited` back-compatible).
        This extends the same tolerance to a wrong-typed value, and it is a repair, not
        belt-and-braces: a stored `draft` that is an object made `redact_item` raise
        ``TypeError`` for every reader, so one poisoned item took out `GET /api/inbox`
        entirely — permanently, because the poison was on disk. Dropping the value falls the
        field back to its dataclass default and the inbox loads again.

        Only fields in :data:`_UPDATABLE_FIELD_TYPES` are dropped, and every one of those has
        a default. A required field is left alone so a genuinely unreadable record still
        fails loudly at construction instead of being silently invented.
        """
        clean: dict[str, Any] = {}
        for key, value in d.items():
            if key not in cls.__dataclass_fields__:
                continue
            expected = _UPDATABLE_FIELD_TYPES.get(key)
            if expected is not None and not isinstance(value, expected):
                logger.warning(
                    "inbox item %s: stored %s is a %s, not a %s — falling back to the default",
                    d.get("id", "<no id>"),
                    key,
                    _wire_type_name(type(value)),
                    _wire_type_name(expected),
                )
                continue
            clean[key] = value
        if "classified_by" not in d:
            _drop_unmade_verdict(clean)
        return cls(**clean)


def _drop_unmade_verdict(row: dict[str, Any]) -> None:
    """Clear the verdict a row stored before verdicts named their maker carries, where nobody
    made it.

    Every such row was stamped when it was made: a message ``needs_reply`` / ``needs_review``,
    every other kind ``needs_reply`` / ``high``. Nothing ever sorted one, so those are cleared,
    and a message among them is then sorted like any new one. Kept: her own verdict
    (``confidence`` ``user``), and the kind an agent's post or a digest was given when it was
    made (``post_to_inbox``'s question or notice, a digest's FYI), without a confidence no maker
    had. A row written since carries ``classified_by``, so this runs once per row.
    """
    if row.get("confidence") == Confidence.USER.value:
        return
    if row.get("source") not in ("native", "digest"):
        row["classification"] = ""
    row["confidence"] = ""


#: What of an item is where THIS machine is with it rather than what came in: its triage, what was
#: drafted or sent here, and the owner's star. Another machine reads and handles the same item on
#: its own, so two homes compare an item without them (:func:`item_what_it_is`).
_TRIAGE_FIELDS: tuple[str, ...] = (
    "status",
    "classification",
    "confidence",
    "classified_by",
    "classify_error",
    "drafted_by",
    "draft",
    "context_summary",
    "replied_at",
    "favorited",
)


def item_what_it_is(row: dict) -> dict:
    """A stored item as it came in, without where this machine is with it (:data:`_TRIAGE_FIELDS`).
    What two homes compare to tell whether either changed an item, so reading, answering or
    starring one on each is never an edit to review."""
    return {name: value for name, value in row.items() if name not in _TRIAGE_FIELDS}


# ── User Resolver ──


class UserResolver:
    """Caches user id → display name (persisted with the inbox state). Names are
    resolved by the message source that has the channel client; this just stores them."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[str, float]] = {}  # user_id → (name, ts)

    def load(self, data: dict[str, Any]) -> None:
        for uid, entry in data.items():
            if isinstance(entry, dict):
                self._cache[uid] = (entry.get("name", uid), entry.get("ts", 0.0))

    def dump(self) -> dict[str, Any]:
        return {uid: {"name": n, "ts": ts} for uid, (n, ts) in self._cache.items()}

    def get_cached(self, user_id: str) -> str | None:
        entry = self._cache.get(user_id)
        if entry and (time.time() - entry[1]) < _USER_CACHE_TTL:
            return entry[0]
        return None

    def put(self, user_id: str, name: str) -> None:
        self._cache[user_id] = (name, time.time())


# ── State Persistence ──


class InboxState:
    """Persists polling state, user cache, and dismissed/muted sets."""

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (config_dir() / _STATE_FILE)
        self.last_read_ts: dict[str, str] = {}  # channel_id → ts
        self.channel_names: dict[str, str] = {}  # channel_id → display name
        self.dismissed: set[str] = set()  # item IDs
        self.muted_threads: set[str] = set()  # thread_ts values
        self.active_threads: dict[str, dict[str, str]] = {}  # channel → {thread_ts → last_reply_ts}
        self.user_resolver = UserResolver()
        self._user_alias: str | None = None

    def load(self) -> None:
        if self._path.exists():
            try:
                data = json.loads(self._path.read_text())
                self.last_read_ts.clear()
                self.channel_names.clear()
                self.dismissed.clear()
                self.muted_threads.clear()
                self.last_read_ts.update(data.get("last_read_ts", {}))
                self.channel_names.update(data.get("channel_names", {}))
                self.dismissed.update(data.get("dismissed", []))
                self.muted_threads.update(data.get("muted_threads", []))
                self.user_resolver.load(data.get("user_cache", {}))
            except (json.JSONDecodeError, OSError):
                logger.warning("Failed to load inbox state, starting fresh")

    def save(self) -> None:
        data = {
            "last_read_ts": self.last_read_ts,
            "channel_names": self.channel_names,
            "dismissed": list(self.dismissed),
            "muted_threads": list(self.muted_threads),
            "user_cache": self.user_resolver.dump(),
        }
        try:
            atomic_write(self._path, json.dumps(data, indent=2), mode=0o600)
        except OSError:
            logger.warning("Failed to save inbox state")

    def _stale_dismissed(self, retention_hours: float) -> set[str]:
        """Dismissed IDs older than *retention_hours* — the set behind both the count and
        the prune, so the read-only magnitude the remediation engine measures and
        the mutation it drives can never disagree. Snapshots ``dismissed`` first: the count
        runs on the engine's worker thread while the loop may add a dismissal."""
        cutoff = time.time() - (retention_hours * 3600)
        stale: set[str] = set()
        for did in set(self.dismissed):
            parts = did.rsplit("_", 1)
            try:
                if float(parts[-1]) < cutoff:
                    stale.add(did)
            except (ValueError, IndexError):
                stale.add(did)
        return stale

    def count_prunable_dismissed(self, retention_hours: float = 168.0) -> int:
        """How many dismissed IDs a prune would drop right now — read-only."""
        return len(self._stale_dismissed(retention_hours))

    def prune_dismissed(self, retention_hours: float = 168.0) -> int:
        """Remove dismissed IDs older than retention_hours."""
        stale = self._stale_dismissed(retention_hours)
        self.dismissed -= stale
        return len(stale)


# ── Inbox (item storage) ──

#: Where ``inbox.json`` keeps its items.
_ITEMS = record_files.Shape(key="items")


def _item_form(record: dict) -> dict:
    """A stored item as :class:`InboxStore` holds and writes it."""
    return InboxItem.from_dict(record).to_dict()


class InboxStore:
    """Persists InboxItems to disk.

    Holds them in memory between writes, and the file has other writers: a sync bringing another
    machine's items in, a restore's merge bringing items back, a store opened elsewhere in this
    process. So a write keeps what they wrote since this store read or wrote the file, and
    :meth:`refresh` takes it in (``record_files.written`` / ``taken_in``): writing the items read
    before would have put the file back as it was.

    Rows come and go on worker threads too, so every walk of :attr:`items` in this file is over a
    copy: a row that arrived in the middle of one made it fail, and lost the note or the save.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path or (config_dir() / _ITEMS_FILE)
        self.items: dict[str, InboxItem] = {}  # id → item
        self._dirty = False
        #: Held over the whole of a save, so none writes rows it read before another's write.
        self._saving = threading.Lock()
        self._kept = record_files.Kept(normalize=_item_form)

    def load(self) -> None:
        """Read ``inbox.json``. A file that cannot be read loads no item and is never written
        over: every save refuses until it can be read (``record_files.Kept.could_not_read``)."""
        if not self._path.exists():
            return
        at = record_files.stamp(self._path)
        try:
            records = record_files.records(self._path, _ITEMS)
        except record_files.Unreadable as found:
            self._kept.could_not_read(at, found)
            return
        self.items.clear()
        for d in records:
            item = InboxItem.from_dict(d)
            self.items[item.id] = item
        self._dirty = False
        self._kept.took(at, self._held())

    def _held(self) -> list[dict]:
        return [item.to_dict() for item in list(self.items.values())]

    def save(self) -> None:
        """Write the items held. Over a file that cannot be read nothing is written and the items
        stay pending: an arriving item is not lost, and lands with what the file holds at the
        first save after it can be read again (which the refusal, logged once, says how to do)."""
        with self._saving:
            # Cleared before the items are read, so one that arrives while they are written stays
            # pending, for its own flush.
            self._dirty = False
            saved = False
            try:
                record_files.written(self._path, _ITEMS, self._kept, self._held(), self._write)
                saved = True
            except record_files.Unreadable:
                logger.debug("inbox items kept pending: %s cannot be read", self._path)
            except OSError:
                logger.warning("Failed to save inbox items")
            finally:
                if not saved:
                    self._dirty = True

    def _write(self, records: list[dict]) -> None:
        atomic_write(self._path, json.dumps({"items": records}, indent=2), mode=0o600)

    def refresh(self) -> int:
        """Take in what another writer put in the file since this store last read or wrote it —
        an item a sync brought from another machine, one a restore's merge brought back, or one
        another store changed or removed — unless this store changed the same item since. Returns
        how many items that moved."""
        held = {item_id: item.to_dict() for item_id, item in list(self.items.items())}
        moves = record_files.taken_in(self._path, _ITEMS, self._kept, held)
        moved: list[InboxItem] = []
        for item_id, record in moves.items():
            if record is None:
                gone = self.items.pop(item_id, None)
                if gone is not None:
                    moved.append(gone)
                continue
            try:
                self.items[item_id] = InboxItem.from_dict(record)
                moved.append(self.items[item_id])
            except (TypeError, ValueError):
                logger.warning("inbox item %s could not be read, so it is not shown", item_id)
        # A row the waiting list lists that came or went with the file rings it, as a status
        # move does (:func:`set_item_status`).
        _ring_waiting(None, moved)
        return len(moves)

    def add(self, item: InboxItem) -> None:
        """Store *item*, stamping attribution when it carries none.

        The ONE creation seam, mirroring the workflow store's single stamping point in
        ``workflows/store.py:264-271``. Every source — the native push sink, the poll
        providers, digests, app-raised proposals — arrives here, so attribution cannot be
        forgotten by one of them.

        A value already SET is preserved: that is how a shared source hands over a
        teammate's item without this seam overwriting it into the owner's own. And an
        unresolvable username stays ``""``, which :meth:`InboxItem.belongs_to` reads as the
        owner's — today's single-user behaviour, unchanged.

        ``load()`` does not come through here (it constructs via ``from_dict`` straight into
        ``items``), so re-reading the store never re-stamps a stored item with today's
        identity — which would silently re-attribute history.
        """
        if not item.owner_username:
            item.owner_username = _local_username()
        if not item.origin_harness:
            item.origin_harness = _local_harness()
        self.items[item.id] = item
        self._dirty = True

    def flush(self) -> None:
        """Save to disk if there are pending changes."""
        if self._dirty:
            self.save()

    def update(self, item_id: str, **kwargs: Any) -> InboxItem | None:
        """Apply field updates and persist. Raises :class:`InboxFieldTypeError` on a
        wrong-typed value, having written nothing.

        Validation is a separate pass over ALL of *kwargs* before the first `setattr`, so a
        two-field write with one bad field is refused whole rather than half-applied. The
        old single loop reached `self.save()` with the bad value already on the item.

        ``status`` is refused: moving a row is not a field write but :func:`set_item_status`,
        which also tells every open surface and reads the row's notification when it closes.
        A status written here closed the row and left its bell notification unread.
        """
        if "status" in kwargs:
            raise TypeError("an inbox row's status moves through inbox.set_item_status")
        item = self.items.get(item_id)
        if not item:
            return None
        validate_updatable_fields(kwargs)
        for k, v in kwargs.items():
            if hasattr(item, k):
                setattr(item, k, v)
        self.save()
        return item

    def update_many(self, changes: dict[str, dict[str, Any]]) -> list[InboxItem]:
        """:meth:`update` for several rows at once, written in ONE save: ``{item_id: fields}``.

        Every row's fields are validated before the first is applied, so one bad value refuses
        the whole write. An id no longer in the store is skipped. Returns the rows changed."""
        if any("status" in fields for fields in changes.values()):
            raise TypeError("an inbox row's status moves through inbox.set_item_status")
        for fields in changes.values():
            validate_updatable_fields(fields)
        changed: list[InboxItem] = []
        for item_id, fields in changes.items():
            item = self.items.get(item_id)
            if item is None:
                continue
            for k, v in fields.items():
                if hasattr(item, k):
                    setattr(item, k, v)
            changed.append(item)
        if changed:
            self.save()
        return changed

    def pending(self) -> list[InboxItem]:
        return [i for i in list(self.items.values()) if i.status == ItemStatus.PENDING]

    def open_items(self) -> list[InboxItem]:
        """Every item still awaiting a decision — :data:`OPEN_STATUSES`.

        **The count surface.** "How many are waiting for me", "clear everything waiting for me"
        and "which kinds have work in them" are all this one list, because they are all one
        question. An earlier version of this docstring claimed the badge should instead count
        `pending` so it "does not keep counting a row you have read" — that is exactly the split
        that put 33 in the header and 37 in the filters of the same screen, and made a glance
        decrement the total (issue 493). A row you have read but not answered is still your work.

        🔴 `POST /api/inbox/dismiss-all` used :meth:`pending`, and the UI marks a row SEEN the
        moment you open it — so merely LOOKING at an item permanently removed it from the reach of
        the only bulk control, and a queue you had browsed could not be cleared except one row at a
        time. Measured on an instance with 32 open proposal rows (#409).
        """
        return [i for i in list(self.items.values()) if i.status in OPEN_STATUSES]

    def _expired_ids(self, retention_days: int) -> list[str]:
        """IDs of items older than *retention_days* — the list behind both the count and the
        delete, so the read-only magnitude the remediation engine measures and the
        mutation it drives share one definition. Snapshots ``items`` first: the count runs on
        the engine's worker thread while the loop may ingest a new item."""
        cutoff = time.time() - (retention_days * 86400)
        return [item_id for item_id, item in list(self.items.items()) if item.created_at < cutoff]

    def count_expired(self, retention_days: int = 90) -> int:
        """How many items a retention cleanup would delete right now — read-only."""
        return len(self._expired_ids(retention_days))

    def cleanup_by_retention(self, retention_days: int = 90) -> int:
        """Delete items older than *retention_days*, regardless of status.

        The single inbox retention mechanism (source-agnostic — items from the
        native push sink, poll providers, and digests age out uniformly). Driven
        by the remediation engine's ``inbox.maintenance`` job when auto-cleanup is
        enabled; the InboxService no longer runs its own maintenance loop.
        """
        expired = self._expired_ids(retention_days)
        if expired:
            self.remove(expired)
            logger.info("Inbox auto-cleanup: deleted %d expired items", len(expired))
        return len(expired)

    def remove(self, item_ids: Iterable[str], *, state: Any = None) -> list[InboxItem]:
        """Delete the rows *item_ids* name, and the files they came with, in one save. An id no
        longer here is skipped. An open row the waiting list lists rings it as it goes (*state*,
        the dashboard to ring, or None where there is none). Returns the rows deleted."""
        from personalclaw import attachments

        removed: list[InboxItem] = []
        for item_id in item_ids:
            gone = self.items.pop(item_id, None)
            if gone is not None:
                removed.append(gone)
                if gone.attachments:
                    attachments.forget(item_id)
        if removed:
            self.save()
            _ring_waiting(state, [g for g in removed if g.status in OPEN_STATUSES])
        return removed


# ── Alerts ──


def evaluate_alert(item: InboxItem, user_name: str = "") -> str:
    """Why *item* deserves an immediate notification, or "" if it doesn't.

    Now reads the ``inbox/alert`` notification RULE's conditions rather than the retired
    ``alert_keywords``/``alert_on_name_mention`` inbox fields. The matching
    semantics are unchanged — `Conditions.matches` was lifted from this function's own
    body — so a user whose keywords were backfilled sees identical behavior; what changed
    is that the same conditions are now expressible for every notification kind, not just
    inbox messages.

    The ``settings`` parameter is gone rather than kept and ignored: a caller still passing
    a dict of retired fields would silently get no alerts, which is exactly the failure a
    clean break is supposed to make impossible.
    """
    text = item.message or ""
    if not text.strip():
        return ""
    try:
        from personalclaw import notification_rules

        rule = notification_rules.resolve_rule("inbox", "alert")
    except Exception:  # a policy read must never break ingestion
        logger.debug("alert rule resolution failed", exc_info=True)
        return ""
    return rule.conditions.matches(text, user_name)


def _mask_proposal_copies(refs: object) -> None:
    """Mask, in place, a row's copies of a proposal's words: its card's lines and its accept's
    sentence, and a fixed (non-editable) proposal's title and preview."""
    if not isinstance(refs, dict):
        return
    from personalclaw.security import redact_values_for_display

    card = refs.get("card")
    if isinstance(card, dict):
        refs["card"] = redact_values_for_display(card)
    payload = refs.get("proposal")
    if isinstance(payload, dict) and not payload.get("editable"):
        for key in ("title", "preview"):
            if isinstance(payload.get(key), str):
                payload[key] = redact_for_display(payload[key])


def redact_item(item: dict) -> dict:
    """Redact LLM-generated fields, and stamp the feedback-producer meta, on one item dict.

    **Lives here, below the HTTP surface, because it is not an HTTP concern.** It moved down from
    `dashboard/handlers_inbox` when the `inbox-op` provider needed it: an auto-executed archive
    has to push the mutated row over the websocket, and every OTHER writer of that same event
    redacts first, so the provider importing the handler module would have been a core→HTTP edge
    (caught by `structural-import-direction`) *and* the alternative — a second redaction path —
    would have been the duplicate that eventually diverges. `handlers_inbox._redact_item` is
    now an alias for this function, so there is exactly one implementation.
    """
    # `redact_for_display`, the mask a saved or sent draft is restored from
    # (`handlers_inbox.api_inbox_update`, `api_inbox_send`): the draft editor is seeded from here.
    for key in ("message", "draft", "text", "context_summary"):
        if item.get(key):
            item[key] = redact_for_display(item[key])
    for ctx in item.get("thread_context", []):
        if ctx.get("text"):
            ctx["text"] = redact_for_display(ctx["text"])
    # An attachment's name is the sender's text, masked as the message is; where it is kept on
    # disk is the server's own, and no reader needs it.
    item["attachments"] = [
        {
            **{k: v for k, v in record.items() if k != "file"},
            "name": redact_for_display(str(record.get("name") or "")),
            "kept": bool(record.get("file")),
        }
        for record in item.get("attachments") or []
        if isinstance(record, dict)
    ]
    # A proposal's card (`learning.cards`, `skills.proposals.card_of`) and a fixed proposal's own
    # words are copies of what a producer wrote: masked on every read, as the row's message is. An
    # editable proposal's words stay as its editor is seeded, and its save puts each mask back.
    _mask_proposal_copies(item.get("refs"))
    # A pending approval's row, the note an unanswered one leaves and an agent's question name where
    # they are answered (`approval_place.place_refs`); one written before they did is read the same
    # way here, so no surface reads its session key's shape.
    refs = item.get("refs")
    if isinstance(refs, dict) and any(refs.get(k) for k in ("approval", "auto_denied", "question")):
        if "place_work" not in refs:
            from personalclaw.approval_place import place_refs

            refs.update(place_refs(str(refs.get("session") or "")))
    # Feedback producer meta (additive): each machine judgment on the item names the artifact
    # that produced it, so the thumbs attribute a verdict without a second lookup, and a field
    # nobody's prompt wrote gets no thumbs at all.
    try:
        producers = judgment_producers(item)
        if producers:
            item["feedback_producers"] = producers
    except Exception:  # noqa: BLE001 — meta must never break the inbox payload
        logger.debug("feedback producer meta failed", exc_info=True)
    return item


#: The feedback target kind each machine judgment on a row is rated as → that judgment's key in
#: :func:`judgment_producers`.
FEEDBACK_TARGETS: dict[str, str] = {
    "inbox_classification": "classification",
    "inbox_draft": "draft",
    "inbox_digest": "digest",
}


def judgment_producers(row: dict) -> dict[str, dict]:
    """What produced each machine judgment on a stored *row*: ``{judgment: {"producer_kind",
    "producer_id"}}``, naming only a judgment a prompt really made.

    The verdict is the sorter's while ``classified_by`` names its prompt, and nobody's once she
    set one herself (``confidence`` ``user``). The draft is the drafting prompt's while
    ``drafted_by`` names it. A digest is its prompt's by construction: only
    ``InboxService.generate_digest`` makes one. Every judgment used to be credited to the prompt
    bound for it whether or not it ran, so a verdict she gave against a row's stamped default
    trained the sorting prompt on a label it never produced.

    The thumbs read this (:func:`redact_item`), and so does ``POST /api/feedback``, which records
    the producer named here or refuses: one answer, so the two cannot disagree.
    """
    producers: dict[str, dict] = {}
    sorted_by = str(row.get("classified_by") or "")
    if sorted_by and row.get("classification") and row.get("confidence") != Confidence.USER.value:
        producers["classification"] = {"producer_kind": "prompt", "producer_id": sorted_by}
    drafted_by = str(row.get("drafted_by") or "")
    if drafted_by and row.get("draft"):
        producers["draft"] = {"producer_kind": "prompt", "producer_id": drafted_by}
    if row.get("source") == "digest":
        from personalclaw.providers.prompt_use_cases import active_prompt_ref

        producers["digest"] = {
            "producer_kind": "prompt",
            "producer_id": active_prompt_ref("inbox_digest"),
        }
    return producers


def live_store(state: Any) -> "InboxStore | None":
    """The RUNNING inbox service's store, or None when no service is up.

    **Every writer must go through this.** The service holds its items in MEMORY and never
    re-reads the file, so a writer that constructs its own `InboxStore()` writes a row the API
    cannot see (`_get_inbox` serves the service's instance) and that the service's next save
    silently overwrites. Found twice while wiring workflow gates: once raising a row that never
    appeared, once resolving a row that stayed open after its gate was answered.

    Type-checked, not duck-typed: a test's `MagicMock()` state answers every getattr, so an
    attribute check alone would route real writes into a mock and the row would vanish. An
    isinstance is the only thing that distinguishes a live store from an obliging fake.
    """
    svc = getattr(state, "_inbox_svc", None)
    live = getattr(svc, "inbox", None) if svc is not None else None
    return live if isinstance(live, InboxStore) else None


def live_state(state: Any) -> "InboxState | None":
    """The RUNNING inbox service's `InboxState`, or None when no service is up.

    :func:`live_store`'s sibling, for the two sets that live beside the items rather than on
    them — ``dismissed`` and ``muted_threads``. Same hazard and the same reason: the service
    holds them in memory and its next ``save()`` writes its own copy, so a writer that
    constructed its own ``InboxState()`` would add a mute the API cannot see and that the
    service then erases. Type-checked for the same reason too — a ``MagicMock()`` state answers
    every getattr, so an attribute check alone would route real writes into a fake.
    """
    svc = getattr(state, "_inbox_svc", None)
    live = getattr(svc, "state", None) if svc is not None else None
    return live if isinstance(live, InboxState) else None


def emit_attention_item(
    state: Any,
    *,
    source: str,
    kind: str,
    title: str,
    body: str = "",
    refs: dict | None = None,
    item_kind: str = "",
    store: "InboxStore | None" = None,
    dedup_key: str = "",
    raised_by_app: str = "",
    notify: bool = True,
) -> str:
    """Raise a standing attention item AND deliver one notification for it.

    **The only correct way to raise a durable agent request.** A caller that did
    ``store.add(...)`` and ``state.notify(...)`` separately would drift the two apart — the
    common failure being two notifications for one event, or an inbox row with no delivery
    at all. Routing both through here means the notification is a *view* of the item.

    ``source``/``kind`` are the registered notification pair (delivery policy);
    ``item_kind`` is the inbox row's own type and defaults to ``kind`` since for the
    attention kinds they coincide (``needs_input`` is both).

    ``dedup_key`` makes re-emission idempotent: a loop that re-checks every 30s must not
    stack a hundred identical rows. When supplied, an existing PENDING/SEEN item with the
    same key from the same ``source`` is returned untouched and **no second notification
    fires** — the user was already told. A key is its raiser's own: one another source filed,
    an app's key it chose among them, never swallows this one (:func:`_find_open_by_dedup`).

    ``raised_by_app`` names the app the item is raised for (its proposal), which the
    notification carries so that app may read it back (``DashboardState.notification_reaches``).
    Only the door an app raises an item through passes it.

    ``notify=False`` raises the row with no notification at all, for a row the owner reads where
    the thing it is about is (an automation held until she picks its duty gate): it is still
    written and still reaches every open surface, and no bell, push or channel hears of it.

    Returns the inbox item id ("" only if the store could not be reached, which is logged;
    a failure to persist must not also lose the notification, so delivery still happens).
    """
    resolved_kind = item_kind or kind
    # Handed to `notify` only for an app's item. `state` is any object with a `notify` (the
    # channel conformance kit's `CapturingState` is one), and only DashboardState's takes it.
    raiser: dict[str, str] = {"raised_by_app": raised_by_app} if raised_by_app else {}
    target = store or live_store(state)
    if target is None:
        target = InboxStore()
        try:
            target.load()
        except Exception:  # pragma: no cover - load() already swallows OSError
            logger.warning("attention item: inbox load failed", exc_info=True)

    if dedup_key:
        existing = _find_open_by_dedup(target, dedup_key, source)
        if existing is not None:
            logger.debug("attention item deduped on %r → %s", dedup_key, existing.id)
            return existing.id

    now = time.time()
    item = InboxItem(
        id=make_item_id(resolved_kind, now=now),
        channel=source,
        channel_name=source,
        thread_ts=None,
        # Title FIRST, then the body. `body or title` dropped the title whenever a body
        # existed — so a workflow gate's row read "Waiting for your approval." and lost the
        # actual question ("Ship the release to production?"), which is the one thing a user
        # needs to decide from the list. Joined rather than either/or: the body is detail
        # ABOUT the title, not a replacement for it.
        message="\n\n".join(p for p in (title, body) if p),
        sender_id=source,
        sender_name=source,
        created_at=now,
        source=source,
        # Non-channel kinds have nowhere to send a reply; the UI keys its send affordance
        # off this, so leaving it True would render a Send button that cannot work. Nor a
        # triage verdict: only a message is sorted, so this row carries none.
        can_reply=False,
        item_kind=resolved_kind,
        refs=dict(refs or {}),
    )
    if dedup_key:
        item.refs["dedup_key"] = dedup_key

    # The row's one notification, named once: fired below, or held back for the second opinion.
    # Masked the way the row itself reads (`redact_item`): the notification shows the same text,
    # in the bell, on the lock screen and on a channel.
    note = {
        "kind": notification_kinds.kind_for_legacy_pair(source, kind),
        "title": redact_for_display(title or ""),
        "body": redact_for_display(body or ""),
        "item_kind": resolved_kind,
        **raiser,
    }
    # The second-opinion gate. Runs ONLY for a verifiable kind whose rule opted into
    # verify — every other emit is byte-for-byte unchanged and makes NO model call. The row is
    # published now, marked `checking`, and its notification waits in `verify_withheld` for the
    # verdict, which a worker fetches (`notification_verify.verify_in_background`) and
    # :func:`apply_verdict` lands. Nothing waits on the model: not this caller, not the loop it
    # runs on. A DECISION (an approval, a gate, a trust prompt, a paused room) never reaches it:
    # a decision kind is never verifiable (`notification_kinds.register` refuses the pair), so
    # its row is open and its notification fires the moment it is raised.
    checking = notify and _verification_opted_in(source, kind)
    if checking:
        item.refs["verify"] = VERIFY_CHECKING
        item.refs["verify_withheld"] = note

    item_id = ""
    try:
        target.add(item)
        target.flush()
        item_id = item.id
    except Exception:
        logger.warning("attention item: inbox write failed", exc_info=True)

    # The new row reaches every open surface as it lands. The Inbox page, Home and Mission
    # Control read the Inbox on its frames rather than polling it, and a row raised here (a
    # gate waiting, an approval asked, a proposal made) sent none, so they missed it.
    if state is not None and item_id:
        _announce(state, "inbox_new_item", item)
    if item_id:
        _ring_waiting(state, [item])

    if checking:
        from personalclaw.notification_verify import verify_in_background

        verify_in_background(
            title, body, lambda verdict: apply_verdict(state, target, item, verdict)
        )
    elif state is not None and notify:
        _notify_view(state, item, item_id, note)
    return item_id


#: ``refs["verify"]`` while the second opinion is out: the row is listed, its notification held.
VERIFY_CHECKING = "checking"
#: ``refs["verify"]`` on a row taken back out of Filtered, by Restore or by the restart sweep.
VERIFY_RESTORED = "restored"
#: The refs this module writes on a row, as opposed to the ones its emitter passed.
_OWN_REFS = frozenset({"dedup_key", "verify", "verify_withheld"})


def _token_ref(key: str) -> bool:
    """Whether the ref *key* holds a token that answers its row (a gate's or a park's resume
    token): the row's to keep, never a notification's."""
    return key == "token" or key.endswith("_token")


def _note_refs(refs: dict[str, Any]) -> dict[str, Any]:
    """The refs of a row its notification carries: its ids and plain values, so the bell and an
    app's notification read can name and open what the row is about.

    Never the row's structured copies (a gate's card, a proposal's payload) nor a token that
    answers it. The notification log, the digest queue and ``GET /api/notifications`` hold what a
    note carries, and an app reads the notes about a conversation it started there, while the row
    itself stays in your Inbox."""
    out: dict[str, Any] = {}
    for key, value in refs.items():
        if key in _OWN_REFS or _token_ref(str(key)):
            continue
        if isinstance(value, (dict, list, tuple, set)):
            continue
        out[key] = value
    return out


def _notify_view(state: Any, item: "InboxItem", inbox_item: str, note: dict) -> None:
    """Fire *item*'s one notification, *note* (``kind``, ``title``, ``body``, ``item_kind`` and
    an app's ``raised_by_app``: the shape verification holds it back in). ``inbox_item`` is ""
    when the row could not be written, and delivery still happens."""
    raiser = str(note.get("raised_by_app") or "")
    try:
        state.notify(
            str(note.get("kind") or ""),
            str(note.get("title") or ""),
            str(note.get("body") or ""),
            meta={
                "inbox_item": inbox_item,
                "item_kind": note.get("item_kind") or item.item_kind,
                # WHO the notification is for: the item's OWN owner, read back off
                # the row `InboxStore.add` stamped. The notification is a *view* of the item
                # (see `emit_attention_item`), so it is addressed to whoever the item is —
                # anything else would make the view disagree with the thing it views. This is
                # the whole production path: the shared inbox renders a teammate's item,
                # and before this the toast for it landed on the local owner's screen because
                # `notify` had no way to be told.
                #
                # Read from `item`, not `_local_username()`: on a locally-created item the two
                # are equal and the note is addressed here as it always was, while a shared
                # source's item carries the teammate it actually belongs to.
                notification_addressing.ADDRESSEE_KEY: item.owner_username,
                **_note_refs(item.refs),
            },
            **({"raised_by_app": raiser} if raiser else {}),
        )
    except Exception:
        logger.warning("attention item: notify failed", exc_info=True)


def _holder_of(
    state: Any, store: "InboxStore", item: "InboxItem"
) -> "tuple[InboxStore, InboxItem]":
    """The store holding *item* now, and its row there: the live one first, since an Inbox
    restart swaps the service's store; the one it was written to next; else the unsaved row."""
    live = live_store(state) if state is not None else None
    for candidate in (live, store):
        if candidate is not None and item.id in candidate.items:
            return candidate, candidate.items[item.id]
    return store, item


def apply_verdict(state: Any, store: "InboxStore", item: "InboxItem", verdict: str) -> None:
    """Land a second opinion on a row :func:`emit_attention_item` already published.

    The row was listed when it was raised and its one notification held in
    ``refs["verify_withheld"]``. A REFUTED claim files a row nobody has touched (still PENDING)
    under Filtered, and its notification stays withheld for Restore: what the check always did,
    only later. A row the user already opened or answered while the model thought stays where
    they put it: the verdict is written on it and moves nothing, and it is notified only if it
    is still open and the claim was not refuted. A row whose check is already settled is left
    alone, so a late or repeated verdict cannot fire a second notification.
    """
    from personalclaw.notification_verify import REFUTED

    target, row = _holder_of(state, store, item)
    if row.refs.get("verify") != VERIFY_CHECKING:
        return
    row.refs["verify"] = verdict
    if verdict == REFUTED and row.status == ItemStatus.PENDING.value:
        set_item_status(state, target, [row], ItemStatus.FILTERED)
        return
    note = row.refs.pop("verify_withheld", None)
    target.save()
    if state is None:
        return
    _announce(state, "inbox_item_updated", row)
    if verdict != REFUTED and row.status in OPEN_STATUSES and isinstance(note, dict):
        _notify_view(state, row, row.id if row.id in target.items else "", note)


def restore_filtered(
    state: Any, store: "InboxStore", rows: "Iterable[InboxItem]"
) -> "list[InboxItem]":
    """Take *rows* out of Filtered: open again, and the notification verification withheld from
    each fired once. Returns the rows it restored. A row not ``filtered`` is skipped, which is
    what keeps a repeat from notifying twice."""
    restored = [row for row in rows if row.status == ItemStatus.FILTERED.value]
    notes = []
    for row in restored:
        row.refs["verify"] = VERIFY_RESTORED
        # Dropped the moment it is consumed: leaving it would invite a second replay.
        notes.append(row.refs.pop("verify_withheld", None))
    set_item_status(state, store, restored, ItemStatus.PENDING)
    if state is not None:
        for row, note in zip(restored, notes):
            if isinstance(note, dict):
                _notify_view(state, row, row.id, note)
    return restored


def _is_decision(row: "InboxItem") -> bool:
    """Whether *row* rides a decision kind, which no verdict may keep filtered. Matched on the
    wire kind its held notification names, since that is the pair it was raised as."""
    note = row.refs.get("verify_withheld")
    wire = str(note.get("kind") or "") if isinstance(note, dict) else ""
    return any(
        k.decision
        and k.source == row.source
        and wire == notification_kinds.kind_for_legacy_pair(k.source, k.kind)
        for k in notification_kinds.all_kinds()
    )


def settle_verification_rows(
    state: Any,
    store: "InboxStore",
    *,
    decision_pending: "Callable[[InboxItem], bool]",
    expired_text: "Callable[[str], str] | None" = None,
) -> "list[InboxItem]":
    """Settle what verification left on a previous run's rows. Returns the rows it changed.

    For when the gateway attaches its Inbox, when no check can be running:

    1. A row still ``checking`` lost its check to the restart. A claim nobody could check is
       delivered, as after every other check that fails: it reads ``skipped`` and, if it is
       still open, its notification fires.
    2. A decision row a verify filed as ``filtered`` before decisions stopped being verifiable
       (#3633) is off the Open list and every count, and resolving never reaches it because it
       is not open. It is restored, its withheld notification fired once, when
       *decision_pending* says the decision still stands, and handled otherwise. An approval's
       row that no longer stands expired with the restart, and *expired_text* words it so.

    Idempotent: a second pass finds nothing to do.
    """
    from personalclaw.notification_verify import SKIPPED

    interrupted: list[tuple[InboxItem, Any]] = []
    stands: list[InboxItem] = []
    over: list[InboxItem] = []
    for row in list(store.items.values()):
        if row.refs.get("verify") == VERIFY_CHECKING:
            row.refs["verify"] = SKIPPED
            interrupted.append((row, row.refs.pop("verify_withheld", None)))
        elif row.status == ItemStatus.FILTERED.value and _is_decision(row):
            (stands if decision_pending(row) else over).append(row)
    for row in over:
        row.refs.pop("verify_withheld", None)
    # An approval no restart survives ended with nobody answering it: expired, not handled.
    unanswered = [row for row in over if row.refs.get("approval")]
    for row in unanswered:
        row.refs["ended"] = GATEWAY_RESTARTED
        if expired_text is not None:
            row.message = expired_text(row.message)
    if interrupted:
        store.save()
    restored = restore_filtered(state, store, stands)
    set_item_status(state, store, unanswered, ItemStatus.EXPIRED)
    set_item_status(
        state, store, [row for row in over if row not in unanswered], ItemStatus.HANDLED
    )
    if state is not None:
        for row, note in interrupted:
            _announce(state, "inbox_item_updated", row)
            if row.status in OPEN_STATUSES and isinstance(note, dict):
                _notify_view(state, row, row.id, note)
    return [row for row, _ in interrupted] + restored + over


def _verification_opted_in(source: str, kind: str) -> bool:
    """True only when *kind* is a verifiable registration AND its rule set ``verify:true``.

    This is where a decision is kept out of the model's reach: a decision kind is never
    verifiable, so a ``verify:true`` stored against one (a rule written while
    ``system/agent_request`` still accepted it, or a hand edit) cannot reach the verdict.

    Fail-CLOSED to False (deliver without verifying) on any error: a broken policy read must
    never *start* filtering notifications that would otherwise be delivered. The registry
    check runs first so the common non-verifiable path never touches the rules store.
    """
    try:
        registered = notification_kinds.resolve_kind(source, kind)
        if not registered.verifiable:
            return False
        from personalclaw import notification_rules

        rule = notification_rules.resolve_rule(source, kind)
        return bool(getattr(rule, "verify", False))
    except Exception:
        logger.debug("verify opt-in check failed — not verifying", exc_info=True)
        return False


def resolve_attention_items(
    state: Any,
    refs: dict[str, str],
    *,
    store: "InboxStore | None" = None,
    retext: "Callable[[str], str] | None" = None,
) -> int:
    """Close every open attention row whose ``refs`` match ALL the given pairs. Returns the count.

    The counterpart to :func:`emit_attention_item`, and deliberately its neighbour: a durable
    row raised for a standing request has to be closed when the request stops standing, and a
    surface that emits without resolving teaches the user to distrust the inbox — they open the
    row, find nothing to do, and stop looking. Both halves belong to whoever owns the seam, so
    both live here rather than the resolve half being re-implemented per caller.

    Matching on a REF SUBSET is what lets one implementation serve every emitter's own ref
    vocabulary: a workflow gate resolves on ``{"workflow": run, "workflow_node": node}``, a loop
    on ``{"loop": loop_id}``, and a future surface on whatever it stamped. Every pair must match,
    so a scoped resolve cannot close a sibling row (a run with two concurrent gates has two rows,
    and answering one must not answer the other).

    ``HANDLED``, not ``DISMISSED``: the request was actually answered — by the user, or by the
    engine on their behalf when the cause went away. "Dismissed" reads as *ignored*, which is a
    different fact and feeds the engagement signals differently.

    An EMPTY ``refs`` closes nothing and says so. It would otherwise match every row and empty
    the user's inbox, and the one thing a caller can easily get wrong here is passing a dict
    whose values were all falsy.

    Best-effort like every other attention write: whatever the caller was doing (resuming a
    loop, ending a run) matters more than the bookkeeping, and must not fail because of it.

    *retext* rewords a closed row's text, for a row whose text asked for what is now settled (an
    approval's "is waiting for your decision").
    """
    return _close_attention_items(state, refs, ItemStatus.HANDLED, store=store, retext=retext)


def expire_attention_items(
    state: Any,
    refs: dict[str, str],
    *,
    ended: str,
    store: "InboxStore | None" = None,
    retext: "Callable[[str], str] | None" = None,
) -> int:
    """Close every open row whose ``refs`` match ALL the given pairs as EXPIRED, saying why
    (``refs.ended``). Returns the count.

    :func:`resolve_attention_items`'s counterpart for a request that ended with NO answer: an
    approval that ran out of time, or whose work stopped first. Closing one as HANDLED put a
    "Handled" mark on a decision nobody made — measured on approvals a gateway's shutdown ended
    — so the row says it expired, and why, instead. Scoped, best-effort and reworded
    (*retext*) the same way.
    """
    return _close_attention_items(
        state, refs, ItemStatus.EXPIRED, store=store, ended=ended, retext=retext
    )


def _close_attention_items(
    state: Any,
    refs: dict[str, str],
    status: ItemStatus,
    *,
    store: "InboxStore | None" = None,
    ended: str = "",
    retext: "Callable[[str], str] | None" = None,
) -> int:
    if not refs or not all(refs.values()):
        logger.debug("refusing an unscoped close of attention rows (%r)", refs)
        return 0
    try:
        target = store or live_store(state)
        if target is None:
            target = InboxStore()
            target.load()
        matching = [
            item
            for item in list(target.items.values())
            if item.status in OPEN_STATUSES
            and all(item.refs.get(key) == value for key, value in refs.items())
        ]
        reworded: dict[str, tuple[str, str]] = {}
        for item in matching:
            if ended:
                item.refs["ended"] = ended
            if retext is not None and (words := retext(item.message)) != item.message:
                item.message = words
                title, _, body = words.partition("\n\n")
                reworded[item.id] = (redact_for_display(title), redact_for_display(body))
        moved = set_item_status(state, target, matching, status)
        _retext_views(state, {item.id: reworded[item.id] for item in moved if item.id in reworded})
        return len(moved)
    except Exception:
        logger.debug("could not close the attention rows for %r", refs, exc_info=True)
        return 0


def _retext_views(state: Any, texts: dict[str, tuple[str, str]]) -> None:
    """Give the notifications that are views of the rows in *texts* their rows' new words, the way
    :func:`set_item_status` marks them read: best-effort, since the rows have already moved."""
    retext = getattr(state, "retext_item_notifications", None)
    if not texts or not callable(retext):
        return
    try:
        retext(texts)
    except Exception:
        logger.warning("could not reword the notifications of reworded rows", exc_info=True)


def set_item_status(
    state: Any,
    store: "InboxStore",
    items: "Iterable[InboxItem | None]",
    status: str,
) -> "list[InboxItem]":
    """Move *items* to *status*: THE status transition. Returns the rows it actually moved.

    Every writer that moves a row comes through here (:meth:`InboxStore.update` refuses a
    ``status``), because a move is four writes, not one:

    1. **the row**, persisted once for the whole batch;
    2. **every open surface**: one ``inbox_item_updated`` frame per moved row. The Inbox page,
       Home and Mission Control read the Inbox on its frames, and most movers sent none, so a
       gate passed, a loop resumed or a proposal answered left its row showing;
    3. **the waiting list**: a row it lists (``waiting.inbox_kind``) rings it
       (:func:`_ring_waiting`);
    4. **the bell**: a row that CLOSES (leaves :data:`OPEN_STATUSES`) marks read every
       notification that is a view of it (``meta.inbox_item``, which :func:`emit_attention_item`
       stamps). That link ran one way, so every row closed anywhere (a note handled in the
       Inbox, "Dismiss all", an approval answered in its chat) left its notification unread in
       the bell, counting work that was done.

    A row already at *status* is neither moved nor announced. Reading a row (PENDING → SEEN)
    is announced and leaves the bell alone: the row keeps its own unread dot for that.

    ``state`` is the dashboard to tell, or None where there is none (a CLI, a headless pass):
    the row still moves and the file is the truth. Telling it is best-effort, because the row
    has already moved and a failed frame must not undo or fail that.
    """
    target = status.value if isinstance(status, ItemStatus) else str(status)
    moved: list[InboxItem] = []
    closed: list[str] = []
    for item in items:
        if item is None or item.status == target:
            continue
        if item.status in OPEN_STATUSES and target not in OPEN_STATUSES:
            closed.append(item.id)
        item.status = target
        moved.append(item)
    if not moved:
        return moved
    store.save()
    _ring_waiting(state, moved)
    if state is not None:
        for item in moved:
            _announce(state, "inbox_item_updated", item)
        ack = getattr(state, "ack_item_notifications", None)
        if closed and callable(ack):
            try:
                ack(closed)
            except Exception:
                logger.warning("could not read the notifications of closed rows", exc_info=True)
    return moved


def _ring_waiting(state: Any, items: "Iterable[InboxItem]") -> None:
    """Ring the waiting list's bell when any of *items* is a row it lists (``waiting.inbox_kind``):
    the tray and the buddy read the list again only when it rings, so a folder's trust request,
    a held action or a run's wait raised or closed here would otherwise come and go unseen there.
    Best-effort: the row has already moved."""
    try:
        from personalclaw import waiting

        if any(waiting.inbox_kind(item.refs, item.item_kind, item.source) for item in items):
            if state is not None:
                waiting.changed(state)
            else:
                waiting.changed_elsewhere()
    except Exception:  # noqa: BLE001 — a ring is never a failure of the row it rings for
        logger.debug("could not ring the waiting list for an Inbox row", exc_info=True)


def _announce(state: Any, frame: str, item: "InboxItem") -> None:
    """Send one row to every open surface, redacted like every other writer of it."""
    try:
        state.broadcast_ws(frame, redact_item(item.to_dict()))
    except Exception:
        logger.debug("inbox: could not announce %s for %s", frame, item.id, exc_info=True)


def _find_open_by_dedup(store: "InboxStore", dedup_key: str, source: str) -> "InboxItem | None":
    """An unresolved item *source* raised carrying ``dedup_key``, newest first.

    Only :data:`OPEN_STATUSES` count as open: once the user has HANDLED or DISMISSED a request, a
    later re-emission is genuinely new and should surface again rather than be swallowed.

    Matched within *source* only, the raiser's own (an app's is ``app:<name>``, which its door
    sets): a key is the raiser's choice, an app's included, so a key one source filed never
    dedupes another's row, a row filed before this rule among them.
    """
    matches = [
        i
        for i in list(store.items.values())
        if i.refs.get("dedup_key") == dedup_key and i.source == source and i.status in OPEN_STATUSES
    ]
    if not matches:
        return None
    return max(matches, key=lambda i: i.created_at)


def notify_inbox_alert(state: Any, item: InboxItem, reason: str) -> None:
    """Fire a dashboard notification for an alert-worthy inbox item.

    Message text is external/untrusted — redacted before it enters the
    notification feed (same treatment as the inbox item handlers)."""
    if state is None:
        return
    from personalclaw.security import redact_credentials, redact_exfiltration_urls

    msg, _ = redact_exfiltration_urls(item.message)
    msg, _ = redact_credentials(msg)
    state.notify(
        notification_kinds.INBOX_ALERT,
        f"{item.sender_name} in {item.channel_name}",
        f"Alert ({reason}): {msg[:200]}",
        # `inbox_item` is the link every notification about a row carries: it is how the
        # row's closing reads this alert in the bell (`set_item_status`).
        meta={"session": f"inbox:{item.id}", "inbox_item": item.id},
    )
