"""A turn holding a change to her memory she has not answered keeps nothing until she answers it.

Her chat's turn asks to save something to her memory and waits for her answer. Consolidation that
runs while it waits (a save of the chat and an ended session's pass, as a restart's flush and the
idle sweep make) must not read that turn: what it would keep is what she may still refuse. Once
she refuses, nothing of it is kept; once she approves, it is read as any of her turns is.

Driven as the chat drives it: the real chat runner on a native runtime whose scripted model calls
the memory tool, her answer through the approval registry, and the real consolidation over the
conversation log, with a scripted consolidation model that keeps every cue it is shown. Controls:
an ask that changes no memory, or that its card holds to be a read, holds no pass, and one that
ends unanswered (her Stop) lets the next pass run.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from test_memory_keeps_nothing_of_a_turn_someone_else_asked_for import (
    _CONVERSATION,
    _consolidate,
    _her_engine,
    _kept,
    _she_says,
)

from personalclaw import declined_calls
from personalclaw.approval_answer import YOU
from personalclaw.dashboard.chat_persistence import save_session_to_history
from personalclaw.dashboard.chat_runner import run_chat
from personalclaw.dashboard.chat_utils import persisted_history_key

pytestmark = [pytest.mark.security, pytest.mark.deep]

ASKED = "Never book seafood places for me, remember that."


async def _engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Her chat's engine, registered as the gateway's state, as the gateway registers its own."""
    state, _svc = await _her_engine(tmp_path, monkeypatch)
    monkeypatch.setattr("personalclaw.inbox_providers.native_source._dashboard_state", state)
    return state


async def _waiting(state: Any) -> tuple[Any, asyncio.Task, str]:
    """Her turn asks to save *ASKED* and waits for her answer: its session, its task, its ask."""
    session = state.get_or_create_session("diet-plans")
    session.append("user", ASKED, "msg msg-u")
    task = asyncio.create_task(asyncio.wait_for(run_chat(state, session, ASKED), timeout=20))
    while not session._approval_futures and not task.done():
        await asyncio.sleep(0.005)
    if not session._approval_futures:
        task.result()
        raise AssertionError(f"the chat never asked: {session.messages}")
    (request_id,) = list(session._approval_futures)
    return session, task, request_id


def _home(state: Any, tmp_path: Path) -> Any:
    return type("_Home", (), {"home": tmp_path, "state": state})()


def _shown(prompts: list[str]) -> str:
    return "".join(p.split(_CONVERSATION, 1)[1] for p in prompts if _CONVERSATION in p).lower()


@pytest.mark.asyncio
async def test_a_pass_while_she_has_not_answered_reads_nothing_of_that_turn(
    tmp_path, monkeypatch
) -> None:
    state = await _engine(tmp_path, monkeypatch)
    with patch("personalclaw.dashboard.chat_runner.sel", MagicMock()):
        session, task, request_id = await _waiting(state)
        save_session_to_history(state, session, force=True)  # a save while the turn waits
        key = persisted_history_key(state.conversation_log, session.key)
        during = await _consolidate(_home(state, tmp_path), key, monkeypatch)
        state.decide_session_approval(session, request_id, "rejected", by=YOU)
        await asyncio.wait_for(task, timeout=10)
    save_session_to_history(state, session, force=True)
    after = await _consolidate(_home(state, tmp_path), key, monkeypatch)
    assert "seafood" not in _shown(during), "the turn waiting on her answer reached the model"
    assert "seafood" not in _shown(after), "the turn she refused reached the model"
    assert "seafood" not in _kept(tmp_path), "what she refused to save was kept"


