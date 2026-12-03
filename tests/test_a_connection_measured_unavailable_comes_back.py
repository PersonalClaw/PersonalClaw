"""A connection the board measured unavailable comes back for what needs it, and only the owner's
Check again skips the settle (#3843).

A connection has no switch, so when the board reads it available again (after the settle, or at
once for the owner's Check again) it is started for the capabilities switched on that wait on it:
the first of them built starts it. The repair a waiting capability names, Retry on the connection,
works whether the connection failed or was taken down idle. An app re-measuring its own provider
waits the settle like any other answer.
"""

from __future__ import annotations

import asyncio
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_each_capability_has_its_own_switch import (  # noqa: F401 - the fixture
    APP,
    _gateway,
    _install,
    _provider,
    built,
)

from personalclaw.apps.capability_switches import status_of
from personalclaw.providers import availability, availability_follow
from personalclaw.providers import registry as registry_module
from personalclaw.providers.availability import (
    AVAILABLE,
    UNAVAILABLE,
    Availability,
    AvailabilityBoard,
)

pytestmark = [pytest.mark.security, pytest.mark.quick]

SOCKET_IMPL = "provider:start_socket"
SOCKET = _provider("connection", "socket", "Keep the mail connection open") | {
    "implementation": SOCKET_IMPL
}
INBOX = _provider("inbox", "inbox", "Mail in your Inbox", needs=["socket"])
DOWN = "The mail server's port is closed from here."


@pytest.fixture
def wired(built, monkeypatch):  # noqa: F811
    registry_module.get_provider_registry().register_type_handler(  # type: ignore[arg-type]
        "connection", built
    )
    board = AvailabilityBoard()
    monkeypatch.setattr(availability, "_board", board)
    follower = availability_follow.AvailabilityFollower(settle_secs=0.05, max_settle_secs=0.4)
    monkeypatch.setattr(availability_follow, "_follower", follower)
    board.subscribe(follower.on_answer)
    yield built
    follower.shutdown()


async def _say(state: str, reason: str = "") -> None:
    availability.get_availability_board()._record(
        APP, SOCKET_IMPL, Availability(state, reason, time.time())
    )
    await availability_follow.get_follower().idle()


async def _settled() -> None:
    await asyncio.sleep(0.15)
    await availability_follow.get_follower().idle()


def _states() -> tuple[str, str]:
    return status_of(APP, "socket").state, status_of(APP, "inbox").state


@pytest.mark.asyncio
async def test_a_connection_measured_unavailable_comes_back_after_the_settle(
    tmp_path, wired
) -> None:
    _install(tmp_path, [SOCKET, INBOX])
    assert _states() == ("running", "running")
    wired.log.clear()
    await _say(UNAVAILABLE, DOWN)
    assert wired.log == [f"-{APP}/inbox", f"-{APP}/socket"]
    assert _states() == ("off", "blocked")
    await _say(AVAILABLE)
    await _settled()
    assert wired.log[2:] == [
        f"+{APP}/socket",
        f"+{APP}/inbox",
    ], "the connection, then what needs it"
    assert _states() == ("running", "running")


@pytest.mark.asyncio
async def test_after_check_again_it_comes_back_at_once(tmp_path, wired) -> None:
    _install(tmp_path, [SOCKET, INBOX])
    await _say(UNAVAILABLE, DOWN)
    availability_follow.get_follower().asked(APP)
    await _say(AVAILABLE)
    assert _states() == ("running", "running"), "no settle after the owner asked"


@pytest.mark.asyncio
async def test_the_repair_the_waiting_capability_names_works(tmp_path, wired, monkeypatch) -> None:
    monkeypatch.setattr(availability_follow.get_follower(), "_settle", 3600.0)
    _install(tmp_path, [SOCKET, INBOX])
    await _say(UNAVAILABLE, DOWN)
    await _say(AVAILABLE)  # not settled yet: nothing is rebuilt on its own
    repair = status_of(APP, "inbox").repair
    assert repair is not None and (repair.kind, repair.capability) == ("retry", "socket")
    async with TestClient(TestServer(_gateway())) as client:
        resp = await client.post(f"/api/apps/{APP}/capabilities/{repair.capability}/retry")
        assert resp.status == 200, await resp.text()
    assert _states() == ("running", "running")


def _recheck_gateway(caller_app: str) -> web.Application:
    from personalclaw.providers.routes import handle_recheck_availability

    @web.middleware
    async def who(request, handler):
        request["user"] = "owner"
        request["app"] = caller_app
        return await handler(request)

    gw = web.Application(middlewares=[who])
    gw.router.add_post("/api/providers/{name}/availability", handle_recheck_availability)
    return gw


@pytest.mark.asyncio
async def test_an_apps_own_recheck_still_waits_the_settle(tmp_path, wired, monkeypatch) -> None:
    monkeypatch.setattr(availability_follow.get_follower(), "_settle", 3600.0)
    monkeypatch.setattr(availability.get_availability_board(), "_schedule", lambda *a, **k: None)
    _install(tmp_path, [SOCKET, INBOX])
    await _say(UNAVAILABLE, DOWN)
    async with TestClient(TestServer(_recheck_gateway(APP))) as client:
        assert (await client.post(f"/api/providers/{APP}/availability")).status == 202
    await _say(AVAILABLE)
    assert _states() == ("off", "blocked"), "an app's own recheck is not the owner asking"
    async with TestClient(TestServer(_recheck_gateway(""))) as client:
        assert (await client.post(f"/api/providers/{APP}/availability")).status == 202
    await _say(AVAILABLE)
    assert _states() == ("running", "running"), "the owner's is"


MUTED = _provider("search", "muted", "Search old mail", startsOn=False, needs=["socket"])
TIDY = _provider("sync", "tidy", "Tidy folders", startsOn=False) | {"implementation": SOCKET_IMPL}


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["settled", "check-again"])
async def test_coming_back_never_builds_a_capability_switched_off(tmp_path, wired, how) -> None:
    """Neither a switched-off capability of the measured provider nor a switched-off one that
    needs the connection is built when it comes back: coming back switches nothing on."""
    _install(tmp_path, [SOCKET, INBOX, MUTED, TIDY])
    assert [status_of(APP, c).state for c in ("inbox", "muted", "tidy")] == [
        "running",
        "off",
        "off",
    ]
    await _say(UNAVAILABLE, DOWN)
    wired.log.clear()
    if how == "check-again":
        availability_follow.get_follower().asked(APP)
    await _say(AVAILABLE)
    if how == "settled":
        await _settled()
    assert sorted(wired.log) == sorted([f"+{APP}/socket", f"+{APP}/inbox"]), wired.log
    assert [status_of(APP, c).state for c in ("inbox", "muted", "tidy")] == [
        "running",
        "off",
        "off",
    ]


@pytest.mark.asyncio
async def test_retry_of_a_running_connection_says_it_is_running(tmp_path, wired) -> None:
    _install(tmp_path, [SOCKET, INBOX])
    async with TestClient(TestServer(_gateway())) as client:
        resp = await client.post(f"/api/apps/{APP}/capabilities/socket/retry")
        assert resp.status == 409, await resp.text()
        assert (await resp.json())["error"].endswith("this one is running.")
