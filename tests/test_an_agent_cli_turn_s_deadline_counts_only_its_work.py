"""An agent CLI's turn has two hours for its own work, not for waiting on you.

The turn's deadline ran through every ask: a permission request or a question the agent put to you
waited your approval window (two hours by default) on the same clock, so one unanswered ask ended
the whole turn on its deadline the moment the ask lapsed, instead of the agent hearing "declined"
and carrying on. Now the drain gives back the time it spends suspended at its own yield of one of
its asks, however that wait ends, up to one owner window in all, so a turn whose asks keep
waiting still ends. A cancel's grace is never paused.

Driven through ``AcpSession.stream_events`` on a fake monotonic clock that the test moves; the
queue, the agent's answers and the asks are the session harness's (no process).
"""

from __future__ import annotations

import asyncio
import inspect
import time
from types import SimpleNamespace

import pytest
from test_acp_session import _mk

from personalclaw.acp import client as acp_client
from personalclaw.acp import session as acp_session
from personalclaw.acp import transport
from personalclaw.acp.errors import AcpTimeoutError
from personalclaw.acp.types import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    JsonRpcMessage,
)

pytestmark = pytest.mark.deep


HOUR = 3600.0
WORK = 2 * HOUR
_real = time.monotonic


class _Clock:
    """The session's monotonic clock, moved by the test."""

    def __init__(self) -> None:
        self.offset = 0.0

    def monotonic(self) -> float:
        return _real() + self.offset


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(acp_session, "time", SimpleNamespace(monotonic=fake.monotonic))
    return fake


@pytest.fixture
def window(monkeypatch):
    """Sets the owner's window the turn reads when it starts."""

    def _set(secs: float) -> None:
        monkeypatch.setattr(acp_session, "_owner_window", lambda: secs, raising=False)

    _set(6 * HOUR)
    return _set


def _ask(rid: int) -> JsonRpcMessage:
    return JsonRpcMessage(
        id=rid,
        method="session/request_permission",
        params={
            "sessionId": "A",
            "toolCall": {"title": "Write", "toolCallId": f"t{rid}", "kind": "edit"},
            "options": [{"id": "ok", "label": "Allow", "kind": "allow_once"}],
        },
    )


def _said(text: str) -> JsonRpcMessage:
    return JsonRpcMessage(
        method="session/update",
        params={
            "sessionId": "A",
            "update": {"sessionUpdate": "agent_message_chunk", "content": {"text": text}},
        },
    )


def _end(s) -> None:
    """The agent answers its prompt: the turn is over."""
    rid, fut = s._test_sent_futs[-1]
    fut.set_result(JsonRpcMessage(id=rid, result={"stopReason": "end_turn"}))


async def _turn(s, on_event, *, limit: float = 10.0) -> list:
    """The turn's events, each handed to *on_event* as it comes (the consumer, which is where
    an ask waits on its owner)."""

    async def _run() -> list:
        seen = []
        async for event in s.stream_events("go"):
            seen.append(event)
            await on_event(event)
        return seen

    return await asyncio.wait_for(_run(), limit)


@pytest.mark.asyncio
async def test_an_ask_waited_on_for_hours_leaves_the_turn_its_work_time(clock, window):
    """🔴 On main the turn ended on its deadline the moment the 3-hour wait was over."""
    s, q, _sent, _c = _mk()
    q.put_nowait(_ask(55))

    async def _owner(event) -> None:
        if event.kind == EVENT_PERMISSION_REQUEST:
            clock.offset += 3 * HOUR
            await s.approve_tool(55)
            q.put_nowait(_said("carried on"))
        elif event.kind == EVENT_TEXT_CHUNK:
            _end(s)

    events = await _turn(s, _owner)
    assert [e.kind for e in events][-1] == EVENT_COMPLETE
    assert any(e.kind == EVENT_TEXT_CHUNK for e in events)


