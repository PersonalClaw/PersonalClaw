"""A tool server running in the sandbox while its gateway restarts reaches the gateway that came
back on its port, or says why it reached none.

The tool server an agent CLI runs (``personalclaw mcp-core``) is handed its gateway's port when it
starts and keeps it. Before each call it asks the gateway at that port whether it serves its home
(``home_gateway.child_base``). A gateway that came back on that port is reached again. One that
came back on another port is not called, and a runtime record whose gateway has ended is not read
as one: the call says so, and no other port is asked.

Each tool server here runs through the real wrap, the macOS profile or the Linux launcher, at each
level an agent CLI runs at. The record of a gateway that has ended is written by the test itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import namespace_sandbox
import pytest
from signed_in_gateway import AUTH_SHORTCUTS

from personalclaw import gateway_base

pytestmark = [pytest.mark.security, pytest.mark.deep]

#: The chat whose agent makes the calls, live in each gateway this file starts.
CHAT = "dashboard:chat-across-a-restart"

#: What the owner saves before the restart, and the recall that reads it back.
_FACT = "An oat flat white, no sugar."
_RECALL = {"query": "coffee order"}

#: Each level an agent CLI's sandbox runs at.
_LEVELS = ("standard", "cc", "strict")


def _a_real_sandbox():
    if sys.platform == "darwin":
        return pytest.mark.skipif(shutil.which("sandbox-exec") is None, reason="needs sandbox-exec")
    return namespace_sandbox.needs_it()


real_sandbox = _a_real_sandbox()


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home outside ``~/.personalclaw``, with ``HOME`` somewhere else and the built pages the
    gateway serves; no auth shortcut and no port in the environment."""
    import personalclaw.dashboard.handlers.core as handlers_core_mod
    import personalclaw.dashboard.server as server_mod

    home, user, dist = tmp_path / "data", tmp_path / "user", tmp_path / "dist"
    (home / "workspace").mkdir(parents=True)
    user.mkdir()
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setenv("HOME", str(user))
    for name in (*AUTH_SHORTCUTS, gateway_base.PORT_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server_mod, "_DIST_DIR", dist)
    monkeypatch.setattr(handlers_core_mod, "_DIST_DIR", dist)
    return home


class _Gateway:
    """The real gateway (``start_dashboard``), asking for a sign-in, with the chat live."""

    def __init__(self) -> None:
        self.runner: Any = None

    async def start(self, port: int = 0) -> int:
        """Start it on loopback *port* (``0`` for a free one); the port it bound."""
        import personalclaw.dashboard.server as server_mod

        self.runner, state = await server_mod.start_dashboard(
            sessions=MagicMock(count=0), port=port
        )
        state.get_or_create_session(CHAT.removeprefix("dashboard:"), memory_mode="persistent")
        return self.runner.addresses[0][1]

    async def stop(self) -> None:
        if self.runner is not None:
            runner, self.runner = self.runner, None
            await runner.cleanup()


async def _the_owner_saves_the_fact(home: Path, port: int) -> None:
    """What the owner does on the Memory page, signed in as ``personalclaw token`` signs in."""
    base = f"http://127.0.0.1:{port}"
    secret = (home / ".local_secret").read_text(encoding="utf-8").strip()
    async with aiohttp.ClientSession() as http:
        resp = await http.get(f"{base}/api/token/local", headers={"X-Local-Secret": secret})
        assert resp.status == 200, await resp.text()
        token = (await resp.json())["token"]
        resp = await http.put(
            f"{base}/api/memory/semantic",
            json={"key": "user.coffee_order", "value": _FACT},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert resp.status == 200, await resp.text()


def _record(home: Path, port: int, pid: int) -> None:
    """The runtime record a gateway of *home* writes once it has bound *port*
    (``gateway_base.publish``), naming *pid* as its process."""
    record = json.dumps({"port": port, "pid": pid})
    (home / gateway_base.RUNTIME_FILE).write_text(record, encoding="utf-8")


def _an_ended_pid() -> int:
    """The pid of a process this test started and saw end."""
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    assert not gateway_base.pid_is_alive(child.pid)
    return child.pid


@contextlib.contextmanager
def _held_unanswered(port: int) -> Iterator[None]:
    """Loopback *port* bound and never listened on: no gateway can take it, and a connection to
    it is refused."""
    held = socket.socket()
    held.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        held.bind(("127.0.0.1", port))
        yield
    finally:
        held.close()


async def _asked(proc: Any, ask_id: int, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """The tool server's result for one request, read from its output (at most sixty seconds
    on)."""
    request = {"jsonrpc": "2.0", "id": ask_id, "method": method, "params": params}
    proc.stdin.write((json.dumps(request) + "\n").encode())
    await proc.stdin.drain()
    while True:
        line = await asyncio.wait_for(proc.stdout.readline(), timeout=60)
        assert line, f"the tool server ended before it answered {method}"
        reply = json.loads(line)
        if reply.get("id") == ask_id:
            return reply.get("result") or reply


async def _recalled(proc: Any, ask_id: int) -> str:
    """The text of one ``memory_recall`` call the tool server makes for the chat."""
    params = {"name": "memory_recall", "arguments": _RECALL}
    result = await _asked(proc, ask_id, "tools/call", params)
    return " ".join(part.get("text", "") for part in result.get("content", []))


@contextlib.asynccontextmanager
async def _a_tool_server(
    home: Path, level: str, port: int | None, said: Path
) -> AsyncIterator[Any]:
    """``personalclaw mcp-core`` through the real wrap at *level*, as an agent CLI starts it: its
    home and its chat named, and the port it is handed when there is one. Initialized, until its
    input is closed; what it writes to stderr goes to *said*."""
    from personalclaw import mcp_core, sandbox_writes
    from personalclaw.sandbox import namespace_argv, sandbox_exec_argv

    mcp_core.make_its_folders()  # before the sandbox, as ``AcpProcess.spawn`` does
    command = [sys.executable, "-m", "personalclaw", "mcp-core"]
    with sandbox_writes.serving_tools():  # as an agent CLI is wrapped (``acp.transport``)
        if sys.platform == "darwin":
            argv, cleanup = sandbox_exec_argv(command, level)
        else:
            argv = namespace_argv(command, level)
            cleanup = argv[1]
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ["HOME"],
        "PERSONALCLAW_HOME": str(home),
        "PERSONALCLAW_SESSION_KEY": CHAT,
    }
    if port is not None:
        env[gateway_base.PORT_ENV] = str(port)
    with said.open("wb") as stderr:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=stderr,
            env=env,
        )
        try:
            await _asked(proc, 1, "initialize", {})
            yield proc
        finally:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), timeout=60)
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
                os.unlink(cleanup)


