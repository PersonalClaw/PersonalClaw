"""A ``readiness_changed`` frame reaches an app's socket only for the subjects that app may read.

The frame says whether something can be used now, and why not. It names no conversation, so the
socket gate (``DashboardWebSocketState._ws_may_receive``) reads its subject from the frame
(``frame_subject`` answers ``("readiness", subject)``) and lets an app's socket carry it only when
``readiness.app_may_read`` allows: the app's own subjects (``app:<name>``, ``app:<name>/*``,
``channel:<name>``, ``mcp:<name>:*``) and the MCP servers its manifest declares it uses under
``dependencies.marketplace.mcp``, as a bare id or ``{id, managedBy}``. An app that does not declare
the frame in ``permissions.events`` hears none of it, as for any frame; your own sockets hear all.

Frames for one subject coalesce: one frame per subject per 250 ms, sent only when the state, reason
or action changed since the last one, from whichever thread touched it.

Every case runs on a ``DashboardState`` of its own, with the apps installed in a home of the test's
own (the shape of ``test_apps_see_only_their_own_conversations.py``).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from chat_test_helpers import _make_state
from readiness_rows import Board, fresh_module, readiness, register_every_kind
from test_apps_cannot_run_code_or_bypass_approvals import _home, _install

pytestmark = [pytest.mark.security, pytest.mark.deep]

#: The app whose subjects are read, another app, and one that never declared the frame.
READER = "readiness-reader"
OTHER = "readiness-other"
DEAF = "readiness-deaf"

FRAME = "readiness_changed"

#: Every subject a case touches, and which of them each app's socket may hear of.
SUBJECTS = (
    f"app:{READER}",
    f"app:{READER}/calendar",
    f"channel:{READER}",
    f"mcp:{READER}:inbox",
    f"mcp:{READER}:inbox/search",
    "mcp:shared-notes",
    "mcp:team-wiki",
    "mcp:team-wiki/search",
    f"app:{OTHER}",
    f"channel:{OTHER}",
    f"mcp:{OTHER}:inbox",
    "mcp:private-notes",
    f"mcp:{READER}",
    f"app:{READER}x",
    "provider:bedrock",
    "model:bedrock:large",
)
HEARS = {
    READER: [s for s in SUBJECTS[:8]],
    OTHER: [f"app:{OTHER}", f"channel:{OTHER}", f"mcp:{OTHER}:inbox"],
    DEAF: [],
}


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A registry, a frame sender and a memory of this test's own."""
    yield from fresh_module(monkeypatch)


@pytest.fixture
def home(tmp_path: Path) -> Iterator[Path]:
    """The three apps, installed in a home of this test's own."""
    with _home(tmp_path):
        events = {"events": [FRAME]}
        uses = {"marketplace": {"mcp": ["shared-notes", {"id": "team-wiki", "managedBy": READER}]}}
        # A key naming another app's own server is no server the reader may hear of.
        reaches = {"marketplace": {"mcp": [*uses["marketplace"]["mcp"], f"{OTHER}:inbox"]}}
        _install(tmp_path, READER, events, dependencies=reaches)
        _install(tmp_path, OTHER, events)
        _install(tmp_path, DEAF, {"events": ["sessions"]}, dependencies=uses)
        yield tmp_path


def _socket() -> MagicMock:
    return MagicMock(closed=False, send_str=AsyncMock())


def _heard(sock: MagicMock) -> list[str]:
    frames = [json.loads(c.args[0]) for c in sock.send_str.call_args_list]
    assert all(f["type"] == FRAME for f in frames)
    return [f["data"]["subject"] for f in frames]


def _board() -> Board:
    """Every subject answers, signed out, from the fixture producer."""
    rd = readiness()
    board = Board()
    for subject in SUBJECTS:
        name = subject.partition(":")[2]
        name = name if subject.startswith("model:") else name.partition("/")[0]
        board.facts[name] = ("x", [rd.Fact(state="needs_sign_in", reason="It is signed out.")])
    register_every_kind(board)
    return board


async def _settle() -> None:
    """Past one coalescing window, and the sends it scheduled."""
    await asyncio.sleep(readiness().COALESCE_SECS + 0.35)


def _run(home: Path, case: Any) -> dict[str, MagicMock]:
    async def main() -> dict[str, MagicMock]:
        state = _make_state(home)
        socks = {"yours": _socket(), READER: _socket(), OTHER: _socket(), DEAF: _socket()}
        state.register_ws(socks["yours"])
        for app in (READER, OTHER, DEAF):
            state.register_ws(socks[app], app=app)
        readiness().send_frames_through(state)
        await case(state)
        await _settle()
        return socks

    return asyncio.run(main())


def test_an_apps_socket_hears_its_own_subjects_and_the_servers_it_declared(home):
    rd = readiness()
    _board()

    async def case(state: Any) -> None:
        for subject in SUBJECTS:
            rd.touch(subject)

    socks = _run(home, case)
    assert sorted(_heard(socks["yours"])) == sorted(SUBJECTS)
    for app, hears in HEARS.items():
        assert sorted(_heard(socks[app])) == sorted(hears), app


def test_a_frame_is_the_complete_readiness_of_its_subject(home):
    rd = readiness()
    _board()

    async def case(state: Any) -> None:
        rd.touch("mcp:shared-notes")

    socks = _run(home, case)
    [frame] = [json.loads(c.args[0]) for c in socks[READER].send_str.call_args_list]
    assert frame["data"] == {
        "subject": "mcp:shared-notes",
        "readiness": rd.capability_readiness("mcp:shared-notes").to_dict(),
    }
    assert frame["data"]["readiness"]["action"]["where"] == "#/tools/mcp/shared-notes/sign-in"


