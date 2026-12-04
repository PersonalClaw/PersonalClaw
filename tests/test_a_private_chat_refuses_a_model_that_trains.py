"""An Incognito or Temporary chat refuses a model whose vendor may train on what is sent to it.

Its turn ends before anything is sent, saying why in words that name the chat's mode and the
model, with the error's code (``private_chat_model_trains``) and where it is fixed (Settings ›
Models), on the live frame and on the turn as it is read back. The route that sets a chat's model
refuses such a model for such a chat (``409 private_chat_model_trains``). An ordinary chat runs
on it: a model the owner picks is theirs to pick, and only a chat that keeps nothing refuses it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from training_facts_home import install

from personalclaw.http_errors import HTTP_ERROR_CODES
from personalclaw.llm.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK
from personalclaw.llm.events import AgentEvent

pytestmark = [pytest.mark.security, pytest.mark.deep]

CODE = "private_chat_model_trains"


class _Model:
    """The chat's model as its turn calls it: it answers, and counts each request it was sent."""

    supports_tools = False
    _model = "acme-large"

    def __init__(self, served_ref: str) -> None:
        self.served_ref = served_ref
        self.calls = 0

    async def complete(self, messages, *, tools=None, model=None, reasoning_effort=""):
        self.calls += 1
        yield AgentEvent(kind=EVENT_TEXT_CHUNK, text="Here is the plan.")
        yield AgentEvent(kind=EVENT_COMPLETE)

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        return "acked"


@pytest.fixture
def refs(tmp_path, monkeypatch):
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("personalclaw.config.config_dir", lambda: tmp_path)
    return install(monkeypatch)[1]


async def _state(tmp_path: Path, served_ref: str):
    """A dashboard whose chats run on a native runtime over a model sending to *served_ref*."""
    from personalclaw.agents.native.runtime import NativeAgentRuntime
    from personalclaw.agents.provider import AgentRuntimeDefinition
    from personalclaw.context import ContextBuilder
    from personalclaw.dashboard.state import DashboardState
    from personalclaw.history import ConversationLog
    from personalclaw.memory import MemoryStore
    from personalclaw.skills import SkillsLoader

    model = _Model(served_ref)
    runtime = NativeAgentRuntime(
        definition=AgentRuntimeDefinition(
            name="PersonalClaw", provider="native", model=served_ref.partition(":")[2]
        ),
        model_provider=model,
        tool_providers=[],
    )
    await runtime.start()
    runtime.set_approval_policy("auto")
    sessions = MagicMock(count=0)
    sessions._sessions = {}
    sessions.get_pid = MagicMock(return_value=None)
    sessions.get_channel_link = MagicMock(return_value=(None, None))

    async def _get_or_create(key: str, **_kw: Any):
        runtime.set_session_key(key)
        return runtime, True, False

    sessions.get_or_create = AsyncMock(side_effect=_get_or_create)
    sessions.record_failure = AsyncMock()
    sessions.reset = AsyncMock()  # a model switch on an idle chat rebuilds its runtime
    log = ConversationLog(base_dir=tmp_path / "sessions")
    state = DashboardState(sessions=sessions, start_time=0.0, conversation_log=log)
    state.context_builder = ContextBuilder(
        memory=MemoryStore(workspace=tmp_path / "ws"),
        skills=SkillsLoader(skills_path=tmp_path / "skills", install_builtins=False),
        conversation_log=log,
    )
    state._hook_store = None
    state.broadcast_ws = MagicMock()
    state.push_sessions_update = MagicMock()
    return state, model


async def _send(state, name: str, mode: str, text: str):
    from personalclaw.dashboard.chat_runner import run_chat

    session = state.get_or_create_session(name, memory_mode=mode)
    session.append("user", text, "msg msg-u")
    with patch("personalclaw.dashboard.chat_runner.sel", MagicMock()):
        await run_chat(state, session, text)
    return session


