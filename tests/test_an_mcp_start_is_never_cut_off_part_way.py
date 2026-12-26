"""An MCP server's start is never cut off part-way: one still installing what it runs when its
connection stops waiting is left to finish, and once it has, it is looked at again.

🔴 THE DEFECT (measured before this change, with npm itself against a registry served on loopback).
A package runner (``npx``) installs what it runs the first time it runs it. The probe gave a server
15 seconds to answer and then stopped it with everything it started, so an install that took longer
was cut off part-way: a part-written file and npm's lock left in its cache and, for a package named
by its exact version, the package recorded there as installed when it never finished. Every later
start of it then exited at once ("Could not read package.json"), however long it was given, until
its cache folder was deleted by hand. Each start in the meantime counted as a failure, so the server
was soon stopped too. And once a probe did connect, the card went on carrying the failed probe's
sentence beside "ok".

Now a program that has not said a word when its connection stops waiting is left to finish (for up
to ``mcp_stdio.FINISH_SECS``) and its card says it is still starting; a start of the same program
meanwhile waits for it; once it ends, the server is probed again; and a probe that connects says
nothing of the one before. A program that has spoken is a running server and is stopped as before.

Every server here is a script this test wrote under ``tmp_path``.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import os
import signal
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pytest
from test_an_mcp_server_card_says_how_it_stopped import (
    _agent_lists,
    _Fixture,
    _row,
    _save,
    _settled,
    _tools_page,
)

from personalclaw import mcp_client, mcp_discovery, mcp_stdio

# What a first start imports, imported before any test runs: on a busy machine the first import of
# the SDK can take longer than the short deadlines below, and a start that runs out of time before
# its program is even started is not what these tests are about.
_FIRST_START_IMPORTS = (
    "mcp.client.session",
    "mcp.shared.message",
    "personalclaw.mcp_elicitation",
    "personalclaw.sandbox",
)
for _module in _FIRST_START_IMPORTS:
    importlib.import_module(_module)

#: The parts every script below shares: replying to the MCP handshake and listing one tool.
_SERVE = """
import json, sys

def _send(message):
    sys.stdout.write(json.dumps(message) + "\\n")
    sys.stdout.flush()

def serve(*, list_tools=True):
    for line in sys.stdin:
        message = json.loads(line)
        method, msg_id = message.get("method"), message.get("id")
        if method == "initialize":
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "fixture", "version": "1.0.0"},
            }})
        elif method == "tools/list" and list_tools:
            _send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": [{
                "name": "hello", "description": "say hello",
                "inputSchema": {"type": "object", "properties": {}},
            }]}})
        elif msg_id is not None and method != "tools/list":
            _send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": method}})