@pytest.mark.asyncio
async def test_a_question_waited_on_is_given_back_too(clock, window):
    """The agent's question to you (form elicitation) is answered while the drain waits at its
    yield, as a permission request is."""
    s, q, _sent, _c = _mk()

    async def _answer(_params) -> dict:
        clock.offset += 3 * HOUR
        q.put_nowait(_said("thanks"))
        return {"action": "accept", "content": {"answer": "yes"}}

    s._question_handler = _answer
    q.put_nowait(
        JsonRpcMessage(
            id=60,
            method="elicitation/create",
            params={"sessionId": "A", "message": "Which one?", "requestedSchema": {}},
        )
    )

    async def _on(event) -> None:
        if event.kind == EVENT_TEXT_CHUNK:
            _end(s)

    events = await _turn(s, _on)
    assert events[-1].kind == EVENT_COMPLETE


@pytest.mark.asyncio
async def test_work_past_the_budget_with_no_ask_still_ends_the_turn(clock, window):
    s, q, _sent, _c = _mk()
    q.put_nowait(_said("working"))

    async def _on(event) -> None:
        if event.kind == EVENT_TEXT_CHUNK:
            clock.offset += WORK + 1

    with pytest.raises(AcpTimeoutError):
        await _turn(s, _on)


@pytest.mark.asyncio
async def test_time_not_spent_at_an_ask_is_never_given_back(clock, window):
    """Only the drain's own yield of an ask counts: three hours spent on any other frame are the
    turn's work."""
    s, q, _sent, _c = _mk()
    q.put_nowait(_said("a long step"))

    async def _on(event) -> None:
        if event.kind == EVENT_TEXT_CHUNK:
            clock.offset += 3 * HOUR

    with pytest.raises(AcpTimeoutError):
        await _turn(s, _on)


@pytest.mark.asyncio
async def test_a_cancel_while_an_ask_is_open_still_ends_on_its_grace(clock, window):
    s, q, _sent, _c = _mk()
    q.put_nowait(_ask(55))

    async def _past_the_grace() -> None:
        await asyncio.sleep(0.3)
        clock.offset += acp_session._CANCEL_ACK_GRACE + 1

    async def _on(event) -> None:
        if event.kind == EVENT_PERMISSION_REQUEST:
            clock.offset += 3 * HOUR
            await s.cancel()
            asyncio.ensure_future(_past_the_grace())

    events = await _turn(s, _on)
    assert events[-1].kind == EVENT_COMPLETE and events[-1].stop_reason == "cancelled"
    assert s._drain_end == "unacked"


@pytest.mark.asyncio
async def test_asks_that_keep_waiting_give_back_one_window_at_most(clock, window):
    """The outer bound: a turn's wall clock is at most its work budget plus one owner window, so
    an agent whose every ask waits out the window cannot hold its chat without end."""
    window(HOUR)
    s, q, _sent, _c = _mk()
    q.put_nowait(_ask(55))
    q.put_nowait(_ask(56))
    after: list[str] = []

    async def _on(event) -> None:
        if event.kind == EVENT_PERMISSION_REQUEST:
            clock.offset += HOUR
            await s.approve_tool(event.request_id)
            if event.request_id == 56:
                q.put_nowait(_said("still here"))
        elif event.kind == EVENT_TEXT_CHUNK:
            after.append(event.text)
            # Two hours waited, one given back: an hour of work and a second past it.
            clock.offset += HOUR + 1

    with pytest.raises(AcpTimeoutError):
        await _turn(s, _on)
    assert after == ["still here"], "the turn ended before its window's worth of waiting"


def test_one_work_budget_for_both_turn_loops():
    """The one-session client and the concurrent session read one constant; each had its own."""
    for method in (
        acp_client.AcpClient.stream_events,
        acp_client.AcpClient.stream_command,
        acp_client.AcpClient.send_message,
        acp_session.AcpSession.stream_events,
        acp_session.AcpSession.stream_command,
    ):
        default = inspect.signature(method).parameters["timeout"].default
        assert default is transport.PROMPT_WORK_SECS, method.__qualname__
    assert transport.PROMPT_WORK_SECS == WORK
    for module in (acp_client, acp_session):
        assert not hasattr(module, "_DEFAULT_PROMPT_TIMEOUT"), module.__name__
