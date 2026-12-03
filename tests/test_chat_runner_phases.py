"""The chat runner as five phases over one turn record, held to the runner it replaced (#4016).

Splitting ``chat_runner.run_chat`` into phases is a pure refactor, and "pure" is a claim a passing
suite cannot settle: the suites assert what someone thought to assert, and the risk of moving a
3,600-line turn is the order of two frames, a row one ending forgot, an audit call made one branch
early. So the bar is the bytes. Each scenario below drives the real ``run_chat`` over a scripted
runtime and records, in the order they happen:

* every frame the chat's clients are sent (``broadcast_ws``), every row the global stream carries
  (``_broadcast``) and every push of the sessions list or a refresh;
* every log line the turn writes at INFO and above;
* and at the end: the chat's rows, its phase as the page reads it, and every call the turn made
  on the runtime, the session manager and the audit log (``sel``).

The records were captured from the runner before the split and are committed under
``fixtures/chat_runner_golden``; the split must reproduce each byte for byte. Each scenario covers
one path: a native turn with an approval allowed and one rejected; an agent CLI turn's text,
thinking and tools; a permission it asks allowed and one rejected; a question it puts; a steer; a
stop; an answer cut off at its output cap; its connection lost after a step, and before one; and
the status events (a compaction, a substituted model, a retry, a switched agent, a carried-on
answer, a cleared status, a spend).

Regenerating them is a deliberate act: run this module as a script
(``python tests/test_chat_runner_phases.py``) on the runner the goldens are to describe. There is
no environment variable that rewrites them, because a golden rewritten by the run under test
blesses whatever that run did.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import enum
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

pytestmark = pytest.mark.deep


GOLDEN_DIR = Path(__file__).parent / "fixtures" / "chat_runner_golden"


# ── the record ─────────────────────────────────────────────────────────────────────────────────


#: Keys whose value is a moment or a length of time: recorded as their presence, not their value.
_TIMES = frozenset(
    {
        "ts",
        "timestamp",
        "time",
        "at",
        "created_at",
        "updated_at",
        "started_at",
        "ended_at",
        "finished_at",
        "last_activity",
        "elapsed",
        "elapsed_ms",
        "elapsed_s",
        "duration",
        "duration_ms",
        "duration_s",
        "since",
        "started",
        "deadline",
        "expires_at",
        "asked_at",
        "answered_at",
        "turn_started_at",
        "phase_since",
        "seq",
    }
)
#: Keys whose value is a fresh random id (``uuid4().hex``, or a slice of it). `_HEX` tells an id
#: by its mix of letters and digits, so one that came out all digits kept its value: a queued
#: message's 12-character id does about one time in three hundred. Under these keys a hex value is
#: an id whatever its characters.
_IDS = frozenset({"queue_id", "id", "origin_harness"})
_HEX_ID = re.compile(r"[0-9a-f]{8,}")

_HOME: list[str] = []
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_HEX = re.compile(r"\b(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{10,}\b")
#: A sortable id (`ids.new_id`): a prefix, then 26 base-32 characters.
_ULID = re.compile(r"(?<![0-9a-z])0[0-9a-hjkmnp-tv-z]{25}(?![0-9a-z])")
_ISO = re.compile(r"\b\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:?\d\d)?")
_CLOCK = re.compile(r"\b\d+(?:\.\d+)?\s?(?:ms|s)\b")
#: A length of time in words (`work_phase`'s "Done in …", `lifetimes.duration_words`).
_SPOKEN = re.compile(r"\b(?:under a second|\d+ (?:second|minute|hour|day)s?)\b")
#: An approval's id (`agent_request_<8 hex>_<epoch>`) and a mock's address in a repr.
_REQUEST = re.compile(r"(?<=_)[0-9a-f]{8}_\d{9,}\.\d+")
_ADDRESS = re.compile(r"id='\d+'")
#: A turn's size of context fed ("Injected 10,340 chars of context …"), when it fed any. The
#: context names the home's paths and quotes reference text, so its length moves with the
#: machine (CI's home is not ours) and with any change to that text, neither of which is the
#: runner's. `_native_approvals` pins the number to the assembly instead; a turn fed none keeps
#: its 0, which no path moves.
_FED = re.compile(r"(?<=Injected )[1-9][\d,]*(?= chars of context)")


def _words(text: str) -> str:
    for home in _HOME:
        text = text.replace(home, "<home>")
    text = _FED.sub("<n>", text)
    text = _UUID.sub("<uuid>", text)
    text = _ULID.sub("<ulid>", text)
    text = _ISO.sub("<iso>", text)
    text = _REQUEST.sub("<request>", text)
    text = _ADDRESS.sub("id='<n>'", text)
    text = _HEX.sub("<hex>", text)
    return _SPOKEN.sub("<dur>", _CLOCK.sub("<dur>", text))


def _plain(value: Any, key: str = "") -> Any:
    """*value* as JSON can hold it, its ids and times written as what they are, so two runs of
    one scenario record the same bytes and a new kind of value is a red, not a ``repr``."""
    if key in _TIMES and value not in (None, "") and not isinstance(value, bool):
        return "<time>"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if key in _IDS and isinstance(value, str) and _HEX_ID.fullmatch(value):
        return "<hex>"
    if isinstance(value, str):
        return _words(value)
    if isinstance(value, enum.Enum):
        return _plain(value.value)
    if isinstance(value, BaseException):
        return {"exception": type(value).__name__, "words": _words(str(value))}
    if isinstance(value, Path):
        return _words(str(value))
    if isinstance(value, mock.Mock):
        return "<mock>"
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        fields = {f.name: _plain(getattr(value, f.name), f.name) for f in dataclasses.fields(value)}
        return {"dataclass": type(value).__name__, **fields}
    if isinstance(value, dict):
        return {str(k): _plain(item, str(k)) for k, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(json.dumps(_plain(item), sort_keys=True) for item in value)
    if callable(value):
        # Not by the function a closure is defined in: which function holds a step of the turn
        # is not what the turn does.
        name = getattr(value, "__qualname__", type(value).__name__)
        return f"<callable {name.rsplit('<locals>.', 1)[-1]}>"
    return f"<{type(value).__name__}>"


#: The tasks a turn runs as: the one that awaited ``run_chat`` and each one it handed its message
#: on to (``session.task``). What another task sends (an Inbox row's update, an answer pressed
#: beside the turn) lands among the turn's lines wherever the event loop schedules it, so those
#: are kept apart and compared as a set; the turn's own lines are compared in their order.
_TURN_TASKS: set[int] = set()


def _tag(entry: dict[str, Any]) -> dict[str, Any]:
    task = asyncio.current_task() if _running() else None
    coro = task.get_coro() if task is not None else None
    entry["_turn"] = task is not None and (
        id(task) in _TURN_TASKS or getattr(coro, "__qualname__", "") == "run_chat"
    )
    return entry


def _running() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


#: What the state sends on a timer of its own, coalescing what changed since its last send: one
#: run's timer fires before the turn's end and the next run's after, so they are no turn's lines.
_COALESCED = frozenset({"running_changed", "waiting_changed", "work_phase"})


def _render(log: list[dict[str, Any]]) -> str:
    own = [{k: v for k, v in line.items() if k != "_turn"} for line in log if line.get("_turn", 1)]
    beside = sorted(
        json.dumps({k: v for k, v in line.items() if k != "_turn"}, sort_keys=True)
        for line in log
        if not line.get("_turn", 1)
        and (line.get("ws") or [""])[0] not in _COALESCED
        and "push" not in line
    )
    lines = [json.dumps(line, sort_keys=True, ensure_ascii=False) for line in own]
    lines.append(json.dumps({"beside_the_turn": [json.loads(b) for b in beside]}, sort_keys=True))
    return "".join(line + "\n" for line in lines)


def _calls(name: str, recorder: mock.Mock) -> list[dict[str, Any]]:
    """Every call made on *recorder*, by its dotted name, with its arguments."""
    return [
        {name: [call_name, _plain(list(args)), _plain(dict(kwargs))]}
        for call_name, args, kwargs in recorder.mock_calls
        if not call_name.endswith("__bool__")
    ]


#: The loggers a turn's engine writes with: the split keeps writing with the runner's own, so an
#: operator's filter on it still finds every line. Other modules' lines are not the engine's, and
#: some come once a process (a snippet seeded, a missing config), so they are not recorded.
ENGINE_LOGGERS = frozenset({"personalclaw.dashboard.chat_runner"})


class _Lines(logging.Handler):
    """The log lines the turn's engine writes, at INFO and above, in order, into the record."""

    def __init__(self, log: list[dict[str, Any]]) -> None:
        super().__init__(logging.INFO)
        self.log = log

    def emit(self, record: logging.LogRecord) -> None:
        if record.name in ENGINE_LOGGERS:
            self.log.append(
                _tag({"log": [record.levelname, record.name, _words(record.getMessage())]})
            )


