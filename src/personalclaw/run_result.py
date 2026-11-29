"""One typed result for a headless chat turn, which every door that runs one answers with (#4010).

Shared contracts §3.9. ``personalclaw run`` prints it (``--format json``, and the last line of
``--format streaming-json``), and the chat-completions door maps it onto its answer. It is built
from the turn document (``GET /api/chat/sessions/{session}/turns/{message_id}``, #4009) by
:func:`of`: the shown reply's text, how the turn ended as one closed word (:data:`ENDINGS`), the
calls a gate refused with the gate's word and rule, the errors with their codes, the usage, and the
helpers the turn started.

``ending`` is closed. A turn that ended in the gateway ends by its outcome (:data:`BY_OUTCOME`);
a door that stopped waiting for it first says why (:data:`BY_RUN_STOP`), or that it never started
(:data:`REFUSED_TO_START`), or that it waits on an approval (:data:`NEEDS_APPROVAL`). A change that
produces another ending adds it here with its producer: ``tests/test_every_ending_has_its_name.py``
holds the list both ways. :func:`exit_status` is the status a command exits with for each.

A refused call is read from its part's state and the gate it names (``turns.ToolPart.refused_by``),
never from words in its output: a call whose output says "denied" ran.
"""

from __future__ import annotations

import dataclasses
import typing
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from personalclaw import turns

#: The version of the result's shape; a field removed or renamed bumps it.
FORMAT_VERSION = 1

Ending = Literal[
    "answered",
    "stopped",
    "needs_approval",
    "connection_lost",
    "refused_to_start",
    "gateway_interrupted",
    "time_limit",
    "error",
]
#: Every ending, in the order of :data:`Ending`.
ENDINGS: tuple[str, ...] = typing.get_args(Ending)

#: The turn finished its answer.
ANSWERED: Ending = "answered"
#: A Stop, or a stop signal to the command that ran it, ended it.
STOPPED: Ending = "stopped"
#: The door answered while the turn waits on an approval.
NEEDS_APPROVAL: Ending = "needs_approval"
#: The caller lost its connection to the gateway, and stopped the turn when the gateway could be
#: told.
CONNECTION_LOST: Ending = "connection_lost"
#: The session, its task mode or its grant was refused before the turn, or no gateway could be
#: reached.
REFUSED_TO_START: Ending = "refused_to_start"
#: The gateway restarted or shut down before the turn finished.
GATEWAY_INTERRUPTED: Ending = "gateway_interrupted"
#: The run's own time limit passed (``--timeout``), and its stop ended the turn.
TIME_LIMIT: Ending = "time_limit"
#: Any other failure; ``errors`` says which.
ERROR: Ending = "error"

#: A turn that ended in the gateway, by its outcome (``turns.Outcome``).
BY_OUTCOME: dict[str, Ending] = {
    "complete": ANSWERED,
    "stopped": STOPPED,
    "interrupted": GATEWAY_INTERRUPTED,
    "error": ERROR,
}
#: A turn its door stopped waiting for, by why it stopped (``cli_run``'s run stop: its timeout,
#: a stop signal, its connection closing).
BY_RUN_STOP: dict[str, Ending] = {
    "timed_out": TIME_LIMIT,
    "cancelled": STOPPED,
    "connection_lost": CONNECTION_LOST,
}

#: The exit status of a command that ran a turn: 0 for an answer, 1 for any other ending, 2 for a
#: usage error, 3 when no gateway of this home could be reached or started. A run a signal ended
#: exits as that signal ends a program.
EXIT_ANSWERED = 0
EXIT_OTHER = 1
EXIT_USAGE = 2
EXIT_NO_GATEWAY = 3


def exit_status(ending: str) -> int:
    """The status a command exits with for a turn that ended *ending*."""
    return EXIT_ANSWERED if ending == ANSWERED else EXIT_OTHER


@dataclass(frozen=True)
class Refused:
    """A call a gate refused before it ran: the gate's word (``llm.events.REFUSED_BY_WORDS``, or
    a tool's own control; empty for a call whose approval ended it), and the rule, in words."""

    tool_call_id: str
    tool: str
    refused_by: str
    refused_rule: str


@dataclass(frozen=True)
class Failure:
    """An error the turn, or its door, ended with: a wire code (``http_errors``), its words, and
    whether the same turn could go through if sent again."""

    code: str
    message: str
    retryable: bool = False


@dataclass(frozen=True)
class Helper:
    """A helper the turn started, and how it stands."""

    work: str
    agent: str
    state: str
    ended_at: str | None


@dataclass(frozen=True)
class RunResult:
    """One headless turn's result. ``steps`` is the inferences the runtime says it made, ``None``
    when it did not say; ``usage`` is the turn's own, ``usage_with_helpers`` with its helpers'
    added; ``text`` is the shown reply's text parts, joined; ``structured`` is ``None`` until a turn
    carries a result schema (#4023)."""

    session: str
    message_id: str
    outcome: str | None
    ending: Ending
    steps: int | None = None
    duration_ms: int = 0
    usage: dict[str, Any] | None = None
    usage_with_helpers: dict[str, Any] | None = None
    refused: tuple[Refused, ...] = ()
    errors: tuple[Failure, ...] = ()
    text: str = ""
    structured: dict[str, Any] | None = None
    helpers: tuple[Helper, ...] = ()
    format_version: int = FORMAT_VERSION

    def to_dict(self) -> dict[str, Any]:
        """The result as JSON holds it, every field always there, its version first."""
        out = dataclasses.asdict(self)
        return {"format_version": out.pop("format_version"), **out}


