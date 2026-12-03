"""A capability the availability board measures unavailable cannot act, and comes back once it
settles available (#3843).

The registry follows the board (``providers.availability_follow``): UNAVAILABLE takes a built
capability down at once through the owner's switch-off path, keeping its switch, so its tool, its
route and its workflow step find nothing, and it reads ``unavailable`` naming Check again. One
measured unavailable before it is built is not built. AVAILABLE builds it again only after the
board has read AVAILABLE for a settling interval, doubled after each flip, so a check that flips
rebuilds once; the owner's Check again builds at once. A check that failed or timed out
(``unknown``) changes nothing. At boot, the board's first answer does the same through the real
startup hook.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_a_capability_that_cannot_act_has_no_action_to_call import (  # noqa: F401 - fixture
    ACTION,
    LOOKUP,
    SEND,
    _gateway_with_tools,
    _install,
    _invoke,
    _step_runs,
    _tool_resolves,
    kit,
)
from test_each_capability_has_its_own_switch import APP

from personalclaw.apps import manager
from personalclaw.apps.capability_switches import Repair, status_of
from personalclaw.providers import availability, availability_follow
from personalclaw.providers.availability import (
    AVAILABLE,
    UNAVAILABLE,
    UNKNOWN,
    Availability,
    AvailabilityBoard,
)

pytestmark = [pytest.mark.security, pytest.mark.quick]

TOOLS_IMPL = "provider:create_tools"
SEND_IMPL = "provider:create_send"
NO_FFMPEG = "ffmpeg is not installed."
CHECK_AGAIN = Repair(
    "Install what it needs on this machine, then check again.", "recheck", "Check again", "lookup"
)


@pytest.fixture
def board(kit, monkeypatch) -> AvailabilityBoard:  # noqa: F811
    """The process's board, followed, with a short settling interval."""
    fresh = AvailabilityBoard()
    monkeypatch.setattr(availability, "_board", fresh)
    follower = availability_follow.AvailabilityFollower(settle_secs=0.05, max_settle_secs=0.4)
    monkeypatch.setattr(availability_follow, "_follower", follower)
    fresh.subscribe(follower.on_answer)
    yield fresh
    follower.shutdown()


def _follower() -> availability_follow.AvailabilityFollower:
    return availability_follow.get_follower()


async def _say(board: AvailabilityBoard, impl: str, state: str, reason: str = "") -> None:
    board._record(APP, impl, Availability(state, reason, time.time()))  # a probe line landing
    await _follower().idle()


async def _built(count: int = 1, *, within: float = 10.0) -> None:
    """Wait until the follower has built *count* capabilities again: the event the settle ends
    in, not a guess at how long it takes."""
    deadline = time.monotonic() + within
    while _follower().builds < count:
        assert time.monotonic() < deadline, f"no rebuild within {within:g}s"
        await asyncio.sleep(0.01)
    await _follower().idle()


def _switched_on(capability: str) -> bool:
    meta = manager._read_installed(APP)
    assert meta is not None and meta.capabilities is not None
    return meta.capabilities.get(capability, {}).get("on") is True


@pytest.mark.asyncio
async def test_measured_unavailable_a_built_tool_is_taken_down_and_names_check_again(
    kit, board  # noqa: F811
) -> None:
    _install(kit, [LOOKUP])
    assert await _tool_resolves()
    await _say(board, TOOLS_IMPL, UNAVAILABLE, NO_FFMPEG)
    assert not await _tool_resolves(), "an agent's surface has no tool of it"
    async with TestClient(TestServer(_gateway_with_tools())) as client:
        status, body = await _invoke(client)
        assert status != 200 or body.get("ok") is False, body
        row = await (await client.get("/api/apps")).json()
    lookup = next(
        c for a in row["apps"] if a["name"] == APP for c in a["capabilities"] if c["id"] == "lookup"
    )
    assert (lookup["status"], lookup["reason"]) == ("unavailable", NO_FFMPEG)
    assert lookup["repair"] == CHECK_AGAIN.to_wire(), "it says why and what to do"
    assert _switched_on("lookup"), "the owner's switch is kept"


@pytest.mark.asyncio
async def test_measured_unavailable_an_action_has_no_step_to_reach(
    kit, board  # noqa: F811
) -> None:
    from personalclaw.action_providers.registry import get_action_provider

    _install(kit, [SEND])
    assert get_action_provider(ACTION) is not None
    await _say(board, SEND_IMPL, UNAVAILABLE, NO_FFMPEG)
    assert get_action_provider(ACTION) is None
    assert not await _step_runs()
    assert status_of(APP, "send").state == "unavailable"


