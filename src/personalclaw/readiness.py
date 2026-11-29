"""One answer to "can this be used now, and if not, what does the owner do, and where?"

Every connection, whether an MCP server or one of its tools, an app or one of its capabilities, a
channel, a provider or a model, answers in one closed vocabulary (shared contracts §7): fifteen
states (:data:`STATES`), each with its words and tone (:data:`STATE_WORDS`) and its default next
action, one of twelve kinds (:data:`ACTION_KINDS`) with its button label, its place on the dashboard
and the sentence an agent reads. Every card, the Doctor and every agent read the same answer,
:func:`capability_readiness`, and none composes a sentence of its own.

**Subjects** are ``mcp:<server>`` and ``mcp:<server>/<tool>`` (the server is its ``mcp.json`` key,
an app's being ``<app>:<server>``), ``app:<name>`` and ``app:<name>/<capability>``,
``channel:<app>``, ``provider:<name>`` and ``model:<entry>:<model>`` (:func:`parse_subject`). Each
kind has one **producer** (:func:`register_producer`), which answers ``(label, facts)`` for a name
from records that already exist, never by measuring; no fact means ready. Several facts resolve by
one fixed order (:data:`PRECEDENCE`), the first state winning with that fact's reason and action.

**Reads never probe.** :func:`capability_readiness` and :func:`readiness_of` call producers and
combine what they answer; a file a producer reads loads once per call (:func:`per_read`). This
module holds no store: only the instant each subject entered its state (``since``), in memory, so a
restart starts it again and the next read answers from the boards as before.

**The frame.** :func:`touch` recomputes a subject and sends ``readiness_changed {subject,
readiness}`` when its state, reason or action changed, at most one frame per subject per
:data:`COALESCE_SECS`, from any thread. An app's socket carries it only for a subject
:func:`app_may_read` lets that app read.

**Outside the import cycle.** The dashboard imports this module to embed readiness in its rows and
gate its frame, so this module imports nothing back into the package's biggest import cycle: only
the standard library and :mod:`personalclaw.instants`
(``tests/rails/test_readiness_imports_no_dashboard_tree.py`` holds it). What it needs from inside
is handed to it instead: the dashboard state sends the frames (:func:`send_frames_through`, at the
gateway's start), each producer registers the display mask its reasons pass
(``security.redact_for_display``), and the app's declared servers come with the question
(:func:`app_may_read`).
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import unicodedata
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, NamedTuple, TypeVar
from urllib.parse import quote

from personalclaw import instants

logger = logging.getLogger(__name__)

T = TypeVar("T")

# ── the vocabulary ──────────────────────────────────────────────────────────────────────────────

#: Every state a subject can be in (shared contracts §7.2). Closed: a producer reading outside
#: these fifteen is a bug (:class:`Fact` refuses it).
STATES: tuple[str, ...] = (
    "ready",
    "checking",
    "switched_off",
    "waiting_for_allow",
    "needs_setup",
    "needs_sign_in",
    "needs_access",
    "needs_prerequisite",
    "not_installed",
    "exhausted",
    "failed",
    "stopped",
    "unavailable",
    "withdrawn",
    "unknown",
)

#: Every next action the owner can be offered (shared contracts §7.3).
ACTION_KINDS: tuple[str, ...] = (
    "none",
    "check_again",
    "switch_on",
    "allow",
    "open_settings",
    "sign_in",
    "allow_access",
    "install",
    "wait_until",
    "retry",
    "open_details",
    "uninstall",
)

#: The tones a state's words are shown in.
TONES: tuple[str, ...] = ("ok", "neutral", "warn", "danger")


class StateWords(NamedTuple):
    """A state as the owner reads it, and the tone it is shown in."""

    words: str
    tone: str


#: Each state in words, with its tone: the one table every surface shows a state from.
STATE_WORDS: dict[str, StateWords] = {
    "ready": StateWords("Ready", "ok"),
    "checking": StateWords("Checking", "neutral"),
    "switched_off": StateWords("Switched off", "neutral"),
    "waiting_for_allow": StateWords("Waiting for your Allow", "warn"),
    "needs_setup": StateWords("Needs setup", "warn"),
    "needs_sign_in": StateWords("Needs you to sign in", "warn"),
    "needs_access": StateWords("Needs more access", "warn"),
    "needs_prerequisite": StateWords("Needs something installed", "warn"),
    "not_installed": StateWords("Not installed", "neutral"),
    "exhausted": StateWords("Limit reached", "warn"),
    "failed": StateWords("Failed", "danger"),
    "stopped": StateWords("Stopped after repeated failures", "danger"),
    "unavailable": StateWords("Can't run on this computer", "warn"),
    "withdrawn": StateWords("Withdrawn by its source", "danger"),
    "unknown": StateWords("Couldn't check", "warn"),
}

#: Each state's next action when its fact names none. ``needs_prerequisite`` offers ``install``
#: only when its producer says PersonalClaw can install the prerequisite; by default it sends the
#: owner to the details, which say how.
DEFAULT_ACTION: dict[str, str] = {
    "ready": "none",
    "checking": "none",
    "switched_off": "switch_on",
    "waiting_for_allow": "allow",
    "needs_setup": "open_settings",
    "needs_sign_in": "sign_in",
    "needs_access": "allow_access",
    "needs_prerequisite": "open_details",
    "not_installed": "install",
    "exhausted": "wait_until",
    "failed": "retry",
    "stopped": "retry",
    "unavailable": "open_details",
    "withdrawn": "uninstall",
    "unknown": "check_again",
}

#: Several facts resolve to the first of their states in this order (shared contracts §7.3): the
#: owner's own choices and absence first, since nothing else can be done until they are answered;
#: then what this computer cannot do; then what the owner sets up, in the order it is done
#: (install, set up, sign in, widen); then failures, limits and the two measurement states.
PRECEDENCE: tuple[str, ...] = (
    "withdrawn",
    "switched_off",
    "waiting_for_allow",
    "not_installed",
    "unavailable",
    "needs_prerequisite",
    "needs_setup",
    "needs_sign_in",
    "needs_access",
    "stopped",
    "failed",
    "exhausted",
    "unknown",
    "checking",
    "ready",
)
_RANK = {state: rank for rank, state in enumerate(PRECEDENCE)}

#: Each action's button label. ``none`` and ``wait_until`` have no button: checking shows progress,
#: and a limit shows when it lifts.
ACTION_LABELS: dict[str, str] = {
    "none": "",
    "check_again": "Check again",
    "switch_on": "Switch on",
    "allow": "Allow",
    "open_settings": "Open settings",
    "sign_in": "Sign in",
    "allow_access": "Allow access",
    "install": "Install",
    "wait_until": "",
    "retry": "Retry",
    "open_details": "See details",
    "uninstall": "Uninstall",
}

#: What an agent is told for each action, so it relays the owner's next step instead of retrying.
AGENT_SENTENCES: dict[str, str] = {
    "none": "{label} is still being checked; try again in a minute or go on without it.",
    "check_again": "Ask the owner to check {label} again ({place}).",
    "switch_on": "Ask the owner to switch {label} on ({place}).",
    "allow": "Ask the owner to allow {label} ({place}); it does not run until they do.",
    "open_settings": "Ask the owner to finish setting {label} up ({place}).",
    "sign_in": (
        "Ask the owner to sign in to {label} ({place}). Do not try again until they say they have."
    ),
    "allow_access": "Ask the owner to give {label} the access it needs ({place}).",
    "install": "Ask the owner to install what {label} needs ({place}).",
    "wait_until": "{label} can be used again from {until}; wait, or use another.",
    "retry": "Ask the owner to retry {label} ({place}), or go on without it.",
    "open_details": "Tell the owner {label} cannot be used now; the details are on {place}.",
    "uninstall": "{label} was withdrawn by its source; do not use it.",
}

#: Every place an action sends the owner, by its route, and its name in words. A regrouping of
#: these pages moves only this map and :func:`where_for`.
PLACES: dict[str, str] = {
    "#/tools": "the Tools page",
    "#/apps": "the app's panel in Apps",
    "#/settings/providers": "Settings → Models & Providers → Providers",
    "#/settings/models": "Settings → Models & Providers → Models",
    "#/settings/usage": "Settings → Usage",
    "#/settings/security": "Settings → Security",
}

#: The subject kinds, each answered by exactly one registered producer. ``skill`` and ``agent``
#: join in the change that registers their producers.
SUBJECT_KINDS: tuple[str, ...] = ("mcp", "app", "channel", "provider", "model")

#: The kinds :func:`where_for` builds a place for: every subject kind, and the two pages an action
#: can send the owner to whatever its subject (a spend cap's, the operator ceiling's).
PLACE_KINDS: tuple[str, ...] = (*SUBJECT_KINDS, "usage", "security")

#: The kinds whose subject may name a part after its first ``/``: a server's tool, an app's
#: capability.
_HAS_PART = frozenset({"mcp", "app"})

#: The longest name (and part) a subject may carry.
MAX_NAME = 200

#: The frame a change of readiness is sent as.
FRAME = "readiness_changed"

#: One frame per subject per this many seconds, however often it is touched.
COALESCE_SECS = 0.25

#: The reason a subject reads when its producer could not be read.
_COULD_NOT_READ = "PersonalClaw couldn't read whether it can be used."


# ── the shape ───────────────────────────────────────────────────────────────────────────────────


def place_of(where: str) -> str:
    """The route in :data:`PLACES` that *where* lies on, or ``""`` when it lies on none."""
    return next((p for p in PLACES if where == p or where.startswith((p + "/", p + "?"))), "")


@dataclass(frozen=True)
class Action:
    """The owner's next step: its kind, its button's words, where it is taken, and for
    ``wait_until`` the instant the subject can be used again."""

    kind: str
    label: str
    where: str
    until: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "label": self.label, "where": self.where, "until": self.until}


@dataclass(frozen=True)
class Readiness:
    """Whether *subject* can be used now: its *label* and one sentence saying why not (*reason*,
    ``""`` for ready), both through its producer's mask, its *state*, the owner's next step and the
    instant it entered the state."""

    subject: str
    label: str
    state: str
    reason: str
    action: Action
    since: str

    def to_dict(self) -> dict[str, Any]:
        """The shape every route and frame carries."""
        return {
            "subject": self.subject,
            "label": self.label,
            "state": self.state,
            "reason": self.reason,
            "action": self.action.to_dict(),
            "since": self.since,
        }


@dataclass(frozen=True)
class Fact:
    """One thing a producer read about a subject. ``action`` is an action kind (``""``: the state's
    default), ``label`` the action's words when not the default's, ``where`` its place when not the
    subject's own, ``until`` the instant a ``wait_until`` ends, ``measured_at`` when the producer's
    board measured it (epoch seconds), when it knows."""

    state: str
    reason: str = ""
    action: str = ""
    label: str = ""
    where: str = ""
    until: str = ""
    measured_at: float | None = None

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"{self.state!r} is not a readiness state")
        if self.action and self.action not in ACTION_KINDS:
            raise ValueError(f"{self.action!r} is not a readiness action")
        if self.where and not place_of(self.where):
            raise ValueError(f"{self.where!r} is not a place a readiness action is taken")


class SubjectUnknown(LookupError):
    """Nothing installed or configured answers to the subject, or it is not a subject at all."""

    def __init__(self, subject: object) -> None:
        super().__init__(f"nothing answers to {subject!r}")
        self.subject = subject


#: ``(name, part) -> (label, facts)``, or ``None`` when nothing answers to that name.
Producer = Callable[[str, str], tuple[str, list[Fact]] | None]


def _is_control(char: str) -> bool:
    return unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp")


def parse_subject(text: str) -> tuple[str, str, str]:
    """``(kind, name, part)`` for a subject; ``ValueError`` for anything else: another kind, an
    empty name or part, a name or part over :data:`MAX_NAME` characters, a control character, a
    model ref without its entry, or an app's server without its app or server."""
    if not isinstance(text, str) or not text:
        raise ValueError("a subject is a non-empty string")
    if any(_is_control(c) for c in text):
        raise ValueError("a subject holds no control character")
    kind, colon, rest = text.partition(":")
    if not colon or kind not in SUBJECT_KINDS:
        raise ValueError(f"{kind!r} is not a readiness subject kind")
    name, part = rest, ""
    if kind in _HAS_PART:
        name, slash, part = rest.partition("/")
        if slash and not part:
            raise ValueError("a subject's part is not empty")
    if not name:
        raise ValueError("a subject names something")
    if len(name) > MAX_NAME or len(part) > MAX_NAME:
        raise ValueError(f"a subject's name and part are at most {MAX_NAME} characters")
    if kind == "model" or (kind == "mcp" and ":" in name):
        left, _, right = name.partition(":")
        if not left or not right:
            raise ValueError(f"{text!r} names half of what it refers to")
    return kind, name, part


