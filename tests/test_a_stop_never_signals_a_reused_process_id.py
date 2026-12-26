"""Stopping agents signals only the processes PersonalClaw started, never another program the
system has given one of their process ids since.

Each path that stops an agent CLI signals a pid it recorded earlier: the startup and periodic
cleanups read the agent pids the gateway wrote at each spawn, and a session's kill signals its
agent's process group and sweeps what ran below the agent and in that group. Once a process has
exited, the system may give its pid, and its group's number, to any other program of the same
user. So each entry now records when its process started, and a pid is signalled only while its
process started at that moment. An entry from an earlier release, with no start, is dropped
and never signalled.

Every process here is the test's own child, started by :func:`standins` and ended in its
``finally``. Each stand-in echoes what it reads, so a test can show it still runs; the ones an
agent sweep looks at carry ``claude`` only inside a name of this module's own.

Test list first: the closest existing tests are ``tests/test_pid_sweep_helpers.py``,
``tests/test_process_tree.py`` and ``tests/test_acp_transport.py``. They are not extended because
they replace ``os.kill`` and the process facts and own no process, so they cannot show that a real
process holding a recorded pid, with another start, is left running; they are quick, and these
start processes, so they are deep. ``personalclaw stop``'s refusals are in
``tests/test_stop_finds_its_gateway_without_lsof.py``, against a ``/proc`` of its own.
"""

from __future__ import annotations

import os
import secrets
import select
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw import process_facts, session_pid
from personalclaw.acp import transport

pytestmark = pytest.mark.deep

#: How long a stand-in may take to answer a line before the test reads it as gone.
_ANSWER_BOUND = 10.0

#: The stand-ins of the test that runs now, by pid: each one's handle and when it started.
_STANDINS: dict[int, tuple[subprocess.Popen[str], int]] = {}

#: A stand-in: it says it is ready, then echoes each line it reads until its stdin closes.
_ECHO = (
    "import sys\n"
    "print('ready', flush=True)\n"
    "for line in sys.stdin:\n"
    "    print(line, end='', flush=True)\n"
)


def _line(proc: subprocess.Popen[str]) -> str:
    """The next line *proc* writes, or ``""`` once it has exited or wrote none in the bound."""
    assert proc.stdout is not None
    ready, _, _ = select.select([proc.stdout], [], [], _ANSWER_BOUND)
    return proc.stdout.readline() if ready else ""


def _answers(proc: subprocess.Popen[str]) -> bool:
    """Whether *proc* still runs: it echoes the line it is sent."""
    assert proc.stdin is not None
    try:
        proc.stdin.write("still there?\n")
        proc.stdin.flush()
    except OSError:
        return False
    return _line(proc) == "still there?\n"


def _end(proc: subprocess.Popen[str]) -> None:
    """End a stand-in: its stdin closes, so it exits; one that does not is killed."""
    try:
        if proc.stdin is not None:
            proc.stdin.close()
    except OSError:
        pass
    try:
        proc.wait(timeout=_ANSWER_BOUND)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=_ANSWER_BOUND)
    if proc.stdout is not None:
        proc.stdout.close()


@pytest.fixture
def standins() -> Iterator[Callable[..., subprocess.Popen[str]]]:
    """Start a stand-in of this test's own, named ``pidreuse-standin-<tag>-<random>``, and end
    every one it started once the test is over."""
    started: list[subprocess.Popen[str]] = []

    def start(tag: str, **popen: Any) -> subprocess.Popen[str]:
        name = f"pidreuse-standin-{tag}-{secrets.token_hex(4)}"
        proc = subprocess.Popen(
            [sys.executable, "-c", _ECHO, name],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            **popen,
        )
        started.append(proc)
        assert _line(proc) == "ready\n", "the stand-in did not start"
        _STANDINS[proc.pid] = (proc, _started(proc))
        return proc

    try:
        yield start
    finally:
        _STANDINS.clear()
        for proc in started:
            _end(proc)