# ── the scripted world ─────────────────────────────────────────────────────────────────────────


def _event(kind: str, **fields: Any) -> Any:
    from personalclaw.llm.events import AgentEvent

    return AgentEvent(kind=kind, **fields)


def _text(text: str) -> Any:
    return _event("text_chunk", text=text)


def _done(stop_reason: str = "end_turn", **fields: Any) -> Any:
    return _event("complete", stop_reason=stop_reason, **fields)


def _call(call_id: str, title: str, tool_input: str = "{}", **fields: Any) -> Any:
    return _event("tool_call", tool_call_id=call_id, title=title, tool_input=tool_input, **fields)


def _ask(request_id: str, call_id: str, title: str) -> Any:
    options = [
        {"optionId": "allow-once", "name": "Allow", "kind": "allow_once"},
        {"optionId": "reject-once", "name": "Reject", "kind": "reject_once"},
    ]
    return _event(
        "permission_request",
        request_id=request_id,
        tool_call_id=call_id,
        title=title,
        options=options,
        tool_input='{"command": "make clean"}',
    )


#: A script: each entry is one runtime's stream, a list of events, an exception to raise, an
#: awaitable to wait on, or a callable that returns one.
Script = list[Any]


def _client(script: Script, log: list[dict[str, Any]]) -> mock.AsyncMock:
    client = mock.AsyncMock()
    client.provider_id = "scripted"
    client.asks_through_elicitation = False
    client.exit_code = 1
    client.context_usage_pct = mock.MagicMock(return_value=10.0)

    async def stream(*_a: Any, **_kw: Any) -> AsyncIterator[Any]:
        for step in script:
            if isinstance(step, BaseException):
                raise step
            if callable(step) and not hasattr(step, "kind"):
                waited = step()
                if asyncio.iscoroutine(waited) or isinstance(waited, asyncio.Future):
                    await waited
                continue
            yield step

    client.stream = mock.MagicMock(side_effect=stream)
    return client


