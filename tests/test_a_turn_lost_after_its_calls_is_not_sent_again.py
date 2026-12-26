"""A turn whose agent is lost after it made calls is not sent again on its own.

Measured: an agent CLI's connection closed in the middle of a turn that had already run commands,
and PersonalClaw sent her message again by itself ("⟳ Connection lost — retrying..."), so each of
those commands could run a second time with nobody asked. Sent again, a turn repeats what it did.
So a turn that made calls nobody refused ends saying that the connection closed after them and
that her message was not sent again, and the chat's Retry sends it because she chose to. A turn
that made no call is still sent again on its own, as before: nothing it did can repeat. The chat
says so each time, whichever way the agent was lost, and a message that never gets through ends
saying what happened and what to do.

Each way a runtime is lost mid-turn is pinned: its process dying under the stream
(``AcpProcessDied``), the client answering that its process exited (``AcpError``), and the turn's
own completion naming the error (``stopReason`` ``error: …``). Everything runs through the real
runner; only the runtime is a fake.
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw.acp.errors import AcpError, AcpProcessDied
from personalclaw.dashboard import chat_phase, turn_endings, turn_settle
from personalclaw.dashboard.chat_runner import run_chat
from personalclaw.dashboard.state import DashboardState, _ChatSession
from personalclaw.history import ConversationLog
from personalclaw.llm.events import EVENT_COMPLETE, EVENT_TEXT_CHUNK, EVENT_TOOL_CALL, AgentEvent
from personalclaw.llm_helpers import PromptBusyExhaustedError

_CALL = AgentEvent(
    kind=EVENT_TOOL_CALL,
    tool_call_id="c1",
    title="Run command",
    tool_input='{"command": "git status"}',
)


def _client(stream) -> AsyncMock:
    client = AsyncMock()
    client.provider_id = "scripted"
    client.context_usage_pct = MagicMock(return_value=10.0)
    client.stream = MagicMock(side_effect=lambda *a, **kw: stream())
    return client


async def _answers():
    yield AgentEvent(kind=EVENT_TEXT_CHUNK, text="Recovered answer.")
    yield AgentEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")


def _state(tmp_path, first_turn) -> tuple[DashboardState, AsyncMock]:
    """A state whose first runtime streams ``first_turn`` and whose next one answers."""
    acquire = AsyncMock(
        side_effect=[(_client(first_turn), True, False), (_client(_answers), True, False)]
    )
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.record_failure = AsyncMock()
    sessions.check_context_usage = MagicMock()
    sessions.record_success = MagicMock()
    sessions.get_or_create = acquire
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
    return state, acquire


def _session(state: DashboardState) -> _ChatSession:
    session = state.get_or_create_session("s1")
    session._trust = True
    session._titled = True  # the auto-title call is a model call of its own; not this contract
    return session


async def _turn(state: DashboardState, session: _ChatSession) -> None:
    """Run one turn, and every turn it hands its message on to (a resend runs as the next)."""
    with (
        patch("personalclaw.dashboard.chat_runner.sel", MagicMock()),
        patch("personalclaw.dashboard.chat_runner.maybe_offer_check_work"),
        patch("personalclaw.dashboard.chat_runner._maybe_followups", new=AsyncMock()),
        patch("personalclaw.dashboard.chat_plan.maybe_submit_plan_draft"),
    ):
        await run_chat(state, session, "check the repo")
        while session.task is not None and not session.task.done():
            await asyncio.wait_for(session.task, timeout=10)


def _errors(session: _ChatSession) -> list[str]:
    return [m["content"] for m in session.messages if m.get("role") == "error"]


def _outcomes(state: DashboardState) -> list[str]:
    return [
        c.args[1].get("outcome")
        for c in state.broadcast_ws.call_args_list
        if c.args and c.args[0] == "chat_done"
    ]


async def _dies_after_a_call():
    yield _CALL
    raise AcpProcessDied("agent exited")


async def _exits_after_a_call():
    yield _CALL
    raise AcpError("ACP process exited unexpectedly")


async def _ends_in_an_error_after_a_call():
    yield _CALL
    yield AgentEvent(kind=EVENT_COMPLETE, stop_reason="error: agent exited")


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "first_turn",
    [_dies_after_a_call, _exits_after_a_call, _ends_in_an_error_after_a_call],
    ids=["process-died", "process-exited", "error-stop"],
)
async def test_a_turn_lost_after_a_call_ends_saying_so_and_is_not_sent_again(tmp_path, first_turn):
    state, acquire = _state(tmp_path, first_turn)
    session = _session(state)

    await _turn(state, session)

    assert acquire.await_count == 1, "her message was sent again by itself"
    said = turn_endings.lost_after_steps_notice("", 1)
    assert said == (
        "The connection to the agent closed after 1 step of this turn, so your message was not "
        "sent again: that could repeat them. Send it again to retry."
    )
    assert _errors(session) == [said], session.messages
    assert not any("retrying" in e for e in _errors(session))
    assert _outcomes(state) == ["error"]
    assert session._last_turn_errored is True


@pytest.mark.asyncio
async def test_a_turn_lost_before_any_call_is_still_sent_again(tmp_path):
    """The control: nothing ran, so nothing repeats, and the message is sent again on its own."""

    async def dies_at_once():
        raise AcpProcessDied("agent exited")
        yield  # an async generator that dies before its first event

    state, acquire = _state(tmp_path, dies_at_once)
    session = _session(state)

    await _turn(state, session)

    assert acquire.await_count == 2
    assert any("retrying" in e for e in _errors(session)), session.messages
    assert any(
        m.get("role") == "assistant" and "Recovered answer." in m.get("content", "")
        for m in session.messages
    ), session.messages
    assert _outcomes(state) == ["complete"]


def _lost(exc: Exception):
    """A turn whose agent is lost with *exc* before any step."""

    async def stream():
        raise exc
        yield  # an async generator that is lost before its first event

    return stream


_BUSY = PromptBusyExhaustedError("busy")
_LOSSES = [
    pytest.param(AcpProcessDied("agent exited"), False, id="process-died"),
    pytest.param(AcpError("ACP process exited unexpectedly"), False, id="process-exited"),
    pytest.param(_BUSY, True, id="busy"),
]
_SENT_AGAIN = {
    False: ("⟳ Connection lost — retrying...", "The connection to the agent was lost."),
    True: (
        "⟳ The agent was still busy — retrying...",
        "The agent was still busy with an earlier message.",
    ),
}
_GAVE_UP = {
    False: (
        "The connection to the agent was lost on every try, so there is no answer. Send your "
        "message again to retry, or start a new chat."
    ),
    True: (
        "The agent was still busy with an earlier message on every try, so there is no answer. "
        "Send your message again to retry, or start a new chat."
    ),
}


@pytest.fixture
def phases(monkeypatch) -> list[dict]:
    """What the turn's phase was told of each time it was sent again."""
    told: list[dict] = []
    monkeypatch.setattr(chat_phase, "retrying", lambda _state, _session, **said: told.append(said))
    return told


