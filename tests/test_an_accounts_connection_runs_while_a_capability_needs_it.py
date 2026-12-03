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
    _bundle,
    _gateway,
    _install,
    _provider,
    _row,
    _running,
    _switches,
    built,
)

from personalclaw.apps import app_manager, manager
from personalclaw.apps.manifest import AppManifest
from personalclaw.providers import registry as registry_module

pytestmark = [pytest.mark.security, pytest.mark.quick]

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


@pytest.mark.asyncio
async def test_switched_on_again_once_its_connection_can_start_it_is_built_once(
    tmp_path, wired
) -> None:
    """Building what waited for the connection builds the capability being switched on too: it
    is built once, not over itself."""
    wired.fail["socket"] = "the mail server refused the password"
    _install(tmp_path, PROVIDERS)
    async with TestClient(TestServer(_gateway())) as client:
        assert await _switch(client, "inbox", "on") == 200
        assert _status("inbox")[0] == "blocked"
        del wired.fail["socket"]
        wired.log.clear()
        assert await _switch(client, "inbox", "on") == 200
    assert wired.log == [f"+{APP}/socket", f"+{APP}/inbox"], wired.log
    assert _status("inbox") == ("running", "")


def test_an_apps_enable_builds_what_needs_a_connection_once_whatever_its_order(
    tmp_path, wired
) -> None:
    """With what needs the connection declared before it, enabling the whole app (a settings
    save's retry) starts the connection for the first, which builds every one waiting: each once."""
    wired.fail["socket"] = "the mail server refused the password"
    first = _provider("inbox", "inbox", "Mail in your Inbox", needs=["socket"])
    second = _provider("search", "search", "Search your mail", needs=["socket"])
    _install(tmp_path, [first, second, SOCKET])
    assert _status("inbox")[0] == "blocked" and _status("search")[0] == "blocked"
    del wired.fail["socket"]
    wired.log.clear()
    assert registry_module.get_provider_registry().enable(APP)
    assert sorted(wired.log) == sorted([f"+{APP}/socket", f"+{APP}/inbox", f"+{APP}/search"])
    assert wired.log[0] == f"+{APP}/socket", "the connection first"


_CONNECTION_PY = """from pathlib import Path

_LOG = Path(__file__).with_name("connection.log")


class _Socket:
    def stop(self):
        with _LOG.open("a", encoding="utf-8") as fh:
            fh.write("stop\\n")


def start(config):
    with _LOG.open("a", encoding="utf-8") as fh:
        fh.write("start\\n")
    return _Socket()
"""


@pytest.mark.asyncio
async def test_the_connection_handler_starts_its_runtime_and_stops_it_after_the_last(
    tmp_path, built, monkeypatch  # noqa: F811
) -> None:
    """The real handler, from the registry the gateway builds: the connection's factory starts
    its runtime for the first capability that needs it, and its ``stop()`` runs after the last
    one is switched off."""
    monkeypatch.setattr(registry_module, "_registry", None)
    registry_module.get_provider_registry().register_type_handler(  # type: ignore[arg-type]
        "inbox", built
    )
    socket = _provider("connection", "socket", "Keep the mail connection open")
    socket["implementation"] = "connection:start"
    bundle = _bundle(tmp_path, "1.0.0", [socket, INBOX])
    (bundle / "connection.py").write_text(_CONNECTION_PY, encoding="utf-8")
    res = app_manager.install(bundle, confirm=True)
    assert res.ok, res.error
    log = manager.app_dir(APP) / "connection.log"
    assert not log.exists(), "nothing needs it yet"
    async with TestClient(TestServer(_gateway())) as client:
        assert await _switch(client, "inbox", "on") == 200
        assert log.read_text(encoding="utf-8").split() == ["start"]
        assert _status("socket") == ("running", "")
        assert await _switch(client, "inbox", "off") == 200
    assert log.read_text(encoding="utf-8").split() == ["start", "stop"]
    assert _running()["socket"] is False


def test_an_update_that_adds_a_connection_writes_no_switch_for_it(tmp_path, wired) -> None:
    _install(tmp_path, [_provider("inbox", "inbox", "Mail in your Inbox")])
    res = app_manager.update(_bundle(tmp_path, "1.1.0", PROVIDERS), confirm=True)
    assert res.ok, res.error
    assert "socket" not in _switches(), "a connection has no switch, as at install"


def test_a_record_from_before_the_switches_writes_no_switch_for_a_connection(
    tmp_path, wired
) -> None:
    from personalclaw.apps.capability_switches import after_update

    _install(tmp_path, PROVIDERS)
    meta = manager._read_installed(APP)
    assert meta is not None
    meta.capabilities = None
    new = AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.1.0",
            "displayName": "Mail Kit",
            "description": "A demo mail app.",
            "providers": [*PROVIDERS, _provider("calendar", "diary", "Your calendar")],
        }
    )
    after_update(meta, None, new)  # the old manifest could not be read
    assert meta.capabilities is not None, "a calendar is written down off"
    assert "socket" not in meta.capabilities
    assert meta.capabilities["diary"] == {"on": False}


@pytest.mark.asyncio
async def test_a_switch_on_a_record_from_before_the_switches_writes_none_for_a_connection(
    tmp_path, wired
) -> None:
    """The first switch writes every capability's down, and a connection's is not among them."""
    _install(tmp_path, PROVIDERS)
    meta = manager._read_installed(APP)
    assert meta is not None
    meta.capabilities = None
    manager._write_installed(APP, meta)
    async with TestClient(TestServer(_gateway())) as client:
        assert await _switch(client, "inbox", "on") == 200
    assert "socket" not in _switches()
    assert _switches()["inbox"] == {"on": True}