@dataclasses.dataclass
class _World:
    state: Any
    session: Any
    clients: list[mock.AsyncMock]
    sessions: mock.MagicMock
    sel: mock.MagicMock
    log: list[dict[str, Any]]


def _world(tmp_path: Path, log: list[dict[str, Any]], *scripts: Script) -> _World:
    from personalclaw.dashboard.state import DashboardState
    from personalclaw.history import ConversationLog
    from personalclaw.hooks import ToolHookResult

    clients = [_client(script, log) for script in scripts]
    acquired = [(client, True, False) for client in clients]
    sessions = mock.MagicMock(count=0)
    sessions.get_pid = mock.MagicMock(return_value=None)
    sessions.record_failure = mock.AsyncMock()
    sessions.check_context_usage = mock.MagicMock()
    sessions.record_success = mock.MagicMock()
    sessions.stop_turn = mock.AsyncMock(return_value="soft")
    sessions.get_or_create = mock.AsyncMock(side_effect=acquired)
    state = DashboardState(
        sessions=sessions,
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path / "sessions"),
    )
    builder = mock.MagicMock()
    builder.hooks.on_tool_call.return_value = ToolHookResult.allow()
    builder.build_message.return_value = ("hello", None)
    builder.conversation_log = mock.MagicMock()
    builder.conversation_log.read_messages = mock.MagicMock(return_value=[])
    state.context_builder = builder
    state._hook_store = mock.MagicMock(fire_for_ids=mock.AsyncMock(return_value=[]))
    _record_frames(state, log)
    state.push_refresh = mock.MagicMock(
        side_effect=lambda *a, **kw: log.append(_tag({"push": ["refresh", _plain(list(a))]}))
    )
    session = state.get_or_create_session("golden")
    session._trust = True
    session._titled = True
    return _World(state, session, clients, sessions, mock.MagicMock(), log)


