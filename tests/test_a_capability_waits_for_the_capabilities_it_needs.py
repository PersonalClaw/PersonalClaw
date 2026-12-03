"""A capability declares the capabilities it needs, and is blocked while one is not running (#3843).

A capability may name, in ``needs``, other capabilities of its app it cannot act without (a
channel app's trigger listens on its chat's connection). The manifest refuses a need that is not
one of the app's ids, the capability itself, or a cycle. A capability switched on whose need is not
running is not built: it is ``blocked``, naming the need, and the one reading of its state
(``capability_status``) says so on ``/api/apps``, in the app's summary line and in the switch
route's answer. Once the need runs, it is built; when the need stops, it is torn down first and is
blocked again. Switched off, it is off, not blocked. The owner's switches are the owner's: a need
is never switched on for them.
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
    _running,
    built,
)

from personalclaw.apps.manifest import AppManifest
from personalclaw.providers import registry as registry_module

pytestmark = [pytest.mark.security, pytest.mark.quick]

INBOX = _provider("inbox", "inbox", "Mail in your Inbox", startsOn=False)
SEARCH = _provider("search", "search", "Search your mail", needs=["inbox"])
SYNC = _provider("sync", "sync", "Keep folders in step", startsOn=False)

BLOCKED = "It needs Mail in your Inbox, which is not running."


def _manifest(providers: list[dict[str, Any]]) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Mail Kit",
            "description": "A demo mail app.",
            "providers": providers,
        }
    )


def test_a_need_must_be_another_of_the_apps_capabilities_and_never_a_cycle() -> None:
    def errors(providers: list[dict[str, Any]]) -> list[str]:
        return [e for e in _manifest(providers).validate() if "needs" in e]

    assert errors([INBOX, SEARCH, SYNC]) == []
    assert errors([INBOX, _provider("search", "search", "Search your mail", needs=["calendar"])])
    assert errors([_provider("search", "search", "Search your mail", needs=["search"])])
    looped = [
        _provider("inbox", "inbox", "Mail in your Inbox", needs=["sync"]),
        _provider("sync", "sync", "Keep folders in step", needs=["inbox"]),
    ]
    assert any("cycle" in e for e in errors(looped)), errors(looped)
    assert errors([_provider("search", "search", "Search your mail", needs="inbox")])


def _status(capability: str) -> tuple[str, str]:
    from personalclaw.apps.capability_switches import status_of

    status = status_of(APP, capability)
    return status.state, status.reason


def test_a_capability_whose_need_is_off_is_blocked_and_not_built(
    tmp_path, built  # noqa: F811
) -> None:
    _install(tmp_path, [INBOX, SEARCH, SYNC])
    assert _status("search") == ("blocked", BLOCKED)
    assert _running()["search"] is False
    assert f"+{APP}/search" not in built.log, "blocked: never built"


@pytest.mark.asyncio
async def test_the_need_switched_on_builds_it_and_switched_off_tears_it_down_first(
    tmp_path, built  # noqa: F811
) -> None:
    _install(tmp_path, [INBOX, SEARCH, SYNC])
    built.log.clear()
    async with TestClient(TestServer(_gateway())) as client:
        on = await client.post(f"/api/apps/{APP}/capabilities/inbox/on")
        assert on.status == 200, await on.text()
        assert built.log == [f"+{APP}/inbox", f"+{APP}/search"], "its need first, then it"
        assert _status("search") == ("running", "")

        off = await client.post(f"/api/apps/{APP}/capabilities/inbox/off")
        assert off.status == 200, await off.text()
        assert built.log[2:] == [f"-{APP}/search", f"-{APP}/inbox"], "it goes before its need"
        assert _status("search") == ("blocked", BLOCKED)
        assert _status("inbox") == ("off", "")


@pytest.mark.asyncio
async def test_a_blocked_capability_switched_off_is_off(tmp_path, built) -> None:  # noqa: F811
    _install(tmp_path, [INBOX, SEARCH, SYNC])
    async with TestClient(TestServer(_gateway())) as client:
        off = await client.post(f"/api/apps/{APP}/capabilities/search/off")
        assert off.status == 200, await off.text()
        assert (await off.json())["status"] == "off"
        on = await client.post(f"/api/apps/{APP}/capabilities/inbox/on")
        assert on.status == 200, await on.text()
    assert _running()["search"] is False, "switched off, it is not built when its need starts"
    assert _status("search") == ("off", "")


def test_a_need_that_failed_blocks_what_needs_it(tmp_path, built) -> None:  # noqa: F811
    built.fail["inbox"] = "the mail server refused the password"
    _install(tmp_path, [_provider("inbox", "inbox", "Mail in your Inbox"), SEARCH, SYNC])
    assert _status("inbox") == ("failed", "the mail server refused the password")
    assert _status("search") == ("blocked", BLOCKED)


@pytest.mark.asyncio
async def test_every_surface_says_blocked_from_the_one_reading(
    tmp_path, built  # noqa: F811
) -> None:
    _install(tmp_path, [INBOX, SEARCH, SYNC])
    async with TestClient(TestServer(_gateway())) as client:
        listing = await (await client.get("/api/apps")).json()
        row = _row(listing)
        search = next(c for c in row["capabilities"] if c["id"] == "search")
        assert (search["status"], search["reason"]) == ("blocked", BLOCKED)
        assert (
            "Search your mail is blocked: It needs Mail in your Inbox" in row["capabilitySummary"]
        )
        switched = await client.post(f"/api/apps/{APP}/capabilities/search/on")
        assert switched.status == 200, await switched.text()
        body = await switched.json()
        assert (body["status"], body["reason"]) == ("blocked", BLOCKED)


def test_a_rebuild_of_the_need_rebuilds_what_needs_it(tmp_path, built) -> None:  # noqa: F811
    _install(tmp_path, [_provider("inbox", "inbox", "Mail in your Inbox"), SEARCH, SYNC])
    built.log.clear()
    registry_module.get_provider_registry().rebuild(APP, "inbox")
    assert built.log == [
        f"-{APP}/search",
        f"-{APP}/inbox",
        f"+{APP}/inbox",
        f"+{APP}/search",
    ], "a settings save of the need takes what needs it down and back up with it"
    assert _status("search") == ("running", "")


def test_a_need_withdrawn_without_a_teardown_takes_what_needs_it_down(
    tmp_path, built  # noqa: F811
) -> None:
    """A tool provider the registry refuses after it registered is withdrawn off its record,
    with no teardown: what needs it goes down first and is blocked all the same."""
    _install(tmp_path, [_provider("inbox", "inbox", "Mail in your Inbox"), SEARCH, SYNC])
    assert _status("search") == ("running", "")
    inbox = registry_module.get_provider_registry().get(APP, "inbox")
    built.log.clear()
    registry_module._withdraw_tool_provider(
        inbox, inbox.provider_instance, "the tool names collide"
    )
    assert built.log == [f"-{APP}/search"], "it goes down first"
    assert _status("inbox") == ("failed", "the tool names collide")
    assert _status("search") == ("blocked", BLOCKED)


def test_a_capabilitys_needs_survive_its_wire_form() -> None:
    """``to_dict`` is what /api/apps and the providers route send: a need left out there would
    vanish from what the dashboard reads."""
    from personalclaw.apps.provider_config import ProviderConfig

    config = ProviderConfig.from_dict(SEARCH)
    assert config.needs == ["inbox"]
    assert config.to_dict()["needs"] == ["inbox"]
    assert ProviderConfig.from_dict(config.to_dict()).needs == ["inbox"]
    assert "needs" not in ProviderConfig.from_dict(SYNC).to_dict(), "none written when none"
