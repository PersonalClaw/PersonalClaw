"""A capability switched on but not running has no action anything can call (#3843).

Its tools and its actions exist only while its build has run, so whatever calls one finds
nothing while it is ``failed``, ``blocked`` or waiting on its settings: an agent's tool surface
and ``POST /api/tools/invoke`` (both resolve over ``tool_providers.registry.tool_surface``), a
workflow's action step (``engine.dispatch_action``, through ``get_action_provider``), and its
scheduled jobs (``app_crons.start_job``, in test_a_capabilitys_schedules_follow_its_switch). Once
it runs again (its retry, its need switched on) each is back. These run the real tool and action
handlers, from the registry the gateway builds.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_each_capability_has_its_own_switch import APP, _gateway

from personalclaw.apps import app_manager, manager
from personalclaw.apps.capability_switches import status_of
from personalclaw.providers import registry as registry_module

pytestmark = [pytest.mark.security, pytest.mark.quick]

TOOL = "mailkit_count_unread"
ACTION = "mailkit-send"

_PROVIDER_PY = """
from pathlib import Path

from personalclaw.sdk.tool import ToolDefinition, ToolProvider, ToolResult

_FAIL = Path(__file__).with_name("fail")


def _maybe_fail(capability):
    if _FAIL.exists() and capability in _FAIL.read_text().split():
        raise RuntimeError("the mail server refused the password")


class Unread(ToolProvider):
    @property
    def name(self):
        return "mailkit-unread"

    @property
    def display_name(self):
        return "Mail Kit unread"

    async def list_tools(self):
        return [ToolDefinition(name="mailkit_count_unread", description="Count unread mail.")]

    async def invoke(self, tool_name, arguments):
        return ToolResult(success=True, output="3 unread")


class Send:
    name = "mailkit-send"
    display_name = "Mail Kit send"

    async def execute(self, config, ctx, timeout=30):
        from personalclaw.action_providers.base import ActionResult

        return ActionResult(
            success=True, stdout="sent", stderr="", exit_code=0, error="", duration_ms=1
        )


def create_tools(config):
    _maybe_fail("lookup")
    return Unread()


def create_send(config):
    _maybe_fail("send")
    return Send()


def create_inbox(config):
    return object()
"""


class _Inbox:
    """The inbox's handler: builds a stand-in, so a capability can need one that is off."""

    def create(self, ext: Any) -> Any:
        return object()

    def register(self, ext: Any, instance: Any) -> None:
        return None

    def deregister(self, ext: Any, instance: Any) -> None:
        return None


def _p(type_: str, id_: str, label: str, impl: str, **extra: Any) -> dict[str, Any]:
    return {"type": type_, "id": id_, "label": label, "implementation": impl} | extra


INBOX = _p("inbox", "inbox", "Mail in your Inbox", "provider:create_inbox", startsOn=False)
LOOKUP = _p("tool", "lookup", "Look up your mail", "provider:create_tools")
SEND = _p("action", "send", "Send mail", "provider:create_send")


@pytest.fixture
def kit(tmp_path, monkeypatch) -> Path:
    import personalclaw.config.loader as loader
    from personalclaw.action_providers import registry as actions

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(manager, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(registry_module, "_registry", None)
    registry_module.get_provider_registry().register_type_handler(  # type: ignore[arg-type]
        "inbox", _Inbox()
    )
    monkeypatch.setattr(actions, "_providers", dict(actions._providers))
    yield tmp_path
    registry_module.get_provider_registry().deregister(APP)


def _install(root: Path, providers: list[dict[str, Any]], *, fail: str = "", **fields: Any) -> None:
    d = root / "src" / APP
    d.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Mail Kit",
        "description": "A demo mail app.",
        "providers": providers,
    } | fields
    (d / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "provider.py").write_text(_PROVIDER_PY, encoding="utf-8")
    if fail:
        (d / "fail").write_text(fail, encoding="utf-8")
    res = app_manager.install(d, confirm=True)
    assert res.ok, res.error


def _clear_failure() -> None:
    (manager.app_dir(APP) / "fail").unlink(missing_ok=True)