def _record_frames(state: Any, log: list[dict[str, Any]]) -> None:
    """What *state* sends its clients and its global stream, into the record."""
    state.broadcast_ws = mock.MagicMock(
        side_effect=lambda kind, payload=None, *a, **kw: log.append(
            _tag({"ws": [kind, _plain(payload)]})
        )
    )
    state._broadcast = mock.MagicMock(
        side_effect=lambda payload, *a, **kw: log.append(_tag({"broadcast": _plain(payload)}))
    )
    state.push_sessions_update = mock.MagicMock(
        side_effect=lambda *a, **kw: log.append(_tag({"push": "sessions"}))
    )


async def _pending(world: _World, *, count: int = 1) -> str:
    """The key of the chat's *count*-th approval to be asked, once the chat waits on its answer.

    Not as soon as its answer's future is there: the chat lists the approval before it waits, and
    on a loaded machine that takes longer than a poll. An answer given in between finds the chat
    not yet waiting, so it skips what the chat does as it starts to wait (keeping the turn for a
    restart), and the rows would say how fast the machine was. A future a task awaits holds that
    task's wake-up among its callbacks, and nothing else adds one to an approval's future."""
    for _ in range(1000):
        futures = world.session._approval_futures.items()
        waiting = [k for k, f in futures if not f.done() and f._callbacks]
        if waiting:
            return waiting[0]
        await asyncio.sleep(0.01)
    raise AssertionError("the chat never asked")


async def _run(
    world: _World,
    message: str = "check the repo",
    *,
    meanwhile: Callable[[_World], Awaitable[None]] | None = None,
) -> None:
    """One turn, run as the chat's task as its doors run it, and every turn it hands its message
    on to; *meanwhile* runs beside it."""
    from personalclaw.dashboard.chat_runner import run_chat

    _TURN_TASKS.clear()
    _TURN_TASKS.add(id(asyncio.current_task()))
    world.session.append("user", message, "msg msg-u")
    with (
        mock.patch("personalclaw.dashboard.chat_runner.sel", world.sel),
        mock.patch("personalclaw.dashboard.chat_runner.maybe_offer_check_work"),
        mock.patch("personalclaw.dashboard.chat_runner._maybe_followups", new=mock.AsyncMock()),
        mock.patch("personalclaw.dashboard.chat_plan.maybe_submit_plan_draft"),
    ):
        beside = asyncio.ensure_future(meanwhile(world)) if meanwhile else None
        world.session.task = asyncio.ensure_future(run_chat(world.state, world.session, message))
        while world.session.task is not None and not world.session.task.done():
            _TURN_TASKS.add(id(world.session.task))
            done, _ = await asyncio.wait({world.session.task}, timeout=20)
            assert done, "the turn never ended"
        if beside is not None:
            await asyncio.wait_for(beside, timeout=20)
        await _quiet(world.log)