def where_for(kind: str, name: str, action: str) -> str:
    """The dashboard route where *action* is taken for *name* of *kind* (a :data:`PLACE_KINDS`
    member); ``""`` for ``none``, which is no step."""
    if action == "none":
        return ""
    key = quote(name, safe=":@")
    if kind == "mcp":
        card = f"#/tools/mcp/{key}"
        return {"open_settings": f"{card}/edit", "sign_in": f"{card}/sign-in"}.get(action, card)
    if kind in ("app", "channel"):
        return f"#/apps/{key}"
    if kind == "provider":
        return f"#/settings/providers/{key}"
    if kind == "model":
        return "#/settings/models"
    if kind == "usage":
        return "#/settings/usage"
    if kind == "security":
        return "#/settings/security"
    raise ValueError(f"{kind!r} has no place on the dashboard")


def action_sentence(action: Action, label: str) -> str:
    """What an agent reads for *action* on the subject named *label*: the owner's step and where it
    is taken, so the agent relays it instead of retrying."""
    place = PLACES.get(place_of(action.where), "the dashboard")
    return AGENT_SENTENCES[action.kind].format(label=label, place=place, until=action.until)


# ── producers and reads ─────────────────────────────────────────────────────────────────────────

#: Each subject kind's producer and the mask its reasons pass.
_PRODUCERS: dict[str, tuple[Producer, Callable[[str], str]]] = {}