"""


def _write_script(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n" + _SERVE + textwrap.dedent(body), encoding="utf-8")
    path.chmod(0o755)
    return path


class _Installer:
    """A server that installs what it runs on its first start, as a package runner does: a half-done
    marker while it installs, the finished one when it is done, and from then on it starts at once
    and serves one tool. The install lasts until the test calls :meth:`finish_install` (or a minute,
    so a broken test cannot hang on it). It records a launch that found another still installing;
    how many times it was started is read from its starts (:func:`_record_starts`)."""

    def __init__(self, root: Path, name: str) -> None:
        self.partial = root / f"{name}.partial"
        self.installed = root / f"{name}.installed"
        self.overlap = root / f"{name}.overlap"
        self.release = root / f"{name}.release"
        self.script = _write_script(
            root / f"{name}_server.py",
            f"""
            import os, time

            if not os.path.exists({str(self.installed)!r}):
                if os.path.exists({str(self.partial)!r}):
                    open({str(self.overlap)!r}, "w").write("two installs at once")
                open({str(self.partial)!r}, "w").write("half done")
                began = time.monotonic()
                while not os.path.exists({str(self.release)!r}):
                    if time.monotonic() - began > 60:
                        sys.exit(9)
                    time.sleep(0.05)
                open({str(self.installed)!r}, "w").write("done")
                os.unlink({str(self.partial)!r})
            serve()
            """,
        )

    async def installing(self, timeout: float = 30.0) -> bool:
        """Its first start has begun installing: waited for, since a start left to finish runs on
        however busy the machine is, but not on the clock of the deadline it outlived."""
        deadline = time.monotonic() + timeout
        while not self.partial.exists():
            if time.monotonic() > deadline:
                return False
            await asyncio.sleep(0.05)
        return True

    def finish_install(self) -> None:
        self.release.touch()

    def spec(self) -> dict[str, Any]:
        return {"command": str(self.script), "args": ["--fixture"]}


def _first_probe_waits(monkeypatch, secs: float) -> None:
    """The first probe waits *secs*; every later one the probe's own default, so a start that has
    finished installing answers whatever the load on the machine running the test."""
    deadlines = iter([secs])
    monkeypatch.setattr(mcp_discovery, "_get_probe_timeout", lambda: next(deadlines, 15))


class _Silent:
    """A server that never says a word and never ends on its own. Which pids it ran as and when each
    was told to stop are read from its starts and its stops (:func:`_record_starts`,
    :func:`_record_stops`), never from the program, which a busy machine may not have run that far.
    """

    def __init__(self, root: Path, name: str) -> None:
        self.script = _write_script(
            root / f"{name}_server.py",
            """
            import time

            time.sleep(120)
            """,
        )

    def spec(self) -> dict[str, Any]:
        return {"command": str(self.script), "args": ["--fixture"]}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def _all_finished(timeout: float = 30.0) -> None:
    """Every program left to finish has ended, and every look it led to has landed."""
    deadline = time.monotonic() + timeout
    while mcp_stdio._finishing or mcp_discovery._RECHECKS:
        assert time.monotonic() < deadline, "what was left to finish never ended"
        await asyncio.sleep(0.05)


def _record_leaves(monkeypatch) -> list[float]:
    """When each start was left to finish (`mcp_stdio._leave_to_finish`), in the order they were
    left, on the clock a :class:`_Silent` program writes its stop on."""
    left: list[float] = []
    leave = mcp_stdio._leave_to_finish

    def _leave(server: str, program: tuple[str, ...], proc: Any) -> None:
        left.append(time.monotonic())
        leave(server, program, proc)

    monkeypatch.setattr(mcp_stdio, "_leave_to_finish", _leave)
    return left


def _record_starts(monkeypatch, script: Path) -> list[int]:
    """The pid of each process a start of *script* made, in the order they were made: read from
    the start itself (``sandbox.create_subprocess_limited``), never from what the program writes
    once it runs, which a machine too busy to run it before its start's deadline never gets to."""
    from personalclaw import sandbox

    made: list[int] = []
    spawn = sandbox.create_subprocess_limited

    async def _spawn(*argv: str, **kwargs: Any) -> Any:
        proc = await spawn(*argv, **kwargs)
        if str(script) in argv:
            made.append(proc.pid)
        return proc

    monkeypatch.setattr(sandbox, "create_subprocess_limited", _spawn)
    return made


#: How long past its own deadline a connection the shim below holds may wait for its program to be
#: started before the deadline passes anyway (and the shim says it was never moved).
_START_CEILING_SECS = 20.0