def _errors(session) -> list[dict]:
    return [m for m in session.messages if m.get("role") == "error"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "label"), [("incognito", "Incognito"), ("temporary", "Temporary")]
)
async def test_a_private_turn_on_a_model_that_trains_ends_before_anything_is_sent(
    tmp_path, refs, mode, label
):
    state, model = await _state(tmp_path, refs.trains)

    session = await _send(state, "chat-4-1700000000", mode, "Plan my week.")

    assert model.calls == 0, "a private chat's message was sent to a model that may train on it"
    words = (
        f"This chat is {label}, and acme-large is offered on terms that let its vendor train on "
        "what you send. Pick another model for this chat."
    )
    errors = _errors(session)
    assert [m["content"] for m in errors] == [words]
    assert errors[0]["meta"]["error"] == {"code": CODE, "settings": "models"}
    frames = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0] == "chat_message"]
    assert {"role": "error", "content": words, "code": CODE, "settings": "models"}.items() <= (
        frames[-1].items()
    )


@pytest.mark.asyncio
async def test_the_refused_turn_reads_back_with_its_code(tmp_path, refs):
    from personalclaw.turn_rows import from_rows

    state, _model = await _state(tmp_path, refs.trains)
    session = await _send(state, "chat-5-1700000000", "incognito", "Plan my week.")

    answers = [
        m
        for m in from_rows(session.messages, session_key=session.key, home=None)
        if m.role == "assistant"
    ]
    assert answers and answers[-1].error is not None
    error = answers[-1].error
    assert (error.code, error.retryable, error.settings) == (CODE, False, "models")
    assert error.message.startswith("This chat is Incognito, and acme-large is offered")


@pytest.mark.asyncio
@pytest.mark.parametrize("served", ["not_declared", "vendor_says_no", "on_this_machine"])
async def test_a_private_turn_on_any_other_model_runs(tmp_path, refs, served):
    state, model = await _state(tmp_path, getattr(refs, served))

    session = await _send(state, "chat-6-1700000000", "incognito", "Plan my week.")

    assert model.calls == 1
    assert _errors(session) == []


@pytest.mark.asyncio
async def test_an_ordinary_chat_runs_on_a_model_that_trains(tmp_path, refs):
    state, model = await _state(tmp_path, refs.trains)

    session = await _send(state, "chat-7-1700000000", "persistent", "Plan my week.")

    assert model.calls == 1
    assert _errors(session) == []


# ── the route that sets a chat's model ──────────────────────────────────────────


async def _client(state) -> TestClient:
    from personalclaw.dashboard.chat_handlers import api_chat_session_model

    app = web.Application()
    app["state"] = state
    app.router.add_post("/api/chat/sessions/{session}/model", api_chat_session_model)
    return TestClient(TestServer(app))


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["incognito", "temporary"])
async def test_the_route_refuses_a_model_that_trains_for_a_private_chat(tmp_path, refs, mode):
    state, _model = await _state(tmp_path, refs.not_declared)
    session = state.get_or_create_session("chat-8-1700000000", memory_mode=mode)

    async with await _client(state) as client:
        for picked in (refs.trains, refs.trains.replace(":", "/", 1)):
            resp = await client.post(
                f"/api/chat/sessions/{session.key}/model", json={"model": picked}
            )
            body = await resp.json()
            assert resp.status == 409, body
            assert body["error"]["code"] == CODE
            assert body["error"]["message"] == HTTP_ERROR_CODES[CODE]
    assert session.model == ""


@pytest.mark.asyncio
async def test_the_route_takes_it_for_an_ordinary_chat_and_any_other_model_for_a_private_one(
    tmp_path, refs
):
    state, _model = await _state(tmp_path, refs.not_declared)
    ordinary = state.get_or_create_session("chat-9-1700000000", memory_mode="persistent")
    private = state.get_or_create_session("chat-10-1700000000", memory_mode="incognito")

    async with await _client(state) as client:
        resp = await client.post(
            f"/api/chat/sessions/{ordinary.key}/model", json={"model": refs.trains}
        )
        assert resp.status == 200
        resp = await client.post(
            f"/api/chat/sessions/{private.key}/model", json={"model": refs.not_declared}
        )
        assert resp.status == 200
    assert (ordinary.model, private.model) == (refs.trains, refs.not_declared)


def test_the_codes_meaning_names_neither_the_mode_nor_the_model():
    assert HTTP_ERROR_CODES[CODE] == (
        "This chat is private, and that model is offered on terms that let its vendor train on "
        "what you send. Pick another model for this chat."
    )
