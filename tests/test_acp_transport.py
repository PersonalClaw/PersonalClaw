"""Tests for AcpProcess (acp/transport.py) — the shared ACP subprocess + stdio
transport. Driven against a fake process (no real spawn) except where a helper is
pure. Complements test_acp_client.py, which exercises the transport through the
client's delegating methods."""

from __future__ import annotations

from collections import deque
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw.acp.errors import AcpError, AcpProcessDied
from personalclaw.acp.transport import AcpProcess


def _mk(**kw) -> AcpProcess:
    return AcpProcess(
        command=kw.pop("command", ["/bin/echo"]), work_dir=kw.pop("work_dir", "/tmp"), **kw
    )


async def _spawned_env(transport: AcpProcess) -> dict:
    """Spawn *transport* against a mocked subprocess and return the env dict it passed
    to ``create_subprocess_exec`` (the env-building the transport owns)."""
    with (
        # The OS-sandbox wrap lives behind the ``none`` sandbox provider, which reads
        # ``sandbox.wrap_argv`` when it wraps. The transport composes it via
        # resolve_provider("none").wrap(...); the final launch is still create_subprocess_exec.
        patch("personalclaw.sandbox.wrap_argv", return_value=(["/bin/echo"], None)),
        patch("asyncio.create_subprocess_exec", new_callable=AsyncMock) as mock_exec,
        patch("personalclaw.session._track_pid"),
        patch("personalclaw.session._track_session_pid"),
    ):
        proc = MagicMock()
        proc.pid = 12345
        proc.returncode = None
        # Give stderr an awaitable readline that immediately signals EOF so the
        # background _drain_stderr task exits cleanly (no 'MagicMock not awaitable').
        proc.stderr = MagicMock()
        proc.stderr.readline = AsyncMock(return_value=b"")
        mock_exec.return_value = proc
        await transport.spawn()
        call = mock_exec.call_args
        return call.kwargs.get("env") or call[1].get("env")


@pytest.mark.asyncio
async def test_spawn_env_has_session_key_and_channel(tmp_path):
    # env-building moved from AcpClient to the transport. The subprocess env
    # must carry PERSONALCLAW_SESSION_KEY + PERSONALCLAW_CHANNEL_ID when set.
    t = _mk(work_dir=tmp_path, session_key="test-key", channel_id="C0ABC123")
    env = await _spawned_env(t)
    assert env is not None
    assert env["PERSONALCLAW_SESSION_KEY"] == "test-key"
    assert env["PERSONALCLAW_CHANNEL_ID"] == "C0ABC123"


@pytest.mark.asyncio
async def test_spawn_env_omits_channel_when_absent(tmp_path):
    t = _mk(work_dir=tmp_path, session_key="k", channel_id=None)
    env = await _spawned_env(t)
    assert env is not None
    assert env["PERSONALCLAW_SESSION_KEY"] == "k"
    assert "PERSONALCLAW_CHANNEL_ID" not in env


@pytest.mark.asyncio
async def test_spawn_env_omits_session_key_when_absent(tmp_path):
    import os

    clean = {k: v for k, v in os.environ.items() if k != "PERSONALCLAW_SESSION_KEY"}
    with patch.dict(os.environ, clean, clear=True):
        t = _mk(work_dir=tmp_path, session_key=None, channel_id="C0ABC123")
        env = await _spawned_env(t)
    assert env is not None
    assert env["PERSONALCLAW_CHANNEL_ID"] == "C0ABC123"
    assert "PERSONALCLAW_SESSION_KEY" not in env


@pytest.mark.asyncio
async def test_spawn_routes_through_sandbox_provider_handle(tmp_path):
    """Spawn resolves the named sandbox provider and launches via handle.exec — the
    inline wrap_argv/create_subprocess_limited pair is gone. A fake provider proves the seam."""
    from unittest.mock import AsyncMock, MagicMock, patch

    fake_proc = MagicMock()
    fake_proc.pid = 4242
    fake_proc.returncode = None
    fake_proc.stderr = MagicMock()
    fake_proc.stderr.readline = AsyncMock(return_value=b"")

    handle = MagicMock()
    handle.argv = ["/bin/echo", "wrapped"]
    handle.exec = AsyncMock(return_value=fake_proc)
    provider = MagicMock()
    provider.wrap = MagicMock(return_value=handle)

    t = _mk(work_dir=tmp_path, sandbox="container-tier")
    with (
        patch("personalclaw.sandbox_providers.resolve_provider", return_value=provider) as resolve,
        patch("personalclaw.session._track_pid"),
        patch("personalclaw.session._track_session_pid"),
    ):
        await t.spawn()

    resolve.assert_called_once_with("container-tier")
    # The spec carried the OS mode + the session_host ceiling profile.
    spec = provider.wrap.call_args.args[0]
    assert spec.mode == "auto"
    assert spec.profile == "session_host"
    handle.exec.assert_awaited_once()
    assert t.pid == 4242


def test_liveness_before_spawn():
    t = _mk()
    assert t.is_alive() is False
    assert t.exit_code is None
    assert t.is_responsive() is False  # not alive → not responsive


def test_touch_refreshes_activity():
    t = _mk()
    before = t.last_activity
    t.touch()
    assert t.last_activity >= before


@pytest.mark.asyncio
async def test_write_requires_running_process():
    t = _mk()
    with pytest.raises(AcpError, match="not running"):
        await t.write("{}\n")