async def _tool_resolves() -> bool:
    from personalclaw.tool_providers.registry import resolve, tool_surface

    return await resolve(tool_surface(None), TOOL) is not None


async def _invoke(client: TestClient) -> tuple[int, dict[str, Any]]:
    resp = await client.post("/api/tools/invoke", json={"tool": TOOL, "arguments": {}})
    return resp.status, await resp.json()


def _gateway_with_tools():
    from personalclaw.dashboard.handlers.tools import api_tool_invoke

    gw = _gateway()
    gw.router.add_post("/api/tools/invoke", api_tool_invoke)
    return gw


async def _step_runs() -> bool:
    """Whether a workflow's action step naming the app's action reaches it, through the
    registry's own lookup (no ``get_provider`` handed in)."""
    from personalclaw.workflows.bindings import BindingContext
    from personalclaw.workflows.engine import dispatch_action
    from personalclaw.workflows.models import InstanceState, Node

    node = Node.from_dict({"kind": "action", "id": "send", "config": {"provider": ACTION}})
    result = await dispatch_action(node, BindingContext(), run_id="run-send")
    return result.state == InstanceState.DONE


@pytest.mark.asyncio
async def test_a_failed_tool_capability_has_no_tool_to_call_until_it_is_retried(kit) -> None:
    _install(kit, [LOOKUP], fail="lookup")
    assert status_of(APP, "lookup").state == "failed"
    assert not await _tool_resolves(), "an agent's surface has no tool of a failed capability"
    async with TestClient(TestServer(_gateway_with_tools())) as client:
        status, body = await _invoke(client)
        assert status != 200 or body.get("ok") is False, body
        _clear_failure()
        retried = await client.post(f"/api/apps/{APP}/capabilities/lookup/retry")
        assert retried.status == 200, await retried.text()
        status, body = await _invoke(client)
    assert (status, body.get("ok")) == (200, True), body
    assert await _tool_resolves()


@pytest.mark.asyncio
async def test_a_blocked_tool_capability_has_no_tool_until_its_need_runs(kit) -> None:
    _install(kit, [INBOX, LOOKUP | {"needs": ["inbox"]}])
    assert status_of(APP, "lookup").state == "blocked"
    assert not await _tool_resolves()
    async with TestClient(TestServer(_gateway_with_tools())) as client:
        assert (await client.post(f"/api/apps/{APP}/capabilities/inbox/on")).status == 200
    assert status_of(APP, "lookup").state == "running"
    assert await _tool_resolves()


@pytest.mark.asyncio
async def test_a_tool_capability_waiting_on_its_settings_has_no_tool(kit) -> None:
    _install(
        kit,
        [LOOKUP | {"requiresAccountFields": ["server"]}],
        requiresCoreFeatures=["account-settings"],
        settings={"type": "object", "properties": {"server": {"type": "string"}}},
    )
    assert status_of(APP, "lookup").state == "needs_setup"
    assert not await _tool_resolves()


@pytest.mark.asyncio
async def test_a_failed_action_capability_has_no_action_a_workflow_step_reaches(kit) -> None:
    from personalclaw.action_providers.registry import (
        dispatchable_action_providers,
        get_action_provider,
    )

    _install(kit, [SEND], fail="send")
    assert status_of(APP, "send").state == "failed"
    assert get_action_provider(ACTION) is None
    assert ACTION not in dispatchable_action_providers()
    assert not await _step_runs(), "a workflow step naming it is refused"
    _clear_failure()
    async with TestClient(TestServer(_gateway())) as client:
        retried = await client.post(f"/api/apps/{APP}/capabilities/send/retry")
        assert retried.status == 200, await retried.text()
    assert get_action_provider(ACTION) is not None
    assert await _step_runs()


def test_a_blocked_action_capability_has_no_action(kit) -> None:
    from personalclaw.action_providers.registry import get_action_provider

    _install(kit, [INBOX, SEND | {"needs": ["inbox"]}])
    assert status_of(APP, "send").state == "blocked"
    assert get_action_provider(ACTION) is None