@pytest.mark.asyncio
@pytest.mark.parametrize(("exc", "busy"), _LOSSES)
async def test_the_chat_says_so_each_time_a_message_is_sent_again(tmp_path, phases, exc, busy):
    """An agent that stayed busy, or whose client answered that its process exited, was sent the
    message again without a word: the chat stood still for as long as that took.

    Closest test: ``test_a_turn_lost_before_any_call_is_still_sent_again``, one loss of one kind,
    which asks only that some line says so."""
    state, acquire = _state(tmp_path, _lost(exc))
    acquire.side_effect = [
        (_client(_lost(exc)), True, False),
        (_client(_lost(exc)), True, False),
        (_client(_answers), True, False),
    ]
    session = _session(state)

    await _turn(state, session)

    line, why = _SENT_AGAIN[busy]
    assert _errors(session) == [line, line], session.messages
    assert phases == [
        {"attempt": 2, "of": 4, "reason": why},
        {"attempt": 3, "of": 4, "reason": why},
    ]
    assert _outcomes(state) == ["complete"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("exc", "busy"), _LOSSES)
async def test_a_message_that_never_gets_through_ends_saying_what_to_do(
    tmp_path, phases, exc, busy
):
    """And what it says to do works: the message sent again has every try of its own. The losses
    before it used to count on, so it had one, and was then said to be lost "on every try".

    Closest test: ``test_dashboard_chat.py::test_budget_exhaustion_says_no_try_got_through``, which
    sets the count by hand and ends there."""
    state, acquire = _state(tmp_path, _lost(exc))
    acquire.side_effect = [
        *((_client(_lost(exc)), True, False) for _ in range(6)),
        (_client(_answers), True, False),
    ]
    session = _session(state)

    await _turn(state, session)

    assert acquire.await_count == 4, "sent once, and again three times"
    line, _ = _SENT_AGAIN[busy]
    gave_up = [line, line, line, _GAVE_UP[busy]]
    assert _errors(session) == gave_up, session.messages
    assert _outcomes(state) == ["error"]
    assert session._last_turn_errored is True

    await _turn(state, session)

    assert acquire.await_count == 7
    assert _errors(session) == [*gave_up, line, line], session.messages
    assert _outcomes(state) == ["error", "complete"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "last",
    [AcpProcessDied("agent exited"), _BUSY, "error: agent exited"],
    ids=["gone", "busy", "error-stop"],
)
async def test_a_message_has_the_same_tries_however_each_one_is_lost(tmp_path, phases, last):
    """🔴 Red before: an agent that was gone and one that was busy were counted apart, so a message
    that met both in turn was sent up to seven times, and its line said "2 of 4" twice.

    Closest test: ``test_a_message_that_never_gets_through_ends_saying_what_to_do``, whose tries are
    all lost the same way."""

    async def ends_in_an_error():
        yield AgentEvent(kind=EVENT_COMPLETE, stop_reason="error: agent exited")

    gone, busy = _lost(AcpProcessDied("agent exited")), _lost(_BUSY)
    ending = ends_in_an_error if isinstance(last, str) else _lost(last)
    state, acquire = _state(tmp_path, gone)
    acquire.side_effect = [
        *((_client(lost), True, False) for lost in (gone, busy, gone, ending)),
        *((_client(_answers), True, False) for _ in range(3)),
    ]
    session = _session(state)

    await _turn(state, session)

    assert acquire.await_count == 4, "sent once, and again three times"
    assert [p["attempt"] for p in phases] == [2, 3, 4]
    assert "on every try" in _errors(session)[-1], session.messages
    assert _outcomes(state) == ["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "lost",
    [
        pytest.param(AcpProcessDied("agent exited"), id="process-died"),
        pytest.param(AcpError("ACP process exited unexpectedly"), id="process-exited"),
        pytest.param(_BUSY, id="busy"),
        pytest.param("error: agent exited", id="error-stop"),
    ],
)
async def test_a_message_you_stopped_is_not_sent_again(tmp_path, phases, lost):
    """A Stop can end the agent, and only one of the ways that is noticed looked for the Stop: by
    the others, the message somebody had just stopped was sent again.

    Closest test: ``test_chat_turn_outcome.py::
    test_a_stop_in_progress_when_the_turn_ends_makes_it_stopped_not_failed``, whose agent is not
    lost, so nothing would send its message again."""

    async def stopped():
        session._stop_asked = True
        if isinstance(lost, Exception):
            raise lost
        yield AgentEvent(kind=EVENT_COMPLETE, stop_reason=lost)

    state, acquire = _state(tmp_path, stopped)
    session = _session(state)

    await _turn(state, session)

    assert acquire.await_count == 1, "a message somebody stopped was sent again"
    assert session.queue_depth == 0
    assert _errors(session) == [] and phases == [], session.messages
    assert _outcomes(state) == ["stopped"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failed",
    [AcpError("Internal error"), RuntimeError("the stream broke")],
    ids=["the agent's own error", "any other"],
)
async def test_a_turn_you_stopped_shows_no_error_beside_the_stop(tmp_path, failed):
    """🔴 Red before: a Stop can make the runtime fail in some other way than being gone. The chat
    then said that it was stopped, and beside it an error nobody could do anything about.

    Closest test: ``test_a_message_you_stopped_is_not_sent_again``, whose agent is lost."""

    async def stopped():
        yield AgentEvent(kind=EVENT_TEXT_CHUNK, text="The first half.")
        session._stop_asked = True
        raise failed

    state, _ = _state(tmp_path, stopped)
    session = _session(state)

    await _turn(state, session)

    assert _errors(session) == [], session.messages
    assert [m["content"] for m in session.messages if m["role"] == "assistant"] == [
        "The first half."
    ]
    assert _outcomes(state) == ["stopped"]
    state.sessions.record_failure.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("exc", "busy"), _LOSSES)