async def _quiet(log: list[dict[str, Any]]) -> None:
    """Wait until what the turn left scheduled has sent what it sends: the record has grown by
    nothing for a while. A frame a task left behind otherwise lands in one run and not the next."""
    still = 0
    seen = len(log)
    for _ in range(200):
        await asyncio.sleep(0.01)
        still = still + 1 if len(log) == seen else 0
        seen = len(log)
        if still >= 10:
            return


def _close(world: _World) -> None:
    """The turn's ending, read as every surface reads it."""
    from personalclaw.dashboard import chat_phase

    world.log.append({"rows": _plain(world.session.messages)})
    world.log.append({"served": _plain(chat_phase.served(world.session))})
    for index, client in enumerate(world.clients):
        world.log.extend(_calls(f"client{index}", client))
    world.log.extend(_calls("sessions", world.sessions))
    world.log.extend(_calls("sel", world.sel))


async def _scripted(
    log: list[dict[str, Any]], tmp: Path, *scripts: Script, trust: bool = True, **run: Any
) -> None:
    world = _world(tmp, log, *scripts)
    world.session._trust = trust
    await _run(world, **run)
    _close(world)


def _decide(action: str) -> Callable[[_World], Awaitable[None]]:
    async def answer(world: _World) -> None:
        from personalclaw.approval_answer import YOU

        world.state.decide_session_approval(world.session, await _pending(world), action, by=YOU)

    return answer


# ── the scenarios ──────────────────────────────────────────────────────────────────────────────


async def _cli_answer(log: list[dict[str, Any]], tmp: Path) -> None:
    await _scripted(
        log,
        tmp,
        [
            _event("thinking_chunk", text="Reading the repo."),
            _text("The repo is "),
            _text("clean."),
            _event("spent", input_tokens=120, output_tokens=8),
            _done(),
        ],
    )


async def _cli_tools(log: list[dict[str, Any]], tmp: Path) -> None:
    await _scripted(
        log,
        tmp,
        [
            _call("c1", "Run command", '{"command": "git status"}', tool_kind="execute"),
            _event(
                "tool_call_update",
                tool_call_id="c1",
                title="git status",
                tool_input='{"command": "git status --short"}',
            ),
            _event("tool_result", tool_call_id="c1", tool_output="nothing to commit"),
            _call("c2", "Read README.md", '{"path": "README.md"}', tool_kind="read"),
            _event("tool_result", tool_call_id="c2", tool_output="missing"),
            _text("Nothing to commit, and there is no README."),
            _done(),
        ],
    )


async def _cli_permission(log: list[dict[str, Any]], tmp: Path, action: str) -> None:
    await _scripted(
        log,
        tmp,
        [
            _call("c1", "Run command", '{"command": "make clean"}', tool_kind="execute"),
            _ask("r1", "c1", "Run command"),
            _event("tool_result", tool_call_id="c1", tool_output="ok"),
            _text("Cleaned the build folder."),
            _done(),
        ],
        trust=False,
        meanwhile=_decide(action),
    )


async def _cli_permission_allowed(log: list[dict[str, Any]], tmp: Path) -> None:
    await _cli_permission(log, tmp, "approved")


async def _cli_permission_rejected(log: list[dict[str, Any]], tmp: Path) -> None:
    await _cli_permission(log, tmp, "rejected")


async def _cli_question(log: list[dict[str, Any]], tmp: Path) -> None:
    question = json.dumps(
        {
            "questions": [
                {
                    "question": "Which database should the service use?",
                    "header": "Database",
                    "options": [{"label": "Postgres"}, {"label": "SQLite"}],
                    "multiSelect": False,
                }
            ]
        }
    )
    await _scripted(
        log,
        tmp,
        [
            _call("q1", "AskUserQuestion", question),
            _event("tool_result", tool_call_id="q1", tool_output="?"),
            _text("I'll wait for your choice."),
            _done(),
        ],
    )


