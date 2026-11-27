"""An account's connection runs while a capability that needs it is on, with no switch (#3843).

A ``connection`` provider is an account's shared runtime (its socket, receiver or poller), so a
channel app's trigger keeps listening with its chat off. It has no switch of its own: the switch
routes refuse it, and install writes none for it. It starts before the first capability that
needs it is built, and stops after the last one is torn down. One that fails to start leaves the
capabilities that need it blocked, naming it. Its health is the account's (``sdk.health``).
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_each_capability_has_its_own_switch import (  # noqa: F401 - the fixture
    APP,
    _gateway,
    _install,
    _provider,
    _row,
    _switches,
    built,
)

from personalclaw.apps.manifest import AppManifest

pytestmark = pytest.mark.security

SOCKET = _provider("connection", "socket", "Keep the mail connection open")
INBOX = _provider("inbox", "inbox", "Mail in your Inbox", startsOn=False, needs=["socket"])
SEARCH = _provider("search", "search", "Search your mail", startsOn=False, needs=["socket"])
SYNC = _provider("sync", "sync", "Keep folders in step", startsOn=False)
PROVIDERS = [SOCKET, INBOX, SEARCH, SYNC]


@pytest.fixture
def wired(built, monkeypatch):  # noqa: F811
    """The recorder builds the connection too, so the log shows when it starts and stops."""
    from personalclaw.providers import registry as registry_module

    registry_module.get_provider_registry().register_type_handler(  # type: ignore[arg-type]
        "connection", built
    )
    return built


def _status(capability: str) -> tuple[str, str]:
    from personalclaw.apps.capability_switches import status_of

    status = status_of(APP, capability)
    return status.state, status.reason


async def _switch(client: TestClient, capability: str, to: str) -> int:
    return (await client.post(f"/api/apps/{APP}/capabilities/{capability}/{to}")).status


def test_install_writes_no_switch_for_a_connection_and_starts_nothing(tmp_path, wired) -> None:
    _install(tmp_path, PROVIDERS)
    assert "socket" not in _switches(), "a connection has no switch"
    assert f"+{APP}/socket" not in wired.log, "nothing needs it yet"
    assert _status("socket") == ("off", "It runs while a capability that needs it is on.")


@pytest.mark.asyncio
async def test_the_switch_routes_refuse_a_connection(tmp_path, wired) -> None:
    _install(tmp_path, PROVIDERS)
    async with TestClient(TestServer(_gateway())) as client:
        for to in ("on", "off"):
            resp = await client.post(f"/api/apps/{APP}/capabilities/socket/{to}")
            assert resp.status == 409, await resp.text()
            assert "runs while a capability that needs it is on" in await resp.text()
    assert "socket" not in _switches()


@pytest.mark.asyncio
async def test_it_starts_before_the_first_that_needs_it_and_stops_after_the_last(
    tmp_path, wired
) -> None:
    _install(tmp_path, PROVIDERS)
    wired.log.clear()
    async with TestClient(TestServer(_gateway())) as client:
        assert await _switch(client, "inbox", "on") == 200
        assert wired.log == [f"+{APP}/socket", f"+{APP}/inbox"], "the connection first"
        assert _status("socket") == ("running", "")
        assert await _switch(client, "search", "on") == 200
        assert wired.log[2:] == [f"+{APP}/search"], "one connection, shared"
        assert await _switch(client, "inbox", "off") == 200
        assert wired.log[3:] == [f"-{APP}/inbox"], "search still needs it"
        assert await _switch(client, "search", "off") == 200
        assert wired.log[4:] == [f"-{APP}/search", f"-{APP}/socket"], "the last one out stops it"
    assert _status("socket") == ("off", "It runs while a capability that needs it is on.")


@pytest.mark.asyncio
async def test_a_connection_that_fails_to_start_blocks_what_needs_it(tmp_path, wired) -> None:
    wired.fail["socket"] = "the mail server refused the password"
    _install(tmp_path, PROVIDERS)
    async with TestClient(TestServer(_gateway())) as client:
        assert await _switch(client, "inbox", "on") == 200
    assert _status("socket") == ("failed", "the mail server refused the password")
    assert _status("inbox") == (
        "blocked",
        "It needs Keep the mail connection open, which is not running.",
    )


@pytest.mark.asyncio
async def test_the_apps_row_shows_the_connection_and_never_as_a_switch(tmp_path, wired) -> None:
    _install(tmp_path, PROVIDERS)
    async with TestClient(TestServer(_gateway())) as client:
        assert await _switch(client, "inbox", "on") == 200
        row = _row(await (await client.get("/api/apps")).json())
    socket = next(c for c in row["capabilities"] if c["id"] == "socket")
    assert (socket["status"], socket["switch"]) == ("running", False)
    inbox = next(c for c in row["capabilities"] if c["id"] == "inbox")
    assert inbox["switch"] is True


def test_a_connection_needs_nothing_and_only_a_connection_runs_unswitched() -> None:
    def errors(providers: list[dict[str, Any]]) -> list[str]:
        manifest = AppManifest.from_dict(
            {
                "name": APP,
                "version": "1.0.0",
                "displayName": "Mail Kit",
                "description": "A demo mail app.",
                "providers": providers,
            }
        )
        return [e for e in manifest.validate() if "connection" in e or "needs" in e]

    assert errors(PROVIDERS) == []
    looped = [
        _provider("connection", "socket", "Keep the mail connection open", needs=["sync"]),
        SYNC,
    ]
    assert any("a connection needs nothing" in e for e in errors(looped)), errors(looped)