#: Each known subject's state and the instant it entered it; a restart forgets it.
_SINCE: dict[str, tuple[str, str]] = {}
_SINCE_LOCK = threading.Lock()

#: One read's loads (:func:`per_read`); ``None`` outside a read.
_READ: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "readiness_read", default=None
)


def register_producer(kind: str, producer: Producer, *, mask: Callable[[str], str]) -> None:
    """Make *producer* the one answer for subjects of *kind*, once, at its module's import. Every
    subject label, reason and action label it writes passes *mask*: ``security.redact_for_display``,
    which this module, outside the import cycle, cannot import itself
    (``test_readiness_maps_every_producer`` holds every producer to it). A fact's place is only one
    this module builds. Registering the same producer again keeps it; another refuses."""
    if kind not in SUBJECT_KINDS:
        raise ValueError(f"{kind!r} is not a readiness subject kind")
    if not callable(producer) or not callable(mask):
        raise TypeError("a producer and its mask are callables")
    held = _PRODUCERS.get(kind)
    if held is not None and held[0] != producer:  # `!=`: a bound method is a new object per read
        raise ValueError(f"a producer for {kind!r} is already registered")
    _PRODUCERS[kind] = (producer, mask)


def per_read(key: str, load: Callable[[], T]) -> T:
    """*load*'s answer, loaded once per :func:`capability_readiness` or :func:`readiness_of` call
    however many subjects it asks, so a producer reads each file it needs (a server list,
    ``mcp.json``) once. Outside a read it loads every time."""
    memo = _READ.get()
    if memo is None:
        return load()
    if key not in memo:
        memo[key] = load()
    return memo[key]