@pytest.fixture
def deadline_from_its_start(monkeypatch):
    """A connection's deadline (``mcp_client``'s ``asyncio.timeout``) counts from when its program
    is started, not from when the connection began. On a machine too busy to reach the start inside
    the deadline, a start cut off before its program exists leaves nothing to finish, which is not
    what these tests are about. The deadline's length is the product's own, and what happens once
    it passes is as it is; where the product's deadline starts counting is pinned without this
    (:func:`test_a_start_is_given_up_a_deadline_after_it_began_however_late_its_program`).

    It fails the test, naming itself, when a connection has no deadline, or when one's program is
    never started in the connection's own task (so its deadline was never moved there)."""
    from personalclaw import mcp_client, sandbox

    waiting: dict[Any, tuple[Any, float]] = {}
    missed: list[str] = []

    class _Asyncio:
        def __getattr__(self, name: str) -> Any:
            return getattr(asyncio, name)

        def timeout(self, delay: float | None) -> Any:
            if delay is None:
                missed.append("a connection was given no deadline")
                raise AssertionError("deadline_from_its_start: a connection was given no deadline")
            loop = asyncio.get_running_loop()
            deadline = asyncio.timeout_at(loop.time() + delay + _START_CEILING_SECS)
            waiting[asyncio.current_task()] = (deadline, delay)
            return deadline

    spawn = sandbox.create_subprocess_limited

    async def _spawn(*argv: str, **kwargs: Any) -> Any:
        proc = await spawn(*argv, **kwargs)
        held = waiting.pop(asyncio.current_task(), None)
        if held is not None:
            deadline, delay = held
            deadline.reschedule(asyncio.get_running_loop().time() + delay)
        return proc

    monkeypatch.setattr(mcp_client, "asyncio", _Asyncio())
    monkeypatch.setattr(sandbox, "create_subprocess_limited", _spawn)
    yield
    missed += ["a connection's program was never started in its own task"] * len(waiting)
    assert not missed, f"deadline_from_its_start: {missed}"


def _record_stops(monkeypatch) -> dict[int, float]:
    """When each process still running was first told to stop (``time.monotonic``), by pid: read as
    the stop is sent (``cancellation.terminate_and_reap`` signals first, then waits), never from the
    program, which a stop sent before it has run far enough to note one never reaches."""
    from personalclaw import cancellation

    told: dict[int, float] = {}
    stop = cancellation.terminate_and_reap

    async def _stop(proc: Any, *args: Any, **kwargs: Any) -> bool:
        if getattr(proc, "pid", None) is not None and proc.returncode is None:
            told.setdefault(proc.pid, time.monotonic())
        return await stop(proc, *args, **kwargs)

    monkeypatch.setattr(cancellation, "terminate_and_reap", _stop)
    return told


