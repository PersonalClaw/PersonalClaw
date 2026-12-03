"""A call a gate refused before it ran says, in its turn, which gate refused it and by what rule.

🔴 A chat turn's tool part had ``refused_by`` and ``refused_rule`` (shared contracts §3.3), and
nothing filled them: the chat's gates wrote only their sentence ("Not run: the chat's task mode is
Ask."), and a gate of the runtime's own put its word on the call's result, which the chat kept
nowhere. So a script reading the turn could tell a refused call only by its words, and a call the
runtime's own gate refused read as one that ran and failed. Now each gate's line names it, in the
gates' words (``llm.events.REFUSED_BY_WORDS``, the ones ``approval_decision.decide`` says), with
its rule, a runtime's refusal is kept on the call's row, and the turn's part reads both.

The rows are read as the turn document reads them (``turn_rows.from_rows``); the gates run through
the real runner, with only the runtime a fake.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw import turn_rows, turns
from personalclaw.dashboard.chat_runner import run_chat
from personalclaw.dashboard.state import DashboardState, _ChatSession
from personalclaw.history import ConversationLog
from personalclaw.llm.events import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TOOL_CALL,
    EVENT_TOOL_RESULT,
    REFUSED_BY_WORDS,
    TOOL_META_AUTO_DENIED,
    TOOL_META_REFUSED_BY,
    AgentEvent,
)

pytestmark = pytest.mark.deep


SESSION = "dashboard:s1"
_TS = "2026-11-25T10:00:0{}+00:00"


def _rows(*tool_rows: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"role": "user", "content": "do it", "ts": _TS.format(0)},
        *tool_rows,
        {"role": "assistant", "content": "Done.", "ts": _TS.format(9)},
    ]


def _part(rows: list[dict[str, Any]], call_id: str = "c1") -> turns.ToolPart:
    (part,) = [
        p
        for m in turn_rows.from_rows(rows, session_key=SESSION, home=None)
        for p in m.parts
        if isinstance(p, turns.ToolPart) and p.tool_call_id == call_id
    ]
    return part


def _call(n: int = 1, **meta: Any) -> dict[str, Any]:
    return {
        "role": "tool",
        "content": "write_file",
        "ts": _TS.format(n),
        "meta": {"tool_call_id": "c1", "input": '{"path": "a.md"}', **meta},
    }


def _line(note: str, **meta: Any) -> dict[str, Any]:
    return {
        "role": "tool",
        "content": f"write_file — {note}",
        "ts": _TS.format(2),
        "meta": {"about_call": "c1", "note": note, **meta},
    }


# ── the rows ─────────────────────────────────────────────────────────────────────────────────


def test_a_gates_line_names_the_gate_and_its_rule_on_the_calls_part() -> None:
    rows = _rows(
        _call(),
        _line(
            "Not run: the chat's task mode is Ask.",
            refused_by="task_mode",
            refused_rule="the chat's task mode is Ask",
        ),
    )
    part = _part(rows)
    assert (part.state, part.refused_by, part.refused_rule) == (
        "refused",
        "task_mode",
        "the chat's task mode is Ask",
    )


def test_a_runtimes_own_refusal_is_refused_not_failed() -> None:
    """🔴 Before: a call the runtime's own gate refused (here its loop breaker) read as a call that
    ran and failed, which a Retry then asks about as one that may have changed something."""
    rows = _rows(
        _call(
            done=True,
            ok=False,
            output="refused: the same call failed three times",
            refused_by="loop_breaker",
            refused_rule="the same call failed three times",
        )
    )
    part = _part(rows)
    assert (part.state, part.refused_by) == ("refused", "loop_breaker")
    assert not turns.may_have_run(part)


def test_a_completed_call_whose_output_says_denied_is_completed() -> None:
    part = _part(_rows(_call(done=True, output="Access denied for user 'bob' (no rows matched)")))
    assert (part.state, part.refused_by) == ("completed", "")


def test_an_older_gates_line_without_its_word_still_reads_refused() -> None:
    """The rows a chat wrote before the gate was named: refused, with no gate to name."""
    part = _part(_rows(_call(), _line("Not run: the chat's task mode is Ask.")))
    assert (part.state, part.refused_by, part.refused_rule) == ("refused", "", "")


# ── the runner ───────────────────────────────────────────────────────────────────────────────


def _client(events: list[AgentEvent]) -> AsyncMock:
    async def stream():
        for event in events:
            yield event

    client = AsyncMock()
    client.provider_id = "scripted"
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.stream = MagicMock(side_effect=lambda *a, **kw: stream())
    return client


def _state(tmp_path, events: list[AgentEvent]) -> DashboardState:
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.record_failure = AsyncMock()
    sessions.check_context_usage = MagicMock()
    sessions.record_success = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(_client(events), True, False))
    state = DashboardState(
        sessions=sessions, start_time=0.0, conversation_log=ConversationLog(base_dir=tmp_path)
    )
    from personalclaw.hooks import ToolHookResult

    cb = MagicMock()
    cb.hooks.on_tool_call.return_value = ToolHookResult.allow()
    cb.build_message.return_value = ("hello", None)
    cb.conversation_log = MagicMock()
    cb.conversation_log.read_messages = MagicMock(return_value=[])
    state.context_builder = cb
    hooks = MagicMock()
    hooks.fire_for_ids = AsyncMock(return_value=[])
    state._hook_store = hooks
    state.broadcast_ws = MagicMock()
    state.push_sessions_update = MagicMock()
    state.push_refresh = MagicMock()
    return state


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)


async def _turn(state: DashboardState, session: _ChatSession) -> None:
    with (
        patch("personalclaw.dashboard.chat_runner.sel", MagicMock()),
        patch("personalclaw.dashboard.chat_runner.maybe_offer_check_work"),
        patch("personalclaw.dashboard.chat_runner._maybe_followups", new=AsyncMock()),
        patch("personalclaw.dashboard.chat_plan.maybe_submit_plan_draft"),
    ):
        await run_chat(state, session, "write the notes")


def _session(state: DashboardState) -> _ChatSession:
    session = state.get_or_create_session("s1")
    session._titled = True  # the auto-title call is a model call of its own; not this contract
    return session


_WRITE = '{"path": "notes.md", "content": "hi"}'
_ASKS = [
    AgentEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title="write_file", tool_input=_WRITE),
    AgentEvent(
        kind=EVENT_PERMISSION_REQUEST,
        tool_call_id="c1",
        title="write_file",
        tool_input=_WRITE,
        request_id="r1",
        risk_level="caution",
    ),
    AgentEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
]


@pytest.mark.asyncio
async def test_a_call_the_task_mode_refused_names_the_task_mode(tmp_path) -> None:
    state = _state(tmp_path, _ASKS)
    session = _session(state)
    session._task_mode = "ask"
    await _turn(state, session)
    part = _part(session.messages)
    assert (part.state, part.refused_by) == ("refused", "task_mode"), session.messages
    assert part.refused_rule, "the rule the gate refused it by"


@pytest.mark.asyncio
async def test_a_call_nobody_could_be_asked_about_names_no_one_to_ask(tmp_path) -> None:
    state = _state(tmp_path, _ASKS)
    session = _session(state)
    session._unattended = True
    await _turn(state, session)
    part = _part(session.messages)
    assert (part.state, part.refused_by) == ("refused", "no_one_to_ask"), session.messages


@pytest.mark.asyncio
async def test_a_call_the_runtimes_own_gate_refused_names_that_gate(tmp_path) -> None:
    events = [
        AgentEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title="write_file", tool_input=_WRITE),
        AgentEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="c1",
            title="write_file",
            tool_output="Refused: the chat's task mode is Ask.",
            tool_meta={"ok": False, TOOL_META_REFUSED_BY: "task_mode"},
        ),
        AgentEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    state = _state(tmp_path, events)
    session = _session(state)
    await _turn(state, session)
    part = _part(session.messages)
    assert (part.state, part.refused_by) == ("refused", "task_mode"), session.messages
    assert part.refused_rule == "Refused: the chat's task mode is Ask."


@pytest.mark.asyncio
async def test_a_call_the_runtime_declined_as_unattended_names_no_one_to_ask(tmp_path) -> None:
    """A call the runtime marks only auto-denied (it needed an approval and the run is unattended,
    with no gate of its own named) is one nobody could be asked about: its part names no_one_to_ask,
    with the runtime's words as its rule."""
    declined = "Declined: this run is unattended, so nobody could approve write_file."
    events = [
        AgentEvent(kind=EVENT_TOOL_CALL, tool_call_id="c1", title="write_file", tool_input=_WRITE),
        AgentEvent(
            kind=EVENT_TOOL_RESULT,
            tool_call_id="c1",
            title="write_file",
            tool_output=declined,
            tool_meta={"ok": False, TOOL_META_AUTO_DENIED: True},
        ),
        AgentEvent(kind=EVENT_COMPLETE, stop_reason="end_turn"),
    ]
    state = _state(tmp_path, events)
    session = _session(state)
    await _turn(state, session)
    part = _part(session.messages)
    assert (part.state, part.refused_by) == ("refused", "no_one_to_ask"), session.messages
    assert part.refused_rule == declined