@contextmanager
def _one_read() -> Iterator[None]:
    if _READ.get() is not None:
        yield
        return
    token = _READ.set({})
    try:
        yield
    finally:
        _READ.reset(token)


def capability_readiness(subject: str) -> Readiness:
    """Whether *subject* can be used now, from what its producer already measured.
    :class:`SubjectUnknown` when it is no subject or nothing answers to it."""
    with _one_read():
        return _read(subject)


def readiness_of(subjects: Iterable[str]) -> tuple[list[Readiness], list[str]]:
    """``(known, unknown)`` for *subjects*, each asked once, in order, in one read."""
    known: list[Readiness] = []
    unknown: list[str] = []
    seen: set[str] = set()
    with _one_read():
        for subject in subjects:
            if subject in seen:
                continue
            seen.add(subject)
            try:
                known.append(_read(subject))
            except SubjectUnknown:
                unknown.append(subject)
    return known, unknown


def _read(subject: str) -> Readiness:
    try:
        kind, name, part = parse_subject(subject)
    except ValueError:
        raise SubjectUnknown(subject) from None
    held = _PRODUCERS.get(kind)
    if held is None:
        raise SubjectUnknown(subject)
    producer, mask = held
    try:
        answer = producer(name, part)
    except Exception:  # noqa: BLE001 — the check itself failed: that is the `unknown` state
        logger.warning("readiness: the %s producer failed for %s", kind, subject, exc_info=True)
        failed = Fact(state="unknown", reason=_COULD_NOT_READ)
        return _combine(subject, kind, name, name, [failed], lambda text: text)
    if answer is None:
        _forget(subject)
        raise SubjectUnknown(subject)
    label, facts = answer
    return _combine(subject, kind, name, _masked(label, mask) or name, list(facts), mask)