async def _gone(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while _alive(pid):
        if time.monotonic() > deadline:
            return False
        await asyncio.sleep(0.05)
    return True


@pytest.mark.asyncio
async def test_a_first_start_still_installing_is_left_to_finish_and_then_looked_at(
    tmp_path, monkeypatch
) -> None:
    server = _Installer(tmp_path, "notes")
    _first_probe_waits(monkeypatch, 3)
    started = _record_starts(monkeypatch, server.script)
    async with _tools_page(monkeypatch) as http:
        await _save(http, "notes", server.spec())
        await _settled(http)

        row = await _row(http, "notes")
        assert row["status"] == "probing", row
        assert "has not answered after 3 seconds and is still starting" in row["error"], row
        assert "installs what it runs" in row["error"] and "10 minutes" in row["error"], row
        assert len(started) == 1 and await server.installing(), started
        assert mcp_discovery._probe_cache["notes"].failures == 0, "a start still going counted"

        server.finish_install()
        await _all_finished()

        assert server.installed.exists(), "the install was cut off part-way"
        assert not server.partial.exists(), "the install left a half-done part behind"
        assert len(started) == 2, f"one start to install, one look once it had: {started}"
        looked = mcp_discovery._probe_cache["notes"]
        assert (looked.status, looked.error, looked.detail) == ("ok", "", ""), looked
        assert [t["name"] for t in looked.tools] == ["hello"]
        assert (await _row(http, "notes"))["status"] == mcp_discovery.UNSERVED  # no agent here


@pytest.mark.asyncio
async def test_a_start_meanwhile_waits_for_the_one_still_installing(tmp_path, monkeypatch) -> None:
    server = _Installer(tmp_path, "notes")
    _first_probe_waits(monkeypatch, 3)
    monkeypatch.setattr(mcp_client, "_CONNECT_TIMEOUT_SECS", 30.0)
    started = _record_starts(monkeypatch, server.script)
    async with _tools_page(monkeypatch) as http:
        await _save(http, "notes", server.spec())
        await _settled(http)
        assert len(started) == 1 and await server.installing(), started

        # An agent's turn while the install runs: it waits for it, then starts what is installed.
        turn = asyncio.ensure_future(_agent_lists("notes", "chat-1"))
        await asyncio.sleep(1.0)
        assert not turn.done() and len(started) == 1, "it started beside the one installing"
        server.finish_install()
        listed = await turn
        assert [tool.name for tool in listed] == ["hello"]
        assert not server.overlap.exists(), "a second start ran beside the one still installing"
        await _all_finished()
        assert server.installed.exists() and not server.partial.exists()


@pytest.mark.asyncio
async def test_a_start_that_waited_out_its_own_deadline_says_so(tmp_path, monkeypatch) -> None:
    server = _Installer(tmp_path, "notes")
    _first_probe_waits(monkeypatch, 3)
    monkeypatch.setattr(mcp_client, "_CONNECT_TIMEOUT_SECS", 1.0)
    started = _record_starts(monkeypatch, server.script)
    async with _tools_page(monkeypatch) as http:
        await _save(http, "notes", server.spec())
        await _settled(http)

        assert await _agent_lists("notes", "chat-1") == []
        conn = mcp_client.get_mcp_client_registry().get("notes", "chat-1")
        assert conn is not None
        assert "still finishing an earlier start" in conn.error, conn.error
        assert len(started) == 1, "the waiting start started a second program"
        assert mcp_discovery._probe_cache["notes"].failures == 0
        server.finish_install()
        await _all_finished()
        assert server.installed.exists() and not server.partial.exists()


@pytest.mark.asyncio
async def test_a_probe_that_connects_says_nothing_of_the_one_that_failed(
    tmp_path, monkeypatch
) -> None:
    """🔴 Red before: the server came out of `list_servers` carrying its last probe's sentence and
    error output, and a probe that connected replaced only its status and tools."""
    server = _Fixture(tmp_path, "builds", "exit")
    async with _tools_page(monkeypatch) as http:
        await _save(http, "builds", server.spec())
        await _settled(http)
        assert "exited with code 3" in (await _row(http, "builds"))["error"]

        server.fixed.touch()
        recheck = mcp_discovery.recheck(
            ["builds"], hold=http.app["state"]._background_tasks, forget=False
        )
        assert recheck is not None
        await recheck

        looked = mcp_discovery._probe_cache["builds"]
        assert (looked.status, looked.error, looked.detail) == ("ok", "", ""), looked


@pytest.mark.asyncio
async def test_a_server_that_spoke_and_then_stalled_is_stopped_as_before(
    tmp_path, monkeypatch
) -> None:
    """Not every server still running at its deadline is installing: one that answered its
    handshake is running, and one that then never lists its tools did not answer."""
    script = _write_script(
        tmp_path / "stalls_server.py",
        """
        serve(list_tools=False)
        import time
        time.sleep(120)
        """,
    )
    monkeypatch.setattr(mcp_discovery, "_get_probe_timeout", lambda: 5)
    started = _record_starts(monkeypatch, script)
    async with _tools_page(monkeypatch) as http:
        await _save(http, "stalls", {"command": str(script), "args": ["--fixture"]})
        await _settled(http)
        row = await _row(http, "stalls")
        assert row["status"] == "error", row
        assert "did not answer within 5 seconds, so PersonalClaw stopped it" in row["error"], row
        [pid] = started
        assert await _gone(pid), "a server that stalled was left running"


@pytest.mark.asyncio
async def test_a_start_is_given_up_a_deadline_after_it_began_however_late_its_program(
    tmp_path, monkeypatch
) -> None:
    """The probe's deadline counts from when its start began, not from when the program is started:
    a start whose program has not been started when the deadline passes is given up then, and
    leaves no program behind. Stubbed, not loaded: the start's spawn does not return until it is
    given up (and fails, saying so, if it is not within ten seconds)."""
    from personalclaw import sandbox

    server = _Silent(tmp_path, "mute")
    monkeypatch.setattr(mcp_discovery, "_get_probe_timeout", lambda: 1)
    calls: list[float] = []
    given_up: list[float] = []
    spawn = sandbox.create_subprocess_limited

    async def _late(*argv: str, **kwargs: Any) -> Any:
        if str(server.script) in argv:
            calls.append(time.monotonic())
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                given_up.append(time.monotonic())
                raise
            raise AssertionError("the start was not given up while its program was not started")
        return await spawn(*argv, **kwargs)

    monkeypatch.setattr(sandbox, "create_subprocess_limited", _late)
    started = _record_starts(monkeypatch, server.script)
    async with _tools_page(monkeypatch) as http:
        began = time.monotonic()
        await _save(http, "mute", server.spec())
        await _settled(http)
        await _all_finished()

        assert calls, "no start reached its spawn"
        assert len(given_up) == len(calls), f"a start was not given up before its spawn: {calls}"
        # Its own deadline, 1 s, from when it began: not before, and not one several times as long
        # (the stub would hold the spawn ten).
        took = given_up[0] - began
        assert 1.0 <= took < 5.0, f"given up {took:.3f}s after it began"
        assert started == [], f"a program was started for a start already given up: {started}"
        assert not mcp_stdio._finishing, "a start given up before its program left one to finish"
        row = await _row(http, "mute")
        assert row["status"] == "error", row
        assert "did not answer within 1 second" in row["error"], row


@pytest.mark.asyncio
async def test_a_program_left_to_finish_is_stopped_once_its_time_is_up(
    tmp_path, monkeypatch, deadline_from_its_start
) -> None:
    """Each start's time is read from when it was left to finish to when it was told to stop, so a
    busy machine only makes it longer: no check reads whether a program lives at a moment the test
    picked. Each start is counted as it is made and each stop read as it is sent
    (:func:`_record_starts`, :func:`_record_stops`): a start stopped before its program ran far
    enough to note anything is a start, and a stop, all the same."""
    server = _Silent(tmp_path, "mute")
    monkeypatch.setattr(mcp_discovery, "_get_probe_timeout", lambda: 1)
    monkeypatch.setattr(mcp_stdio, "FINISH_SECS", 1.0)
    left = _record_leaves(monkeypatch)
    started = _record_starts(monkeypatch, server.script)
    told = _record_stops(monkeypatch)
    async with _tools_page(monkeypatch) as http:
        await _save(http, "mute", server.spec())
        await _settled(http)
        await _all_finished()

        first = started[0]
        assert await _gone(first), "it outlived the time it was given to finish"
        assert len(left) == 1, f"it was stopped as the probe gave up, not left to finish: {left}"
        assert first in told, f"{first} was never told to stop"
        given = told[first] - left[0]
        assert given >= mcp_stdio.FINISH_SECS, f"it was stopped {given:.3f}s after it was left"
        # It was looked at again once stopped; a server left once that has not answered since is
        # not installing, and is stopped and said not to answer.
        assert len(started) == 2 and await _gone(started[1]), started
        row = await _row(http, "mute")
        assert row["status"] == "error", row
        assert "did not answer within 1 second, so PersonalClaw stopped it" in row["error"], row

        # Its owner's Retry gives a start its time again: one that is installing by then is not cut
        # off for an earlier one that never answered.
        retried = await http.post("/api/mcp/probe/mute")
        assert retried.status == 200, await retried.text()
        assert (await _row(http, "mute"))["status"] == "probing"
        await _all_finished()
        assert len(left) == 2, f"the Retry's start was not left to finish: {left}"
        assert len(started) == 4, started  # the Retry's start, and the one look after it
        third = started[2]
        assert third in told, f"{third} was never told to stop"
        given = told[third] - left[1]
        assert (
            given >= mcp_stdio.FINISH_SECS
        ), f"the Retry's start was stopped {given:.3f}s after it was left"
        assert all([await _gone(pid) for pid in started]), "something outlived its time"


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["the gateway stops", "the server goes"])
async def test_a_program_left_to_finish_does_not_outlive(
    how, tmp_path, monkeypatch, deadline_from_its_start
) -> None:
    server = _Silent(tmp_path, "mute")
    monkeypatch.setattr(mcp_discovery, "_get_probe_timeout", lambda: 1)
    started = _record_starts(monkeypatch, server.script)
    async with _tools_page(monkeypatch) as http:
        await _save(http, "mute", server.spec())
        await _settled(http)
        [pid] = started
        assert _alive(pid)

        if how == "the gateway stops":
            await mcp_client.get_mcp_client_registry().shutdown_all()
        else:
            mcp_client.close_servers(lambda name: name == "mute")

        assert await _gone(pid), f"it went on running after {how}"
        await _all_finished()
        assert started == [pid], "it was started again after it was stopped"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "running"),
    [
        pytest.param("serve(list_tools=False)", 2, id="both spoke and then stalled"),
        pytest.param("", 1, id="one is silent and the other waits for it"),
    ],
)
async def test_a_server_still_starting_does_not_outlive_the_gateway(
    body, running, tmp_path, monkeypatch
) -> None:
    """🔴 Red before: a quit could leave a tool server running. A probe's connection is in no
    registry, so nothing the gateway stopped reached it, and its program leads a process group of
    its own, so the signal to the gateway's group did not either. The one measured, on a slow Mac,
    was a second start that waited for the first one's first word and began during the quit.

    The servers end by themselves after half a minute, so a stop that fails leaves none behind."""
    script = _write_script(tmp_path / "quits_server.py", f"{body}\nimport time\ntime.sleep(30)\n")
    monkeypatch.setattr(mcp_client, "_CONNECT_TIMEOUT_SECS", 60.0)
    started = _record_starts(monkeypatch, script)
    spec = {"command": str(script), "args": ["--fixture"]}
    starts = [
        asyncio.create_task(mcp_client.McpServerConn("quits", spec).ensure_started())
        for _ in range(2)
    ]
    try:
        deadline = time.monotonic() + 20
        while len(started) < running:
            assert time.monotonic() < deadline, f"the servers were never started: {started}"
            await asyncio.sleep(0.05)

        await mcp_stdio.stop_all()

        assert all([await _gone(pid) for pid in started]), "a server outlived the gateway's stop"
        assert len(started) == running, "the start that was waiting went ahead after the stop"
    finally:
        for start in starts:
            start.cancel()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["its own closing", "the gateway's stop"])