async def _cli_steer(log: list[dict[str, Any]], tmp: Path) -> None:
    await _scripted(
        log,
        tmp,
        [
            _text("Starting with the tests."),
            _event("steer", text="Do the docs first."),
            _text("Doing the docs first."),
            _done(),
        ],
    )


async def _cli_stop(log: list[dict[str, Any]], tmp: Path) -> None:
    stopped = asyncio.Event()
    world = _world(
        tmp,
        log,
        [_text("Working on it."), stopped.wait, _done("cancelled")],
    )
    world.sessions.stop_turn = mock.AsyncMock(side_effect=lambda *a, **kw: _stop(stopped))

    async def press_stop(world: _World) -> None:
        from aiohttp.test_utils import TestClient, TestServer
        from chat_test_helpers import _api_app

        from personalclaw.dashboard.chat_handlers import api_chat_session_stop

        for _ in range(500):
            if any(m.get("content") == "Working on it." for m in world.session.messages) or any(
                "Working on it." in json.dumps(line) for line in world.log
            ):
                break
            await asyncio.sleep(0.01)
        app = _api_app(world.state)
        app.router.add_post("/api/chat/sessions/{session}/stop", api_chat_session_stop)
        async with TestClient(TestServer(app)) as http:
            resp = await http.post(f"/api/chat/sessions/{world.session.key}/stop")
            world.log.append({"stop": [resp.status, _plain(await resp.json())]})

    await _run(world, meanwhile=press_stop)
    _close(world)


def _stop(stopped: asyncio.Event) -> str:
    stopped.set()
    return "soft"


async def _cli_cut_off(log: list[dict[str, Any]], tmp: Path) -> None:
    """The stream ended before the model said it was finished (`AnswerCutOff`)."""
    from personalclaw.guardrails.failure import AnswerCutOff

    cut = AnswerCutOff(adapter="OpenAI-compatible", missing="a finish_reason", model="m")
    await _scripted(log, tmp, [_text("Revenue rose 12% in Q3, and"), cut])


async def _cli_out_of_output_room(log: list[dict[str, Any]], tmp: Path) -> None:
    """The model stopped at its output cap having written nothing a person can read."""
    await _scripted(log, tmp, [_done("max_tokens", output_cap=4096, output_tokens=4096)])


async def _cli_lost_after_a_step(log: list[dict[str, Any]], tmp: Path) -> None:
    from personalclaw.acp.errors import AcpProcessDied

    await _scripted(
        log,
        tmp,
        [_call("c1", "Run command", '{"command": "git status"}'), AcpProcessDied("agent exited")],
        [_text("Recovered answer."), _done()],
    )


async def _cli_lost_before_a_step(log: list[dict[str, Any]], tmp: Path) -> None:
    from personalclaw.acp.errors import AcpProcessDied

    await _scripted(
        log,
        tmp,
        [AcpProcessDied("agent exited")],
        [_text("Recovered answer."), _done()],
    )


async def _cli_error_stop(log: list[dict[str, Any]], tmp: Path) -> None:
    await _scripted(
        log,
        tmp,
        [_text("Half"), _done("error: agent exited")],
        [_text("Recovered answer."), _done()],
    )


async def _cli_statuses(log: list[dict[str, Any]], tmp: Path) -> None:
    await _scripted(
        log,
        tmp,
        [
            _event("compaction_status", text="Compacting the conversation."),
            _event("clear_status"),
            _event("model_substitution", text="claude-small"),
            _event("retrying", text="overloaded; retrying in 2s"),
            _event("agent_switched", text="reviewer"),
            _event("carried_on", text="Carried on from the last answer."),
            _text("All set."),
            _event("spent", input_tokens=9, output_tokens=3),
            _done(),
        ],
    )