async def test_a_new_message_has_every_try_of_its_own(tmp_path, phases, exc, busy):
    """🔴 Red before: the message before it was lost twice and then stopped, and this one was given
    up on after one more try, as lost "on every try".

    Closest test: ``test_a_message_that_never_gets_through_ends_saying_what_to_do``, whose first
    message used up its tries and said so, which has the count start again."""

    async def stopped():
        session._stop_asked = True
        raise exc
        yield  # an async generator that is stopped before its first event

    state, acquire = _state(tmp_path, stopped)
    lost = [(_client(_lost(exc)), True, False) for _ in range(5)]
    acquire.side_effect = [
        *lost[:2],
        (_client(stopped), True, False),
        *lost[2:],
        (_client(_answers), True, False),
    ]
    session = _session(state)

    await _turn(state, session)
    assert _outcomes(state) == ["stopped"], session.messages
    await _turn(state, session)

    line, _ = _SENT_AGAIN[busy]
    assert _errors(session) == [line] * 5, session.messages
    assert _outcomes(state) == ["stopped", "complete"]


@pytest.mark.asyncio
async def test_a_turn_that_ends_naming_the_lost_agent_keeps_its_exit_code(tmp_path, phases):
    """It gives up in a branch of its own, so its count starts again there too.

    Closest test: ``test_a_message_that_never_gets_through_ends_saying_what_to_do``, whose agents
    are lost with no exit code to say."""

    async def ends_in_an_error():
        yield AgentEvent(kind=EVENT_COMPLETE, stop_reason="error: agent exited")

    def client() -> AsyncMock:
        lost = _client(ends_in_an_error)
        lost.exit_code = 137
        return lost

    state, acquire = _state(tmp_path, ends_in_an_error)
    acquire.side_effect = [(client(), True, False) for _ in range(5)]
    session = _session(state)

    await _turn(state, session)

    line = "⟳ Connection lost (exit 137) — retrying..."
    gave_up = (
        "The connection to the agent was lost on every try (exit 137), so there is no answer. "
        "Send your message again to retry, or start a new chat."
    )
    assert _errors(session) == [line, line, line, gave_up], session.messages
    assert session._acp_pipe_death_retries == 0