def _combine(
    subject: str,
    kind: str,
    name: str,
    label: str,
    facts: list[Fact],
    mask: Callable[[str], str],
) -> Readiness:
    """The first state of *facts* in :data:`PRECEDENCE`, with its first fact's reason (and how many
    more of that state there are) and action; ready when there are none."""
    state = min((f.state for f in facts), key=_RANK.__getitem__, default="ready")
    same = [f for f in facts if f.state == state]
    first = same[0] if same else Fact(state="ready")
    reason = "" if state == "ready" else _masked(_and_more(first.reason, len(same) - 1), mask)
    kind_of_action = first.action or DEFAULT_ACTION[state]
    words = _masked(first.label, mask) if first.label else ACTION_LABELS[kind_of_action]
    where = "" if kind_of_action == "none" else _place_for(first.where, kind, name, kind_of_action)
    until = first.until if kind_of_action == "wait_until" else ""
    action = Action(kind=kind_of_action, label=words, where=where, until=until)
    since = _since(subject, state, first.measured_at)
    return Readiness(subject, label, state, reason, action, since)


#: The kinds whose place names no subject: a page an action can send the owner to from any subject.
_PAGE_KINDS = ("model", "usage", "security")


def _place_for(asked: str, kind: str, name: str, action: str) -> str:
    """Where *action* is taken for *name* of *kind*: the subject's own place for it, or the place
    its fact *asked* for when that is one readiness builds for this subject or a page that names
    none. Any other route, or text after a place, is not carried: the frame and every route show
    only places this module built."""
    own = where_for(kind, name, action)
    if not asked or asked == own:
        return own
    allowed = {where_for(kind, name, a) for a in ACTION_KINDS if a != "none"}
    allowed |= {where_for(page, "", "open_details") for page in _PAGE_KINDS}
    if asked in allowed:
        return asked
    logger.warning("readiness: a %s fact asked for a place readiness does not build", kind)
    return own


def _and_more(reason: str, more: int) -> str:
    """*reason*, saying how many more facts of its state there are."""
    if not more or not reason:
        return reason
    stop = reason.endswith(".")
    return f"{reason.rstrip('.')} and {more} more{'.' if stop else ''}"


def _masked(text: str, mask: Callable[[str], str]) -> str:
    """*text* through its producer's mask; ``""`` when the mask fails, never the unmasked text."""
    try:
        return mask(text) if text else ""
    except Exception:  # noqa: BLE001 — fail closed: a sentence the mask could not read is not shown
        logger.warning("readiness: a reason could not be masked and is not shown", exc_info=True)
        return ""


def _since(subject: str, state: str, measured_at: float | None) -> str:
    """The instant *subject* entered *state*: kept while the state holds; on entering it, when the
    producer's board measured it if it says, else now."""
    with _SINCE_LOCK:
        held = _SINCE.get(subject)
        if held is not None and held[0] == state:
            return held[1]
        stamp = instants.utc_iso(measured_at) if measured_at is not None else instants.utc_now_iso()
        _SINCE[subject] = (state, stamp)
        return stamp