@pytest.fixture
def pid_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The agent pid files in *tmp_path*; this returns the one each spawn writes."""
    sessions = tmp_path / "session_pids.txt"
    monkeypatch.setattr(session_pid, "_session_pid_file_path", lambda: sessions)
    monkeypatch.setattr(session_pid, "_pid_file_path", lambda: tmp_path / "agent_pids.txt")
    return sessions


def _started(proc: subprocess.Popen[str]) -> int:
    found = process_facts.process(proc.pid)
    assert found is not None, "this host does not show when the stand-in started"
    return found.started


def _recorded_as_started_earlier(proc: subprocess.Popen[str]) -> None:
    """Track *proc*'s pid as an agent spawn does, for an agent that started a moment before
    *proc*: the recorded agent has exited, and the system has given its pid to *proc* since."""
    real = process_facts.process

    def earlier(pid: int) -> process_facts.Process | None:
        found = real(pid)
        if pid != proc.pid or found is None:
            return found
        return process_facts.Process(
            pid=pid, ppid=found.ppid, pgid=found.pgid, uid=found.uid, started=found.started - 1
        )

    with patch.object(process_facts, "process", side_effect=earlier):
        session_pid._track_session_pid(proc.pid)


def _is_a_standin(pid: int) -> bool:
    """Whether *pid* is still a stand-in this test started. The recorders below send a signal to
    nobody else, so a fault in what they are testing never reaches a process of the host's."""
    if pid not in _STANDINS:
        return False
    proc, started = _STANDINS[pid]
    found = process_facts.process(pid)
    return proc.poll() is None and found is not None and found.started == started


def _sigkills_to(pid: int) -> tuple[Callable[[int, int], None], list[int]]:
    """``os.kill`` for the stand-ins alone, recording each signal sent to *pid*. Any other pid is
    sent nothing, and a probe of one reads it as gone."""
    real = os.kill
    sent: list[int] = []

    def kill(target: int, sig: int) -> None:
        if target == pid:
            sent.append(sig)
        if _is_a_standin(target):
            real(target, sig)
        elif sig == 0:
            raise ProcessLookupError

    return kill, sent


def _group_signals_to(pgid: int) -> tuple[Callable[[int, int], None], list[int]]:
    """``os.killpg`` for the groups the stand-ins lead alone, recording each signal sent to group
    *pgid*."""
    real = os.killpg
    sent: list[int] = []

    def killpg(target: int, sig: int) -> None:
        if target == pgid:
            sent.append(sig)
        if _is_a_standin(target) and os.getpgid(target) == target != os.getpgrp():
            real(target, sig)

    return killpg, sent


def test_the_recorders_send_nothing_to_a_process_the_test_did_not_start() -> None:
    with patch("os.kill") as real_kill, patch("os.killpg") as real_killpg:
        kill, killed = _sigkills_to(os.getpid())
        killpg, group_killed = _group_signals_to(os.getpgrp())
        kill(os.getpid(), signal.SIGKILL)
        killpg(os.getpgrp(), signal.SIGKILL)
    assert killed == group_killed == [signal.SIGKILL]
    real_kill.assert_not_called()
    real_killpg.assert_not_called()


# ── the startup and periodic cleanups ─────────────────────────────────────────────────────────


def test_the_periodic_cleanup_signals_no_agent_pid_another_process_has_now(
    standins, pid_files
) -> None:
    other = standins("claude")
    _recorded_as_started_earlier(other)

    kill, sent = _sigkills_to(other.pid)
    with patch("os.kill", side_effect=kill):
        killed_or_dead, candidates = session_pid._periodic_pid_sweep(os.getpid(), set())
        session_pid._kill_confirmed_and_writeback(os.getpid(), candidates, killed_or_dead)

    assert signal.SIGKILL not in sent
    assert _answers(other), "a process that only has a recorded agent's pid was signalled"
    assert str(other.pid) not in pid_files.read_text(encoding="utf-8"), "the entry was kept"


def test_the_startup_cleanup_signals_no_agent_pid_another_process_has_now(
    standins, pid_files
) -> None:
    other = standins("claude")
    _recorded_as_started_earlier(other)
    lines = pid_files.read_text(encoding="utf-8").splitlines()

    kill, sent = _sigkills_to(other.pid)
    with patch("os.kill", side_effect=kill):
        # What the startup cleanup does with each entry of a gateway that has exited.
        session_pid._sweep_pid_entries(
            lines, should_skip_tagged=lambda _gw, _pid: False, should_skip_bare=lambda _pid: False
        )

    assert signal.SIGKILL not in sent
    assert _answers(other), "a process that only has a recorded agent's pid was signalled"