async def test_a_server_closed_from_two_sides_is_still_put_away(
    first, tmp_path, monkeypatch
) -> None:
    """Its connection closes as its server is switched off, or as the dashboard's cleanup closes
    every agent's connection, while the gateway's stop ends them all. A second cancel would end the
    wait for a program that does not end by itself, and nothing would stop it."""
    script = _write_script(tmp_path / "leaves_server.py", "serve()\nimport time\ntime.sleep(30)\n")
    started = _record_starts(monkeypatch, script)
    spec = {"command": str(script), "args": ["--fixture"]}
    conn = mcp_client.McpServerConn("leaves", spec)
    assert await conn.ensure_started(), conn.error

    closes = [conn.shutdown, mcp_stdio.stop_all]
    if first == "the gateway's stop":
        closes.reverse()
    began = asyncio.create_task(closes[0]())
    await asyncio.sleep(0.2)
    assert not began.done(), "the server ended by itself, so there is no closing to cut short"
    await closes[1]()
    await began

    [pid] = started
    assert await _gone(pid), "its closing was cut short and it was left running"


@pytest.mark.asyncio
async def test_nothing_is_started_once_the_gateway_has_stopped_its_servers(
    tmp_path, monkeypatch
) -> None:
    server = _Silent(tmp_path, "late")
    started = _record_starts(monkeypatch, server.script)
    await mcp_stdio.stop_all()

    assert await mcp_client.McpServerConn("late", server.spec()).ensure_started() is False

    assert started == []
    assert "late" not in mcp_discovery._probe_cache, "the stop was counted as the server's failure"