def ending_of(outcome: str | None, *, run_stop: str = "") -> Ending:
    """How a turn ended: as its door says when the door stopped waiting for it (*run_stop*, a
    :data:`BY_RUN_STOP` key), else by the *outcome* it ended with in the gateway; :data:`ERROR`
    for a turn with neither."""
    if run_stop:
        return BY_RUN_STOP[run_stop]
    return BY_OUTCOME.get(outcome or "", ERROR)


def of(
    document: Mapping[str, Any] | None,
    *,
    session: str,
    message_id: str,
    ending: Ending | None = None,
    duration_ms: int = 0,
    errors: Iterable[Failure] = (),
) -> RunResult:
    """The result of the turn *document* describes (``None`` for a turn that never started), as
    *ending* when the door decided it, else as the turn's outcome. *errors* are the door's own,
    after the turn's."""
    document = document or {}
    outcome = document.get("outcome") if document.get("state") == "settled" else None
    reply = _reply(document.get("reply"))
    usage = _usage(document.get("usage"), reply)
    helpers = _helpers(reply)
    turn_error = document.get("error")
    found = (
        [
            Failure(
                str(turn_error.get("code") or ""),
                str(turn_error.get("message") or ""),
                bool(turn_error.get("retryable")),
            )
        ]
        if isinstance(turn_error, Mapping)
        else []
    )
    return RunResult(
        session=str(document.get("session") or session),
        message_id=str(document.get("message_id") or message_id),
        outcome=outcome,
        ending=ending or ending_of(outcome),
        steps=_steps(reply),
        duration_ms=duration_ms,
        usage=usage,
        usage_with_helpers=_with_helpers(usage, reply),
        refused=tuple(_refused(reply)),
        errors=(*found, *errors),
        text=_text(reply),
        helpers=helpers,
    )


# ── reading the reply ──────────────────────────────────────────────────────────────────────────


def _reply(data: Any) -> turns.Message | None:
    """The shown reply, typed; ``None`` for a turn with none yet."""
    if not isinstance(data, Mapping):
        return None
    return turns.Message.from_dict(dict(data))


def _text(reply: turns.Message | None) -> str:
    if reply is None:
        return ""
    said = [p.text.strip() for p in reply.parts if isinstance(p, turns.TextPart) and p.text.strip()]
    return "\n\n".join(said)


def _refused(reply: turns.Message | None) -> Iterable[Refused]:
    for part in reply.parts if reply is not None else ():
        if isinstance(part, turns.ToolPart) and part.state == "refused":
            yield Refused(part.tool_call_id, part.tool, part.refused_by, part.refused_rule)


def _helpers(reply: turns.Message | None) -> tuple[Helper, ...]:
    return tuple(
        Helper(part.work, part.agent, part.state, part.ended_at)
        for part in (reply.parts if reply is not None else ())
        if isinstance(part, turns.HelperPart)
    )


def _telemetry(reply: turns.Message | None) -> Mapping[str, Any]:
    told = reply.facts.turn_telemetry if reply is not None else None
    return told if isinstance(told, Mapping) else {}


def _steps(reply: turns.Message | None) -> int | None:
    steps = _telemetry(reply).get("steps")
    return steps if isinstance(steps, int) and steps > 0 else None


#: The usage a result says, by :class:`turns.Usage`'s fields: every one always there.
_USAGE_FIELDS = tuple(f.name for f in dataclasses.fields(turns.Usage))


def _usage(recorded: Any, reply: turns.Message | None) -> dict[str, Any] | None:
    """The turn's usage: as the turn records it, else as its telemetry says it; ``None`` when the
    runtime reported none."""
    if isinstance(recorded, Mapping):
        return dataclasses.asdict(turns.Usage.from_dict(dict(recorded)))
    told = _telemetry(reply)
    if not told:
        return None
    known = {name: told[name] for name in _USAGE_FIELDS if name in told}
    return dataclasses.asdict(turns.Usage(**known))


#: The counts a helper's usage adds to its turn's: its tokens and its cost, not its time.
_SUMMED = tuple(
    f.name
    for f in dataclasses.fields(turns.Usage)
    if f.type in ("int", "float", int, float) and f.name != "duration_ms"
)


def _with_helpers(
    usage: dict[str, Any] | None, reply: turns.Message | None
) -> dict[str, Any] | None:
    """*usage* with each helper's added, when a helper's part carries its own (``result.usage``)."""
    theirs = [
        part.result["usage"]
        for part in (reply.parts if reply is not None else ())
        if isinstance(part, turns.HelperPart)
        and isinstance(part.result, Mapping)
        and isinstance(part.result.get("usage"), Mapping)
    ]
    if usage is None and not theirs:
        return None
    total = dict(usage or dataclasses.asdict(turns.Usage()))
    for each in theirs:
        for name in _SUMMED:
            value = each.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                total[name] = total.get(name, 0) + value
    return total


__all__ = [
    "ANSWERED",
    "BY_OUTCOME",
    "BY_RUN_STOP",
    "CONNECTION_LOST",
    "ENDINGS",
    "ERROR",
    "EXIT_ANSWERED",
    "EXIT_NO_GATEWAY",
    "EXIT_OTHER",
    "EXIT_USAGE",
    "FORMAT_VERSION",
    "GATEWAY_INTERRUPTED",
    "NEEDS_APPROVAL",
    "REFUSED_TO_START",
    "STOPPED",
    "TIME_LIMIT",
    "Ending",
    "Failure",
    "Helper",
    "Refused",
    "RunResult",
    "ending_of",
    "exit_status",
    "of",
]