async def _native_approvals(log: list[dict[str, Any]], tmp: Path) -> None:
    """The real native runtime over a scripted model: one call she allows, one she rejects."""
    from test_native_runtime import _defn, _ScriptedModel, _Tool

    from personalclaw.agents.native.runtime import NativeAgentRuntime
    from personalclaw.approval_answer import YOU
    from personalclaw.config import AppConfig
    from personalclaw.context import ContextBuilder
    from personalclaw.dashboard.state import DashboardState
    from personalclaw.history import ConversationLog
    from personalclaw.memory import MemoryStore
    from personalclaw.session import SessionManager
    from personalclaw.skills import SkillsLoader

    tool = _Tool(name="write_note", requires_approval=True)
    model = _ScriptedModel(
        [
            [_text("Saving two notes."), _call("n1", "write_note", '{"x": 1}'), _done("tool_use")],
            [_call("n2", "write_note", '{"x": 2}'), _done("tool_use")],
            [_text("Saved one; you turned the other down."), _done()],
        ]
    )

    def factory(_key: Any = None, **_kw: Any) -> NativeAgentRuntime:
        return NativeAgentRuntime(
            definition=_defn(), model_provider=model, tool_providers=[tool], cwd=tmp
        )

    sessions = SessionManager(AppConfig(), provider_factory=factory)
    convo = ConversationLog(base_dir=tmp / "sessions")
    state = DashboardState(sessions=sessions, start_time=0.0, conversation_log=convo)
    (tmp / "ws").mkdir(exist_ok=True)
    state.context_builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp / "ws"),
        skills=SkillsLoader(skills_path=tmp / "skills", install_builtins=False),
        conversation_log=convo,
    )
    state._hook_store = mock.MagicMock(fire_for_ids=mock.AsyncMock(return_value=[]))
    _record_frames(state, log)
    session = state.get_or_create_session("golden")
    session._titled = True
    sel = mock.MagicMock()
    world = _World(state, session, [], mock.MagicMock(), sel, log)

    async def answer(world: _World) -> None:
        for action in ("approved", "rejected"):
            key = await _pending(world)
            world.state.decide_session_approval(world.session, key, action, by=YOU)
            for _ in range(500):
                if key not in world.session._approval_futures or (
                    world.session._approval_futures[key].done()
                ):
                    break
                await asyncio.sleep(0.01)

    from personalclaw.dashboard import chat_runner

    assembled: list[tuple[str, Any]] = []
    assemble = chat_runner.assemble_context

    def assembling(builder: Any, message: str, **kw: Any) -> Any:
        out = assemble(builder, message, **kw)
        assembled.append((message, out))
        return out

    try:
        with mock.patch.object(chat_runner, "assemble_context", assembling):
            await _run(world, "save two notes", meanwhile=answer)
    finally:
        await sessions.close_all()
    # The size the turn says it was fed (masked in the golden: `_FED`) is the context its
    # assembly put before the message, block for block; and which blocks it put there is pinned
    # by name, which no path or reference text moves.
    ((message, out),) = assembled
    blocks = [c for c in out.components if c.name != "the user's request"]
    said = {
        int(n.replace(",", ""))
        for n in re.findall(r"Injected (\d[\d,]*) chars", json.dumps(session.messages, default=str))
    }
    fed = len(out.message) - len(message)
    assert said == {fed} and fed == sum(len(c.text) for c in blocks) > 0, (said, fed)
    log.append({"fed": [c.name for c in out.components]})
    log.append({"rows": _plain(session.messages)})
    log.append({"invoked": _plain(tool.invoked)})
    log.extend(_calls("sel", sel))