def test_an_entry_from_an_earlier_release_is_never_signalled(standins, pid_files) -> None:
    """Entries an earlier release wrote name no start, so nothing shows the pid's process now is
    the agent that was recorded: both of its shapes are dropped, unsignalled."""
    other = standins("claude")
    pid_files.write_text(f"{os.getpid()}:{other.pid}\n{other.pid}\n", encoding="utf-8")

    kill, sent = _sigkills_to(other.pid)
    with patch("os.kill", side_effect=kill):
        killed_or_dead, candidates = session_pid._periodic_pid_sweep(os.getpid(), set())
        session_pid._kill_confirmed_and_writeback(os.getpid(), candidates, killed_or_dead)
        session_pid._sweep_pid_entries(
            pid_files.read_text(encoding="utf-8").splitlines(),
            should_skip_tagged=lambda _gw, _pid: False,
            should_skip_bare=lambda _pid: False,
        )

    assert signal.SIGKILL not in sent
    assert _answers(other), "an entry with no start was signalled"
    assert pid_files.read_text(encoding="utf-8") == "", "an entry with no start was kept"


def test_the_agent_it_recorded_is_still_stopped(standins, pid_files) -> None:
    """The control: an entry whose pid is still the process it recorded is stopped as before."""
    agent = standins("claude")
    session_pid._track_session_pid(agent.pid)
    assert pid_files.read_text(encoding="utf-8").split() == [
        f"{os.getpid()}:{agent.pid}:{_started(agent)}"
    ]

    killed_or_dead, candidates = session_pid._periodic_pid_sweep(os.getpid(), set())
    assert session_pid._kill_confirmed_and_writeback(os.getpid(), candidates, killed_or_dead) == 1
    assert agent.wait(timeout=_ANSWER_BOUND) == -signal.SIGKILL
    assert pid_files.read_text(encoding="utf-8") == ""


# ── a session's kill ──────────────────────────────────────────────────────────────────────────


def _by_start_only(pid: int, expected_start: int | None = None) -> bool:
    """``transport._is_our_child`` without its program-name allowlist, which is another guard:
    the start is the one these tests are about."""
    return expected_start is not None and transport._get_start_time(pid) == expected_start


@pytest.mark.parametrize(
    "recorded", [False, True], ids=["no start was recorded", "an earlier start was recorded"]
)
def test_the_sweep_after_a_kill_scans_no_group_another_program_leads_now(
    standins, recorded
) -> None:
    """The agent and everything in its group have exited, and the system has given the agent's
    pid, its group's number too, to another program leading a group of its own."""
    leader = standins("group", process_group=0)
    member = standins("group", process_group=leader.pid)

    kill, sent = _sigkills_to(member.pid)
    with (
        patch.object(transport, "_is_our_child", side_effect=_by_start_only),
        patch("os.kill", side_effect=kill),
    ):
        start = {"root_start": _started(leader) - 1} if recorded else {}
        transport._kill_escaped_children({}, pgid=leader.pid, root_pid=leader.pid, **start)

    assert signal.SIGKILL not in sent, "a process in the recorded group was signalled"
    assert _answers(leader), "the group's leader was signalled"
    assert _answers(member), "a process in a group with the recorded number was signalled"


@pytest.mark.asyncio
async def test_a_kill_signals_no_group_another_program_leads_now(standins, tmp_path) -> None:
    """A kill of an agent that has just exited, whose pid and group number the system has
    given another program since: that program's group is never signalled, and neither is what
    runs in it."""
    leader = standins("group", process_group=0)
    member = standins("group", process_group=leader.pid)
    agent = transport.AcpProcess(command=["/bin/echo"], work_dir=str(tmp_path))
    handle = MagicMock()  # the exited agent's own handle, which signals no other process
    handle.returncode = None
    handle.stdin = handle.stdout = handle.stderr = MagicMock()
    handle.wait = AsyncMock(return_value=0)
    agent._process = handle
    agent._pid = agent._pgid = leader.pid
    agent._start_time = _started(leader) - 1  # the agent started a moment before the leader
    agent._child_pids = {}

    kill, sent = _sigkills_to(member.pid)
    killpg, group_sent = _group_signals_to(leader.pid)
    with (
        patch.object(transport, "_is_our_child", side_effect=_by_start_only),
        patch("os.kill", side_effect=kill),
        patch("os.killpg", side_effect=killpg),
    ):
        await agent.kill()

    assert group_sent == [], "the group with the agent's recorded number was signalled"
    assert signal.SIGKILL not in sent, "a process in that group was signalled"
    assert _answers(leader), "the group with the agent's recorded number was signalled"
    assert _answers(member), "a process in that group was signalled"