def test_frames_for_one_subject_within_a_window_coalesce_and_an_unchanged_one_is_not_sent(home):
    rd = readiness()
    assert rd.COALESCE_SECS == 0.25
    board = _board()
    subject = "mcp:shared-notes"

    async def case(state: Any) -> None:
        for _ in range(5):
            rd.touch(subject)
        rd.touch(f"app:{READER}")
        await _settle()
        assert board.reads == 2, "five touches in one window are one read"
        rd.touch(subject)  # nothing changed: no frame
        await _settle()
        board.facts["shared-notes"] = ("x", [])
        rd.touch(subject)

    socks = _run(home, case)
    assert _heard(socks["yours"]) == [subject, f"app:{READER}", subject]
    states = [
        json.loads(c.args[0])["data"]["readiness"]["state"]
        for c in socks["yours"].send_str.call_args_list
    ]
    assert states == ["needs_sign_in", "needs_sign_in", "ready"]
    assert board.measured == 0


def test_a_subject_touched_from_another_thread_is_sent_on_the_gateways_loop(home):
    rd = readiness()
    _board()

    async def case(state: Any) -> None:
        await asyncio.to_thread(rd.touch, f"app:{READER}")

    socks = _run(home, case)
    assert _heard(socks[READER]) == [f"app:{READER}"]


def test_with_no_gateway_a_touch_reads_nothing_and_sends_nothing():
    rd = readiness()
    board = _board()
    rd.touch("mcp:shared-notes")
    assert board.reads == 0 and rd._due == {}


def test_the_frame_names_its_subject_and_a_malformed_one_reaches_no_app():
    from personalclaw.dashboard.ws_state import frame_subject

    assert frame_subject(FRAME, {"subject": "mcp:notes", "readiness": {}}) == (
        "readiness",
        "mcp:notes",
    )
    assert frame_subject(FRAME, {"readiness": {}}) == ("readiness", "None")
    assert frame_subject(FRAME, None) == ("readiness", "None")
    rd = readiness()
    assert not rd.app_may_read(READER, "None", [])


def test_a_declared_key_naming_another_apps_server_reads_nothing_of_it():
    """A manifest's ``dependencies.marketplace.mcp`` entry is any string, so it can name another
    app's own server, ``<app>:<server>``. That server is the other app's alone: declaring it reads
    nothing of it, while a marketplace server declared beside it still reads."""
    rd = readiness()
    declared = [f"mcp:{OTHER}:inbox", "mcp:shared-notes"]
    assert not rd.app_may_read(READER, f"mcp:{OTHER}:inbox", declared)
    assert not rd.app_may_read(READER, f"mcp:{OTHER}:inbox/search", declared)
    assert rd.app_may_read(READER, "mcp:shared-notes", declared)
    assert rd.app_may_read(OTHER, f"mcp:{OTHER}:inbox", [])


@pytest.mark.parametrize(
    ("subject", "may"),
    [
        (f"app:{READER}", True),
        (f"app:{READER}/calendar", True),
        (f"channel:{READER}", True),
        (f"mcp:{READER}:inbox", True),
        (f"mcp:{READER}:inbox/search", True),
        ("mcp:shared-notes", True),
        ("mcp:team-wiki/search", True),
        (f"mcp:{READER}", False),
        (f"mcp:{READER}x:inbox", False),
        (f"app:{READER}x", False),
        (f"app:{OTHER}", False),
        (f"channel:{OTHER}", False),
        ("mcp:private-notes", False),
        ("skill:shared-notes", False),
        ("provider:bedrock", False),
        ("model:bedrock:large", False),
        ("mcp:", False),
        ("", False),
    ],
)
def test_an_app_may_read_its_own_subjects_and_the_servers_its_manifest_declares(subject, may):
    rd = readiness()
    declared = ["mcp:shared-notes", "mcp:team-wiki", "skill:shared-notes", "agent:helper"]
    assert rd.app_may_read(READER, subject, declared) is may
    assert rd.app_may_read("", subject, declared) is False


def test_the_gate_reads_the_declared_servers_from_the_apps_manifest(home):
    from personalclaw.dashboard.ws_state import readiness_reach

    assert readiness_reach(READER, "mcp:team-wiki")
    assert not readiness_reach(OTHER, "mcp:team-wiki")
    assert not readiness_reach("not-installed", "mcp:team-wiki")


def test_the_gateway_hands_readiness_its_state_at_start_and_takes_it_back_at_stop():
    from aiohttp import web

    from personalclaw.dashboard import lifecycle_hooks

    rd = readiness()
    state, later = object(), object()
    app = web.Application()
    app["state"] = state
    lifecycle_hooks.register_lifecycle_hooks(app)
    ours = "_register_readiness_frames.<locals>."
    starts = [h for h in app.on_startup if h.__qualname__.startswith(ours)]
    stops = [h for h in app.on_cleanup if h.__qualname__.startswith(ours)]
    assert len(starts) == 1 and len(stops) == 1, "the gateway's hooks hand readiness its state"

    async def run() -> None:
        await starts[0](app)
        assert rd._frames_to is state
        await stops[0](app)
        assert rd._frames_to is None
        rd.send_frames_through(later)
        await stops[0](app)
        assert rd._frames_to is later, "a later gateway's state stays"

    asyncio.run(run())