SCENARIOS: dict[str, Callable[[list[dict[str, Any]], Path], Awaitable[None]]] = {
    "native_approvals": _native_approvals,
    "cli_answer": _cli_answer,
    "cli_tools": _cli_tools,
    "cli_permission_allowed": _cli_permission_allowed,
    "cli_permission_rejected": _cli_permission_rejected,
    "cli_question": _cli_question,
    "cli_steer": _cli_steer,
    "cli_stop": _cli_stop,
    "cli_cut_off": _cli_cut_off,
    "cli_out_of_output_room": _cli_out_of_output_room,
    "cli_lost_after_a_step": _cli_lost_after_a_step,
    "cli_lost_before_a_step": _cli_lost_before_a_step,
    "cli_error_stop": _cli_error_stop,
    "cli_statuses": _cli_statuses,
}


@contextlib.contextmanager
def _lines_into(log: list[dict[str, Any]]):
    handler = _Lines(log)
    root = logging.getLogger("personalclaw")
    before = root.level
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    try:
        yield
    finally:
        root.removeHandler(handler)
        root.setLevel(before)


async def _capture(name: str, home: Path) -> str:
    log: list[dict[str, Any]] = []
    _TURN_TASKS.clear()
    _HOME[:] = [str(home.resolve()), str(home)]
    with (
        _lines_into(log),
        mock.patch("personalclaw.dashboard.state.config_dir", lambda: home),
    ):
        await SCENARIOS[name](log, home)
    return _render(log)


# ── the replay ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(SCENARIOS))
async def test_a_scripted_turn_writes_the_same_rows_as_before(name: str, tmp_path: Path) -> None:
    golden = GOLDEN_DIR / f"{name}.jsonl"
    assert golden.is_file(), f"no golden for {name}: run this module as a script to record it"
    assert await _capture(name, tmp_path) == golden.read_text(encoding="utf-8")


def test_every_scenario_has_a_golden_and_every_golden_a_scenario() -> None:
    held = sorted(path.stem for path in GOLDEN_DIR.glob("*.jsonl"))
    assert held == sorted(SCENARIOS)


def test_each_golden_reaches_the_path_it_is_named_for() -> None:
    """Vacuity: each recorded turn went where its name says, so no golden records a turn that
    ended before the path it is for."""
    reached = {
        "native_approvals": '"invoked": [{"x": 1}]',
        "cli_answer": '"content": "The repo is clean."',
        "cli_tools": "Nothing to commit, and there is no README.",
        "cli_permission_allowed": '"approved"',
        "cli_permission_rejected": '"rejected"',
        "cli_question": "Which database should the service use?",
        "cli_steer": "Do the docs first.",
        "cli_stop": '"stopped": true',
        "cli_cut_off": "a finish_reason",
        "cli_out_of_output_room": "4,096",
        "cli_lost_after_a_step": "your message was not sent again",
        "cli_lost_before_a_step": "Recovered answer.",
        "cli_error_stop": "Recovered answer.",
        "cli_statuses": "All set.",
    }
    assert sorted(reached) == sorted(SCENARIOS)
    for name, needle in reached.items():
        text = (GOLDEN_DIR / f"{name}.jsonl").read_text(encoding="utf-8")
        assert needle in text, f"{name}: its golden never reaches {needle}"


# ── deliberate regeneration ────────────────────────────────────────────────────────────────────


def _regenerate() -> None:
    """Record every scenario, each in a home of its own, never the default one."""
    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="chat-runner-golden-"))
    try:
        for name in sorted(SCENARIOS):
            home = root / name
            home.mkdir()
            os.environ["PERSONALCLAW_HOME"] = str(home)
            text = asyncio.run(_capture(name, home))
            (GOLDEN_DIR / f"{name}.jsonl").write_text(text, encoding="utf-8")
    finally:
        shutil.rmtree(root, ignore_errors=True)
    print(f"wrote {len(SCENARIOS)} goldens to {GOLDEN_DIR}")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent))
    sys.exit(_regenerate())