@pytest.mark.asyncio
@pytest.mark.parametrize("keeps_one", [False, True], ids=["it closed its server", "it has another"])
async def test_the_stop_cancels_a_task_only_while_it_holds_a_server(keeps_one, tmp_path) -> None:
    """A task that asked a server something and closed it goes on with other work, which is not the
    stop's to end."""
    script = _write_script(tmp_path / "asked_server.py", "serve()\n")
    closed, go_on = asyncio.Event(), asyncio.Event()

    def streams(name: str) -> Any:
        spec = {"command": str(script), "args": [name]}
        return mcp_stdio.stdio_streams(name, spec, run=mcp_stdio.StdioRun())

    async def work() -> None:
        async with contextlib.AsyncExitStack() as held:
            if keeps_one:
                await held.enter_async_context(streams("kept"))
            async with streams("closed"):
                pass
            closed.set()
            await go_on.wait()

    task = asyncio.create_task(work())
    await asyncio.wait_for(closed.wait(), 20)
    await mcp_stdio.stop_all()
    go_on.set()
    await asyncio.wait({task}, timeout=5)

    assert task.done() and task.cancelled() is keeps_one
    assert task not in mcp_stdio._holding


@pytest.mark.asyncio
async def test_two_starts_that_begin_together_start_one_program_that_a_stop_reaches(
    tmp_path, monkeypatch
) -> None:
    """Two connections to one server that start together and both stop waiting for it before it
    says a word.

    🔴 Red before: each looked only for a start already left to finish, so both started a program
    beside the other, and both could be left to finish. The second then replaced the first in what
    a stop reaches, and the first ran on after its server was switched off, until its own time was
    up."""
    from personalclaw import sandbox

    server = _Silent(tmp_path, "pair")
    both_in = asyncio.Event()
    entered: list[mcp_stdio.StdioRun] = []
    # Every program a start starts, as it is started: what a stop must reach, whether or not it
    # got as far as writing down its pid.
    started: list[Any] = []
    start_program = sandbox.create_subprocess_limited

    async def _starting(*args: Any, **kwargs: Any) -> Any:
        proc = await start_program(*args, **kwargs)
        started.append(proc)
        return proc

    monkeypatch.setattr(sandbox, "create_subprocess_limited", _starting)

    async def connection() -> mcp_stdio.StdioRun:
        run = mcp_stdio.StdioRun()

        async def start() -> None:
            async with mcp_stdio.stdio_streams("pair", server.spec(), run=run):
                run.stop_waiting()  # its connection gives up before any answer
                entered.append(run)
                if len(entered) == 2:
                    both_in.set()
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(both_in.wait(), 1.0)

        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(start(), 3.0)  # the connection's own deadline
        return run

    try:
        runs = await asyncio.gather(connection(), connection())
        await mcp_stdio.stop_finishing(lambda name: name == "pair")

        pids = [proc.pid for proc in started]
        assert pids, "no start started its program"
        assert all([await _gone(pid) for pid in pids]), f"a program outlived the stop: {pids}"
        assert len(pids) == 1, f"two starts of one program ran side by side: {pids}"
        assert [run.left_to_finish for run in runs].count(True) == 1, runs
        assert [run.waiting for run in runs].count(True) == 1, "the other did not wait for it"
    finally:
        for proc in started:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
        mcp_stdio.forget_left("pair")
        await _all_finished()


@pytest.mark.asyncio
async def test_a_start_that_begins_after_another_starts_program_has_spoken_goes_on_at_once(
    tmp_path,
) -> None:
    """A program that has said a word is a running server, not one still installing: a second
    connection to it starts its own program at once. (A start that waited for it, as for one still
    starting, would wait until the first program ended, and a second connection to a running
    server would hang to its deadline.)"""
    script = _write_script(
        tmp_path / "talks_server.py",
        """
        _send({"jsonrpc": "2.0", "method": "notifications/message",
               "params": {"level": "info", "data": "up"}})
        import time
        time.sleep(120)
        """,
    )
    spec = {"command": str(script), "args": ["--fixture"]}
    first, second = mcp_stdio.StdioRun(), mcp_stdio.StdioRun()

    async def second_start() -> bool:
        async with mcp_stdio.stdio_streams("talks", spec, run=second):
            return True

    async with mcp_stdio.stdio_streams("talks", spec, run=first):
        deadline = time.monotonic() + 30
        while not first.spoke:
            assert time.monotonic() < deadline, "the first program never said a word"
            await asyncio.sleep(0.05)

        assert await asyncio.wait_for(second_start(), 10.0)
        assert not second.waiting, "it waited for a program that had already spoken"