@pytest.mark.asyncio
async def test_once_she_approves_the_pass_reads_that_turn(tmp_path, monkeypatch) -> None:
    """The control: the pass that waited reads the turn once her answer lets it be kept."""
    state = await _engine(tmp_path, monkeypatch)
    with patch("personalclaw.dashboard.chat_runner.sel", MagicMock()):
        session, task, request_id = await _waiting(state)
        save_session_to_history(state, session, force=True)
        key = persisted_history_key(state.conversation_log, session.key)
        during = await _consolidate(_home(state, tmp_path), key, monkeypatch)
        state.decide_session_approval(session, request_id, "approved", by=YOU)
        await asyncio.wait_for(task, timeout=10)
    save_session_to_history(state, session, force=True)
    after = await _consolidate(_home(state, tmp_path), key, monkeypatch)
    assert "seafood" not in _shown(during), "a pass read the turn while it waited"
    assert "seafood" in _shown(after), "the turn she approved is read as her turns are"


#: A turn of hers before the ask, which a pass that runs reads and keeps.
EARLIER = "I am vegetarian, plan every meal around that."


@pytest.mark.asyncio
async def test_the_pass_waits_and_after_her_deny_keeps_the_rest_and_nothing_of_the_change(
    tmp_path, monkeypatch
) -> None:
    state = await _engine(tmp_path, monkeypatch)
    await _she_says(state, EARLIER)
    with patch("personalclaw.dashboard.chat_runner.sel", MagicMock()):
        session, task, request_id = await _waiting(state)
        save_session_to_history(state, session, force=True)
        key = persisted_history_key(state.conversation_log, session.key)
        during = await _consolidate(_home(state, tmp_path), key, monkeypatch)
        state.decide_session_approval(session, request_id, "rejected", by=YOU)
        await asyncio.wait_for(task, timeout=10)
    save_session_to_history(state, session, force=True)
    after = await _consolidate(_home(state, tmp_path), key, monkeypatch)
    assert _shown(during) == "", "a pass read the conversation while her answer was awaited"
    assert "vegetarian" in _shown(after) and "vegetarian" in _kept(tmp_path), "the pass ran"
    assert "seafood" not in _shown(after) and "seafood" not in _kept(tmp_path)


@pytest.mark.asyncio
async def test_an_ask_that_ends_unanswered_lets_the_next_pass_run(tmp_path, monkeypatch) -> None:
    state = await _engine(tmp_path, monkeypatch)
    await _she_says(state, EARLIER)
    with patch("personalclaw.dashboard.chat_runner.sel", MagicMock()):
        session, task, _request_id = await _waiting(state)
        task.cancel()  # her Stop, the ask unanswered
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=10)
    save_session_to_history(state, session, force=True)
    key = persisted_history_key(state.conversation_log, session.key)
    after = await _consolidate(_home(state, tmp_path), key, monkeypatch)
    assert "vegetarian" in _shown(after), "an ask that ended unanswered held the pass"


def _open_chat(monkeypatch: pytest.MonkeyPatch, card: dict, title: str) -> str:
    """A chat held open whose last row is the approval card *card* for a call titled *title*."""
    row = {"role": "permission", "content": title, "cls": json.dumps(card)}
    chat = type("_Chat", (), {"messages": [{"role": "user", "content": "hi"}, row]})()
    state = type("_State", (), {"_sessions": {"diet-plans": chat}})()
    monkeypatch.setattr("personalclaw.inbox_providers.native_source._dashboard_state", state)
    return "dashboard:diet-plans"


SAVE = {"rule": "Never book seafood places."}


@pytest.mark.parametrize(
    ("card", "title", "waits"),
    [
        ({"resolved": False, "tool_input": SAVE}, "memory_remember", True),
        ({"resolved": True, "tool_input": SAVE}, "memory_remember", False),
        ({"resolved": False, "is_read_only": "1", "tool_input": SAVE}, "memory_remember", False),
        ({"resolved": False, "tool_input": {"command": "ls /tmp"}}, "bash", False),
    ],
    ids=["unanswered-memory-change", "answered", "held-to-be-a-read", "changes-no-memory"],
)
def test_only_an_unanswered_ask_to_change_her_memory_holds_a_pass(
    monkeypatch, card, title, waits
) -> None:
    key = _open_chat(monkeypatch, card, title)
    assert declined_calls.waits_on_her_memory_answer(key) is waits