@pytest.mark.asyncio
async def test_an_agent_still_answering_another_message_is_said_to_be_busy():
    """Closest test: ``test_the_chat_says_so_each_time_a_message_is_sent_again``, whose busy agent
    is one the runner gave up waiting for; this one says so itself, in an error of its own."""
    turn = MagicMock(_prompt_depth=0, _RESENDS=3, _turn_agent="Codex", assistant_text="")
    turn._steps_made.return_value = 0
    turn.session._prompt_busy_retries = 0
    turn.session._acp_pipe_death_retries = 0
    turn.session._stop_asked = False

    await turn_settle.on_acp_error(turn, AcpError("a prompt is already in progress"))

    turn._send_again.assert_called_once_with()
    turn.session.append.assert_called_once_with(
        "error", "⟳ Codex was still busy — retrying...", "msg msg-err"
    )
    turn._say_resent.assert_called_once_with(1, busy=True)


def test_a_turn_nobody_typed_is_retried_from_the_chat():
    """An automation's turn has no message of the person's to send again.

    Closest test: ``test_a_message_that_never_gets_through_ends_saying_what_to_do``, whose message
    a person typed."""
    assert turn_endings.lost_on_every_try_notice("Codex", asked_by_person=False) == (
        "The connection to Codex was lost on every try, so there is no answer. Retry it from the "
        "chat, or start a new chat."
    )