def _forget(subject: str) -> None:
    with _SINCE_LOCK:
        _SINCE.pop(subject, None)


# ── what an app may read ────────────────────────────────────────────────────────────────────────


def app_may_read(app: str, subject: str, declared: Iterable[str] = ()) -> bool:
    """Whether the app *app* may read, and hear of, *subject*'s readiness: its own subjects
    (``app:<app>``, ``app:<app>/*``, ``channel:<app>``, ``mcp:<app>:*``), and the MCP servers its
    manifest declares it uses, *declared* being its ``dependencies.marketplace`` keys
    (``apps/dependency_ledger.manifest_dep_keys``: ``mcp:<id>`` for each server, with that server's
    tools). A declared key that names another app's own server reads nothing of it: that server
    is that app's alone. Anything else, and anything that is not a subject, it may not."""
    if not app:
        return False
    try:
        kind, name, _part = parse_subject(subject)
    except ValueError:
        return False
    if kind in ("app", "channel"):
        return name == app
    if kind == "mcp":
        if ":" in name:  # an app's own server, ``<app>:<server>``: that app's alone
            return name.startswith(f"{app}:")
        return f"mcp:{name}" in set(declared)
    return False


# ── the frame ───────────────────────────────────────────────────────────────────────────────────

#: What sends the frame: the gateway's dashboard state (its ``broadcast_ws``, and the loop
#: ``register_ws`` captured), handed over at start; ``None`` with no gateway (a CLI run).
_frames_to: Any = None

#: The frame due for each subject at the end of its window, on the gateway's loop.
_due: dict[str, asyncio.TimerHandle] = {}

#: Each subject's ``(state, reason, action)`` as last sent.
_last_sent: dict[str, tuple[str, str, Action]] = {}


def send_frames_through(state: Any) -> None:
    """Send ``readiness_changed`` through *state* (the gateway's dashboard state) from now on;
    ``None`` sends nothing. The gateway calls it at start (``dashboard/lifecycle_hooks``), and a
    later gateway in the same process takes over."""
    global _frames_to, _due, _last_sent
    _frames_to = state
    _due = {}
    _last_sent = {}


def stop_sending_frames(state: Any) -> None:
    """*state*'s gateway stopped: no frame is sent through it any more. A later gateway's state,
    handed over since, stays."""
    if _frames_to is state:
        send_frames_through(None)


def touch(subject: str) -> None:
    """A producer's record for *subject* may have changed: recompute it, and send its frame when
    its state, reason or action differs from the last one sent, at most once per window. Safe from
    any thread; never raises. With no gateway it reads nothing and sends nothing."""
    try:
        _touch(subject)
    except Exception:  # noqa: BLE001 — a lost frame leaves the readers' next read, never a failure
        logger.debug("readiness: could not touch %s", subject, exc_info=True)


def _touch(subject: str) -> None:
    state = _frames_to
    if state is None:
        return
    parse_subject(subject)
    home = getattr(state, "_ws_loop", None)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if home is not None and loop is not home:
        # Off the gateway's loop (a thread, or a loop of its own): the touch is handed to it.
        if not home.is_closed():
            home.call_soon_threadsafe(touch, subject)
        return
    if loop is None:
        return
    due = _due.get(subject)
    if due is not None and not due.cancelled():
        return
    _due[subject] = loop.call_later(COALESCE_SECS, _send, state, subject)


def _send(state: Any, subject: str) -> None:
    """The window closed: send *subject*'s readiness if it changed since the last frame."""
    _due.pop(subject, None)
    if state is not _frames_to:
        return
    try:
        answer = capability_readiness(subject)
    except SubjectUnknown:
        _last_sent.pop(subject, None)
        return
    except Exception:  # noqa: BLE001 — as touch(): never raised into the loop
        logger.debug("readiness: could not read %s", subject, exc_info=True)
        return
    key = (answer.state, answer.reason, answer.action)
    if _last_sent.get(subject) == key:
        return
    _last_sent[subject] = key
    try:
        state.broadcast_ws(FRAME, {"subject": subject, "readiness": answer.to_dict()})
    except Exception:  # noqa: BLE001 — as touch()
        logger.debug("readiness: could not send %s", subject, exc_info=True)