@pytest.mark.asyncio
async def test_write_broken_pipe_raises_process_died():
    t = _mk()
    proc = MagicMock()
    proc.returncode = None
    proc.stdin = MagicMock()
    proc.stdin.write = MagicMock(side_effect=BrokenPipeError("gone"))
    proc.stdin.drain = AsyncMock()
    t._process = proc
    with pytest.raises(AcpProcessDied):
        await t.write("{}\n")


@pytest.mark.asyncio
async def test_write_stamps_activity_and_frames():
    t = _mk()
    proc = MagicMock()
    proc.returncode = None
    written: list[bytes] = []
    proc.stdin = MagicMock()
    proc.stdin.write = lambda b: written.append(b)
    proc.stdin.drain = AsyncMock()
    t._process = proc
    before = t.last_activity
    await t.write('{"x":1}\n')
    assert written == [b'{"x":1}\n']
    assert t.last_activity >= before


@pytest.mark.asyncio
async def test_readline_requires_running_process():
    t = _mk()
    with pytest.raises(AcpError, match="not running"):
        await t.readline()


@pytest.mark.asyncio
async def test_readline_returns_line():
    t = _mk()
    proc = MagicMock()
    proc.returncode = None
    proc.stdout = MagicMock()
    proc.stdout.readline = AsyncMock(return_value=b'{"ok":true}\n')
    t._process = proc
    assert await t.readline() == b'{"ok":true}\n'


def test_stderr_tail_redacts():
    t = _mk()
    t._stderr_lines = deque(["boom key=AKIAIOSFODNN7EXAMPLE"])
    tail = t.stderr_tail()
    assert "AKIAIOSFODNN7EXAMPLE" not in tail
    assert "boom" in tail


def test_stderr_tail_empty():
    assert _mk().stderr_tail() == ""


@pytest.mark.asyncio
async def test_kill_noop_when_no_process():
    await _mk().kill()  # must not raise


def _killable(started_now: int) -> tuple[AcpProcess, MagicMock, dict]:
    """A transport whose process 4321 was recorded at spawn as started at 777 and leading group
    4321, and a process table where pid 4321 now runs a process that started at *started_now*."""
    from personalclaw import process_facts

    t = _mk()
    proc = MagicMock()
    proc.returncode = None
    proc.stdin = proc.stdout = proc.stderr = MagicMock()
    proc.wait = AsyncMock(return_value=0)
    t._process = proc
    t._pid = 4321
    t._pgid = 4321
    t._start_time = 777
    t._child_pids = {}
    table = {4321: process_facts.Process(pid=4321, ppid=1, pgid=4321, uid=0, started=started_now)}
    return t, proc, table


@pytest.mark.asyncio
async def test_kill_sigterm_then_sweeps_escaped():
    import signal

    t, proc, table = _killable(777)
    with (
        patch("personalclaw.process_facts.processes", return_value=table),
        patch("personalclaw.process_facts.process", side_effect=table.get),
        patch("os.getpgrp", return_value=1),
        patch("os.killpg") as killpg,
        patch("personalclaw.acp.transport._kill_escaped_children") as sweep,
    ):
        await t.kill()
    killpg.assert_called_once_with(4321, signal.SIGTERM)
    proc.send_signal.assert_not_called()
    sweep.assert_called_once_with({}, pgid=4321, root_pid=4321, root_start=777)


@pytest.mark.asyncio
async def test_kill_signals_no_group_its_process_is_not_shown_to_lead():
    """The group number recorded at spawn is signalled only while a process recorded with its
    start is still in that group; otherwise only the process's own handle is signalled."""
    import signal

    t, proc, table = _killable(778)
    with (
        patch("personalclaw.process_facts.processes", return_value=table),
        patch("personalclaw.process_facts.process", side_effect=table.get),
        patch("os.getpgrp", return_value=1),
        patch("os.killpg") as killpg,
        patch("personalclaw.acp.transport._kill_escaped_children") as sweep,
    ):
        await t.kill()
    killpg.assert_not_called()
    proc.send_signal.assert_called_once_with(signal.SIGTERM)
    sweep.assert_called_once_with({}, pgid=4321, root_pid=4321, root_start=777)


def test_teardown_clears_and_unlinks(tmp_path):
    from personalclaw.sandbox_providers.none import _NoneHandle

    t = _mk()
    proc = MagicMock()
    proc.stdin = proc.stdout = proc.stderr = MagicMock()
    t._process = proc
    sb = tmp_path / "sandbox.sb"
    sb.write_text("profile")
    # The sandbox temp file is owned by the provider handle; teardown() delegates to
    # handle.cleanup() to unlink it.
    t._sandbox_handle = _NoneHandle(["/bin/echo"], "none", None, str(sb))
    t._child_pids = {123: None}
    with (
        patch("personalclaw.session._untrack_child_pids"),
        patch("personalclaw.session._untrack_pid"),
        patch("personalclaw.session._untrack_session_pid"),
    ):
        t.teardown()
    assert t._process is None
    assert t.pid is None
    assert t._child_pids == {}
    assert not sb.exists()  # sandbox temp unlinked


def test_get_child_pids_none_and_missing():
    from personalclaw.acp.transport import _get_child_pids

    assert _get_child_pids(None) == []
    assert _get_child_pids(999999) == []


def test_recursive_children(monkeypatch):
    import personalclaw.acp.transport as tmod
    from personalclaw.acp.transport import _get_child_pids

    tree = {1000: [2000, 3000], 2000: [4000], 3000: [5000]}
    monkeypatch.setattr(tmod, "_direct_children", lambda pid: tree.get(pid, []))
    assert _get_child_pids(1000) == [2000, 4000, 3000, 5000]