# closest: test_the_mcp_server_an_agent_cli_runs_finds_the_same_credential (tests/test_the_agents_own_tools_reach_their_gateway.py); not extended because that one starts the tool server outside the sandbox for one gateway, and this one keeps it running in the sandbox while its gateway restarts  # noqa: E501
@real_sandbox
@pytest.mark.asyncio
@pytest.mark.parametrize("level", _LEVELS)
@pytest.mark.timeout(130)  # its own waits are 60 seconds
async def test_a_gateway_that_came_back_on_its_port_is_reached_again(home, tmp_path, level):
    """The tool server keeps running while its gateway stops and starts again on the port it was
    handed: its next call reaches the gateway that came back, and reads what the owner saved
    before the restart."""
    gateway = _Gateway()
    try:
        port = await gateway.start()
        await _the_owner_saves_the_fact(home, port)
        async with _a_tool_server(home, level, port, tmp_path / "said.txt") as tool:
            before = await _recalled(tool, 2)
            await gateway.stop()
            assert await gateway.start(port) == port
            after = await _recalled(tool, 3)
        assert _FACT in before, before
        assert _FACT in after, after
    finally:
        await gateway.stop()


# closest: test_a_gateway_that_came_back_on_its_port_is_reached_again; not extended because that one's gateway came back on the port the tool server was handed, and this one's on another  # noqa: E501
@real_sandbox
@pytest.mark.asyncio
@pytest.mark.parametrize("level", _LEVELS)
@pytest.mark.timeout(130)  # its own waits are 60 seconds
async def test_a_gateway_that_came_back_on_another_port_is_not_called(home, tmp_path, level):
    """The gateway comes back on another port and records it, while the port the tool server was
    handed is left with nothing listening: the next call says nothing listens there, and reads
    nothing from the gateway that came back."""
    gateway = _Gateway()
    try:
        port = await gateway.start()
        await _the_owner_saves_the_fact(home, port)
        async with _a_tool_server(home, level, port, tmp_path / "said.txt") as tool:
            await gateway.stop()
            # A Mac answers nothing on a port that is bound and not listened on, so a connection
            # waits for its own timeout there: the port is left closed, and refuses it.
            held = contextlib.nullcontext() if sys.platform == "darwin" else _held_unanswered(port)
            with held:
                moved = await gateway.start()
                _record(home, moved, os.getpid())
                text = await _recalled(tool, 2)
        assert moved != port
        assert f"nothing listens on port {port}" in text.lower(), text
        assert f"listens on port {moved}" in text, text
        assert str(home.resolve()) not in text, text
        assert _FACT not in text
    finally:
        await gateway.stop()


# closest: test_no_command_trusts_a_record_whose_port_another_homes_gateway_now_holds (tests/test_a_command_reaches_only_its_own_homes_gateway.py); not extended because that one's record names a live pid and a command reads it, and this one's names an ended one and a tool server in the sandbox reads it  # noqa: E501
@real_sandbox
@pytest.mark.asyncio
@pytest.mark.parametrize("level", _LEVELS)
async def test_a_record_whose_gateway_has_ended_is_refused_and_says_so(home, tmp_path, level):
    """The fail-closed case: a tool server handed no port finds a runtime record naming a process
    that has ended, while a gateway of the home listens on the port that record names. It calls
    nothing, and says that no live record was found and that no default port is assumed."""
    ended = _an_ended_pid()
    gateway = _Gateway()
    try:
        port = await gateway.start()
        await _the_owner_saves_the_fact(home, port)
        _record(home, port, ended)
        async with _a_tool_server(home, level, None, tmp_path / "said.txt") as tool:
            text = await _recalled(tool, 2)
        assert "no live gateway record at" in text, text
        assert "Refusing to assume the default port" in text, text
        assert _FACT not in text
    finally:
        await gateway.stop()


# closest: test_a_record_whose_gateway_has_ended_is_refused_and_says_so; not extended because that one shows the record is refused, and this one that without the pid check its port is taken, so that one can fail  # noqa: E501
def test_planted_red_without_the_pid_check_the_ended_gateways_port_is_taken(home, monkeypatch):
    """🔴 The planted red: with ``gateway_base.pid_is_alive`` taken away, the record of a gateway
    that has ended names the port a tool server handed none calls."""
    _record(home, 43210, _an_ended_pid())
    assert gateway_base.live_port() is None
    monkeypatch.setattr(gateway_base, "pid_is_alive", lambda pid: True)
    assert gateway_base.resolve_port() == 43210
