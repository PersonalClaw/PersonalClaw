"""Bring in helpers: a chat's switch for the helpers its agent starts on its own.

The owner's gear at the composer's right edge holds "Bring in helpers" (the owner's pick A,
2026-11-27), on unless she turns it off. Off, the chat's agent may not start a helper on its own:
its ``subagent_run`` is refused at the gateway's two doors a helper starts by, ``POST /api/spawn``
for one task and ``POST /api/workflows/batches`` for a batch, with a sentence the agent can act on,
and nothing starts. A helper the agent already started starts none either: its own start is judged
by the chat at the top of its work. A helper running when she turns it off finishes; nothing is
stopped. A helper she starts herself is hers, and the switch never stops it. Another chat's switch
says nothing about this one's. The switch is the chat's: set by ``PATCH
/api/chat/sessions/{session}/helpers``, carried in its detail, and kept on its meta line, only
while off, so a restart keeps it.

Each start is made the way its caller makes it, against the gateway's real sign-in and routes on a
live server: the tool server an agent CLI runs (``personalclaw mcp-core``'s dispatch, its chat
named in its environment), the built-in agent's tool in the gateway, and her own request.
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw import mcp_core
from personalclaw.dashboard import session_store, token_auth
from personalclaw.dashboard.server import INTERNAL_ROUTES, MIXED_INTERNAL_ROUTES
from personalclaw.http_errors import HTTP_ERROR_CODES
from personalclaw.subagent import SubagentInfo

pytestmark = pytest.mark.deep


SECRET = "the-internal-credential-for-these-tests"
PORT = 10000

#: Two of her chats.
A, B = "chat-1-1700000001", "chat-2-1700000002"
KEY = {name: f"dashboard:{name}" for name in (A, B)}
TASK = "Read the boiler manual's service section"
#: What the agent is told when the switch is off.
OFF = "Bring in helpers is off for this chat, so no helper was started."
#: A batch the compiler takes: each task with its objective, its output and its boundary.
BATCH = [
    {
        "task": f"read the {what} bills from this month's mail",
        "objective": f"list the {what} bills due this month",
        "output_format": "a markdown list of bills with their due dates",
        "boundary": "do not change any file",
    }
    for what in ("water", "power")
]


#: A helper chat A's agent started, still at work.
RUNNING = "a2b0e000"


class _Helpers:
    """The gateway's helpers, as far as a start goes: each start it was asked for, by the session it
    was started for, the helpers it holds (the walk to a helper's chat reads them), and each stop.
    """

    max_concurrent = 4

    def __init__(self) -> None:
        self.started: list[str] = []
        self.stopped: list[str] = []
        self._agents = {
            RUNNING: SubagentInfo(
                id=RUNNING,
                task="Check when the boiler was last serviced",
                parent_session_key=KEY[A],
            ),
        }

    def get(self, agent_id: str) -> SubagentInfo | None:
        return self._agents.get(agent_id)

    def spawn(self, task: str, *, parent_session_key: str = "", **_: Any) -> SubagentInfo:
        self.started.append(parent_session_key)
        return SubagentInfo(
            id=f"a{len(self.started):07x}", task=task, parent_session_key=parent_session_key
        )

    def kill(self, agent_id: str) -> bool:
        self.stopped.append(agent_id)
        return True


@pytest_asyncio.fixture
async def gateway(tmp_path, monkeypatch):
    """The gateway's sign-in and its helper doors on a live server, her two chats, and an agent
    CLI's tool server pointed at it."""
    import personalclaw.config.loader as loader
    from personalclaw.dashboard import chat
    from personalclaw.dashboard.chat_handlers import api_chat_session_model_reach
    from personalclaw.dashboard.handlers.messaging import api_spawn
    from personalclaw.dashboard.state import DashboardState
    from personalclaw.history import ConversationLog
    from personalclaw.workflows.handlers import api_batch_start

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(session_store, "config_dir", lambda: tmp_path, raising=False)
    monkeypatch.setattr("personalclaw.workflows.store.config_dir", lambda: tmp_path)
    monkeypatch.delenv("PERSONALCLAW_BYPASS_LOCAL_NETWORKS", raising=False)
    monkeypatch.delenv("PERSONALCLAW_SESSION_KEY", raising=False)
    monkeypatch.setattr(mcp_core, "_SESSION_MODES", {})
    token_auth.use_ephemeral_secret(b"bring-in-helpers-gates-an-agents-own")
    token_auth.revoke_all_sessions()
    # A batch the door lets through is started no further than here: what reached it is the row.
    batches = AsyncMock(return_value={"ok": True, "status": "started", "run_id": "run-1"})
    monkeypatch.setattr("personalclaw.workflows.batch_start.start", batches)

    helpers = _Helpers()
    state = DashboardState(
        sessions=MagicMock(count=0),
        start_time=0.0,
        subagents=helpers,
        conversation_log=ConversationLog(base_dir=tmp_path / "history"),
    )
    state.push_sessions_update = MagicMock()
    for name in (A, B):
        state.get_or_create_session(name)

    @web.middleware
    async def her_own(request: web.Request, handler):
        # Her signed-in page: what the auth middleware admits with a user.
        request["user"] = {"name": "you"}
        return await handler(request)

    def routes(app: web.Application) -> web.Application:
        app["state"] = state
        app.router.add_get("/api/chat/sessions/model-reach", api_chat_session_model_reach)
        app.router.add_get("/api/chat/sessions/{session}", chat.api_chat_session_detail)
        # Before the switch there was no route to set it (red-first runs this on that tree).
        if hasattr(chat, "api_chat_session_helpers"):
            app.router.add_patch(
                "/api/chat/sessions/{session}/helpers", chat.api_chat_session_helpers
            )
        app.router.add_post("/api/spawn", api_spawn)
        app.router.add_post("/api/workflows/batches", api_batch_start)
        return app

    agents = TestClient(
        TestServer(
            routes(
                web.Application(
                    middlewares=[
                        token_auth.token_auth_middleware(
                            port=PORT,
                            internal_routes=INTERNAL_ROUTES,
                            mixed_internal_routes=MIXED_INTERNAL_ROUTES,
                            internal_secret=SECRET,
                        ),
                    ]
                )
            )
        )
    )
    hers = TestClient(TestServer(routes(web.Application(middlewares=[her_own]))))
    await agents.start_server()
    await hers.start_server()
    monkeypatch.setattr(mcp_core, "_api_base", lambda: str(agents.make_url("")).rstrip("/"))
    monkeypatch.setattr(mcp_core, "_internal_secret", lambda: SECRET)
    try:
        yield _Gateway(state, helpers, batches, hers, agents)
    finally:
        await agents.close()
        await hers.close()
        token_auth.revoke_all_sessions()
        token_auth.use_persistent_secret()


class _Gateway:
    def __init__(
        self,
        state: Any,
        helpers: _Helpers,
        batches: AsyncMock,
        hers: TestClient,
        agents: TestClient,
    ) -> None:
        self.state = state
        self.helpers = helpers
        self.batches = batches
        self.hers = hers
        self.agents = agents

    async def switch(self, name: str, on: Any) -> tuple[int, Any]:
        """Her pick in the chat's gear."""
        resp = await self.hers.patch(f"/api/chat/sessions/{name}/helpers", json={"helpers": on})
        return resp.status, await resp.json()

    async def tool(self, path: str, name: str, args: dict[str, Any], *, session: str = "") -> str:
        """*name*'s agent calls ``subagent_run``, the way *path* calls it: as the chat's own, or as
        the helper *session* names."""
        key = session or KEY[name]
        if path == "native":
            # The built-in agent's tool, in the gateway: the runtime binds the chat's session.
            from personalclaw.tool_providers.registry import create_subagents_provider

            token = mcp_core.set_current_session_key(key)
            try:
                result = await create_subagents_provider().invoke("subagent_run", args)
            finally:
                mcp_core.reset_current_session_key(token)
            return result.output if result.success else f"Error: {result.error}"
        # The tool server an agent CLI runs for the chat, which names it in its environment.
        with patch.dict(os.environ, {"PERSONALCLAW_SESSION_KEY": key}):
            return str(await asyncio.to_thread(mcp_core._call_as_its_session, "subagent_run", args))


PATHS = ["cli", "native"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_off_an_agents_own_helper_is_refused_and_nothing_starts(gateway, path):
    assert await gateway.switch(A, False) == (200, {"ok": True, "helpers": False})
    said = await gateway.tool(path, A, {"task": TASK})
    assert OFF in said, said
    assert gateway.helpers.started == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_off_an_agents_own_batch_is_refused_before_anything_is_saved(gateway, path):
    await gateway.switch(A, False)
    said = await gateway.tool(path, A, {"tasks": BATCH})
    assert OFF in said, said
    gateway.batches.assert_not_awaited()
    assert gateway.helpers.started == []


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("args", [{"task": TASK}, {"tasks": BATCH}], ids=["one", "batch"])
async def test_off_a_running_helper_starts_none_either(gateway, path, args):
    await gateway.switch(A, False)
    said = await gateway.tool(path, A, args, session=f"subagent:{RUNNING}")
    assert OFF in said, said
    assert gateway.helpers.started == []
    gateway.batches.assert_not_awaited()


@pytest.mark.asyncio
async def test_on_a_running_helper_brings_in_its_own(gateway):
    said = await gateway.tool("cli", A, {"task": TASK}, session=f"subagent:{RUNNING}")
    assert OFF not in said, said
    assert gateway.helpers.started == [f"subagent:{RUNNING}"]


@pytest.mark.asyncio
async def test_turning_it_off_stops_no_helper_that_is_running(gateway):
    await gateway.switch(A, False)
    assert gateway.helpers.stopped == []
    assert gateway.helpers.get(RUNNING).done is False


@pytest.mark.asyncio
@pytest.mark.parametrize("path", PATHS)
async def test_on_by_default_the_agent_brings_in_its_helper(gateway, path):
    said = await gateway.tool(path, A, {"task": TASK})
    assert OFF not in said, said
    assert gateway.helpers.started == [KEY[A]]


@pytest.mark.asyncio
async def test_on_again_the_batch_reaches_its_start(gateway):
    await gateway.switch(A, False)
    await gateway.switch(A, True)
    said = await gateway.tool("cli", A, {"tasks": BATCH})
    assert OFF not in said, said
    gateway.batches.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_body_that_names_another_chat_carries_no_start_past_the_switch(gateway):
    # The agent of chat A, whose switch is off, asks at the spawn door for a helper of chat B, whose
    # switch is on: the work its credential proves is A's, and A's switch refuses it.
    await gateway.switch(A, False)
    resp = await gateway.agents.post(
        "/api/spawn",
        json={"task": TASK, "parent_session": KEY[B]},
        headers={"X-Internal-Secret": SECRET, "X-Session-Key": KEY[A]},
    )
    assert resp.status == 403, await resp.text()
    assert (await resp.json())["error"]["code"] == "helpers_off"
    assert gateway.helpers.started == []


@pytest.mark.asyncio
async def test_another_chats_switch_says_nothing_about_this_one(gateway):
    await gateway.switch(B, False)
    await gateway.tool("cli", A, {"task": TASK})
    assert gateway.helpers.started == [KEY[A]]


@pytest.mark.asyncio
async def test_a_helper_she_starts_herself_is_never_stopped_by_it(gateway):
    await gateway.switch(A, False)
    resp = await gateway.hers.post("/api/spawn", json={"task": TASK, "parent_session": KEY[A]})
    assert resp.status == 200, await resp.text()
    assert gateway.helpers.started == [KEY[A]]
    resp = await gateway.hers.post("/api/workflows/batches", json={"name": "her-batch", "root": {}})
    assert resp.status == 202, await resp.text()
    gateway.batches.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["false", 0, None, "off"])
async def test_the_switch_takes_a_boolean_and_nothing_else(gateway, value):
    await gateway.switch(A, False)
    status, body = await gateway.switch(A, value)
    assert status == 400
    assert body["error"]["code"] == "bad_request"
    assert gateway.state.get_session(A).helpers is False, "a refused pick keeps what the chat holds"


@pytest.mark.asyncio
async def test_a_chat_that_does_not_exist_is_not_found(gateway):
    status, body = await gateway.switch("chat-9-1700000009", False)
    assert status == 404
    assert body["error"]["code"] == "not_found"


def test_its_refusal_has_a_named_code():
    assert "helpers_off" in HTTP_ERROR_CODES


@pytest.mark.asyncio
async def test_the_chats_detail_says_it(gateway):
    async def said() -> Any:
        resp = await gateway.hers.get(f"/api/chat/sessions/{A}")
        assert resp.status == 200, await resp.text()
        return (await resp.json()).get("helpers")

    assert await said() is True
    await gateway.switch(A, False)
    assert await said() is False


# ── the chat keeps it ────────────────────────────────────────────────────────────────────────


def _a_turn(state: Any, name: str) -> None:
    """*name* with a turn kept on disk, as a chat she has talked in is."""
    from personalclaw.dashboard.chat_persistence import save_session_to_history

    session = state.get_session(name)
    session.messages = [{"role": "user", "content": "hi", "ts": "2026-11-28T09:00:00+00:00"}]
    save_session_to_history(state, session)


def _kept_line(state: Any, name: str) -> dict[str, Any]:
    """The meta line on disk for *name*."""
    from personalclaw.dashboard.chat_utils import persisted_history_key

    path = state.conversation_log._path(persisted_history_key(state.conversation_log, name))
    return json.loads(path.read_text(encoding="utf-8").splitlines()[0])


@pytest.mark.asyncio
async def test_off_is_kept_on_its_meta_line_at_once_and_on_writes_no_key(gateway):
    _a_turn(gateway.state, A)
    assert "helpers" not in _kept_line(gateway.state, A), "on is every chat's default: no key"
    await gateway.switch(A, False)
    assert _kept_line(gateway.state, A)["helpers"] is False, "written at once, not at the next turn"
    await gateway.switch(A, True)
    assert "helpers" not in _kept_line(gateway.state, A)


@pytest.mark.asyncio
async def test_a_restart_keeps_it_off(gateway):
    from personalclaw.dashboard.chat_persistence import resolve_session

    _a_turn(gateway.state, A)
    await gateway.switch(A, False)
    gateway.state._sessions.pop(A)
    assert resolve_session(gateway.state, A).helpers is False