def test_a_gates_words_with_a_token_in_them_are_kept_masked() -> None:
    """A gate's words can quote what the call carried: the rule kept beside the line, and the line
    itself, hold a token-shaped value masked, as the call's title is."""
    from personalclaw.dashboard import step_notes

    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    session = MagicMock()
    event = AgentEvent(
        kind=EVENT_TOOL_CALL, tool_call_id="c1", title="run_command", tool_input="{}"
    )
    line = step_notes.note_refusal(
        session,
        event,
        f"Refused: the command sends {token} to a host off the list.",
        refused_by="task_mode",
    )
    (_kind, text, _css), kwargs = session.append.call_args
    meta = kwargs["meta"]
    for said in (line, text, meta[step_notes.NOTE], meta[step_notes.REFUSED_RULE]):
        assert token not in said, said
    assert meta[step_notes.REFUSED_RULE].startswith("Refused: the command sends ")
    assert meta[step_notes.REFUSED_RULE].endswith(" to a host off the list")
    assert meta[step_notes.REFUSED_BY] == "task_mode"


def test_every_word_the_chat_gates_write_is_a_gates_word() -> None:
    """The words the chat's own gates name themselves by are the closed set's (§8.2): a typo would
    be a gate nothing knows."""
    import ast
    from pathlib import Path

    dashboard = Path(__file__).resolve().parents[1] / "src" / "personalclaw" / "dashboard"
    said: set[str] = set()
    for path in dashboard.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                for kw in node.keywords:
                    if kw.arg == "refused_by" and isinstance(kw.value, ast.Constant):
                        said.add(kw.value.value)
                    if kw.arg == "refused_by" and isinstance(kw.value, ast.BoolOp):
                        said |= {v.value for v in kw.value.values if isinstance(v, ast.Constant)}
    assert {"task_mode", "no_one_to_ask", "run_bounds", "hook", "deny_list"} <= said, said
    assert said <= REFUSED_BY_WORDS, sorted(said - REFUSED_BY_WORDS)