@pytest.mark.asyncio
async def test_measured_unavailable_before_it_is_built_it_is_not_built(
    kit, board  # noqa: F811
) -> None:
    _install(kit, [LOOKUP | {"startsOn": False}])
    await _say(board, TOOLS_IMPL, UNAVAILABLE, NO_FFMPEG)
    async with TestClient(TestServer(_gateway_with_tools())) as client:
        on = await client.post(f"/api/apps/{APP}/capabilities/lookup/on")
        assert on.status == 200, await on.text()
        assert (await on.json())["status"] == "unavailable"
    assert not await _tool_resolves()


@pytest.mark.asyncio
async def test_available_again_it_is_built_once_the_board_has_settled(
    kit, board  # noqa: F811
) -> None:
    _install(kit, [LOOKUP])
    await _say(board, TOOLS_IMPL, UNAVAILABLE, NO_FFMPEG)
    await _say(board, TOOLS_IMPL, AVAILABLE)
    assert not await _tool_resolves(), "not before the board has read available for a while"
    await _built(1)
    assert await _tool_resolves()
    assert status_of(APP, "lookup").state == "running"
    assert _follower().builds == 1


@pytest.mark.asyncio
async def test_a_check_that_flips_rebuilds_at_most_once(kit, board) -> None:  # noqa: F811
    _install(kit, [LOOKUP])
    for _ in range(6):
        await _say(board, TOOLS_IMPL, UNAVAILABLE, NO_FFMPEG)
        await _say(board, TOOLS_IMPL, AVAILABLE)
    assert _follower().builds == 0, "no build while it keeps flipping"
    assert _follower().settle_for((APP, TOOLS_IMPL)) == 0.4, "the wait grew to its ceiling"
    await _built(1)
    assert _follower().builds == 1
    assert await _tool_resolves()


@pytest.mark.asyncio
async def test_the_owners_check_again_builds_at_once(kit, board, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(_follower(), "_settle", 3600.0)
    _install(kit, [LOOKUP])
    await _say(board, TOOLS_IMPL, UNAVAILABLE, NO_FFMPEG)
    _follower().asked(APP)
    await _say(board, TOOLS_IMPL, AVAILABLE)
    assert await _tool_resolves(), "the owner asked: no settling"


@pytest.mark.asyncio
async def test_a_check_that_failed_changes_nothing(kit, board) -> None:  # noqa: F811
    _install(kit, [LOOKUP])
    await _say(board, TOOLS_IMPL, UNKNOWN, "The availability check did not finish within 180 s.")
    assert await _tool_resolves(), "unknown is not unavailable: it stays built"
    await _say(board, TOOLS_IMPL, UNAVAILABLE, NO_FFMPEG)
    await _say(board, TOOLS_IMPL, UNKNOWN, "The availability check failed to run.")
    await asyncio.sleep(0.15)
    await _follower().idle()
    assert not await _tool_resolves(), "nor does it build what was taken down"
    assert _follower().builds == 0


def _probe_argv(answer: dict[str, Any]):
    line = json.dumps(answer)
    return lambda names: [sys.executable, "-c", f"print({line!r})"]


@pytest.mark.asyncio
async def test_at_boot_a_capability_the_first_check_finds_unavailable_is_taken_down(
    kit, monkeypatch  # noqa: F811
) -> None:
    from personalclaw.dashboard.lifecycle_hooks import register_lifecycle_hooks

    _install(kit, [LOOKUP])  # built, as the gateway builds its apps before it measures them
    assert await _tool_resolves()
    measured = AvailabilityBoard(
        argv_for=_probe_argv(
            {"name": APP, "implementation": TOOLS_IMPL, "state": UNAVAILABLE, "reason": NO_FFMPEG}
        )
    )
    monkeypatch.setattr(availability, "_board", measured)
    monkeypatch.setattr(availability_follow, "_follower", None)
    gw = web.Application()
    register_lifecycle_hooks(gw)
    warm = next(h for h in gw.on_startup if h.__name__ == "_warm_provider_availability")
    await warm(gw)
    assert measured._task is not None
    await measured._task
    await availability_follow.get_follower().idle()
    assert not await _tool_resolves(), "the first answer takes it down"
    assert status_of(APP, "lookup").state == "unavailable"
    availability_follow.get_follower().shutdown()
