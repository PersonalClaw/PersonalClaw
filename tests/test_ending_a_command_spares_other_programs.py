"""Ending a command never signals another program that has its process number by then.

A command leads a process group of its own, so its pid is the group's number too. Once it has
exited and been collected, and nothing is left in its group, the system may give that number to any
other program, which may lead a group of its own. A stop, a timeout and the record of what a
command left running can each come after that.

Test list first: the closest tests are ``tests/test_kill_timed_out_pipe_block.py``,
``tests/test_a_process_a_run_started_ends_with_the_run.py`` and, for the launcher,
``tests/test_sandbox_argv.py``. They are not extended because they start real processes, and only
the system decides when a number is given out again. Here no process is started and no signal is
sent: the process table and ``os.kill`` are the test's own.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import sys
import types
from typing import Any

import pytest

from personalclaw import cancellation, process_facts, run_processes
from personalclaw.sandbox import _build_launcher_script

pytestmark = pytest.mark.quick

#: The number the command had. No system gives out one this high.
NUMBER = 2**30

#: A process that is not this one's child: its parent is the system's first process.
ELSEWHERE = 1


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """The signals sent, each ``(target, signal)``; none leaves the test. A probe (signal 0) finds
    somebody there and is not listed."""
    signals: list[tuple[int, int]] = []

    def record(target: int, sig: int) -> None:
        if sig:
            signals.append((target, sig))

    monkeypatch.setattr(os, "killpg", record)
    monkeypatch.setattr(os, "kill", record)
    monkeypatch.setattr(os, "getpgid", lambda pid: pid)
    return signals


def _running(monkeypatch: pytest.MonkeyPatch, *parents: tuple[int, int]) -> None:
    """The process table: each ``(pid, parent)`` runs in the group with the command's number."""
    table = {
        pid: process_facts.Process(
            pid=pid, ppid=parent, pgid=NUMBER, uid=os.getuid(), started=1_000 + place
        )
        for place, (pid, parent) in enumerate(parents)
    }
    monkeypatch.setattr(process_facts, "processes", lambda: dict(table))
    monkeypatch.setattr(process_facts, "process", table.get)
    monkeypatch.setattr(process_facts, "environment_value", lambda _pid, _name: None)


class _Command:
    """A command's handle, whose wait never returns: something else holds its output open."""

    pid = NUMBER

    def __init__(self, returncode: int | None = None, *, exits_when_waited_for: bool = False):
        self.returncode = returncode
        self._exits = exits_when_waited_for

    async def wait(self) -> int:
        if self._exits:
            self.returncode = 0
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    def terminate(self) -> None:
        """The handle signals nothing once its process has been collected."""

    kill = terminate


# ── a command that ran out of time, or was stopped ───────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("returncode", "parent"),
    [
        pytest.param(0, os.getpid(), id="its number is another command's of this gateway"),
        pytest.param(None, ELSEWHERE, id="its handle does not say yet that it has exited"),
    ],
)
async def test_a_timeout_signals_no_group_that_has_the_commands_number_now(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[tuple[int, int]],
    returncode: int | None,
    parent: int,
) -> None:
    _running(monkeypatch, (NUMBER, parent))
    assert not await cancellation.kill_timed_out(_Command(returncode), grace=0.01)
    assert sent == []


@pytest.mark.asyncio
async def test_a_stop_sends_no_second_signal_once_the_command_has_exited(
    monkeypatch: pytest.MonkeyPatch, sent: list[tuple[int, int]]
) -> None:
    _running(monkeypatch, (NUMBER, os.getpid()))
    command = _Command(exits_when_waited_for=True)
    assert not await cancellation.terminate_and_reap(command, grace=0.01)
    assert sent == [(NUMBER, signal.SIGTERM)]


@pytest.mark.asyncio
async def test_a_command_still_running_is_killed_with_its_group(
    monkeypatch: pytest.MonkeyPatch, sent: list[tuple[int, int]]
) -> None:
    """The control: the command itself is there, so its whole group is killed as before."""
    _running(monkeypatch, (NUMBER, os.getpid()))
    await cancellation.kill_timed_out(_Command(), grace=0.01)
    assert sent == [(NUMBER, signal.SIGKILL)]


# ── what a command left running in its group ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("running", "ended"),
    [
        pytest.param(
            [(NUMBER, ELSEWHERE), (NUMBER + 1, NUMBER)], False, id="another program's group"
        ),
        pytest.param([(NUMBER + 1, ELSEWHERE)], True, id="a job the command left behind"),
        pytest.param([(NUMBER, os.getpid())], True, id="the command, which could not be ended"),
    ],
)
def test_a_run_ends_only_what_its_own_command_left_in_the_group(
    monkeypatch: pytest.MonkeyPatch,
    sent: list[tuple[int, int]],
    running: list[tuple[int, int]],
    ended: bool,
) -> None:
    _running(monkeypatch, *running)
    run_processes.note_group("this run", NUMBER)
    run_processes.sweep(lambda value: value == "this run", grace=0)
    assert set(sent) == ({(NUMBER, signal.SIGTERM), (NUMBER, signal.SIGKILL)} if ended else set())


# ── a stop that reaches the Linux sandbox's launcher ─────────────────────────────────────────


def test_the_launcher_passes_no_stop_on_once_its_command_has_been_collected(
    monkeypatch: pytest.MonkeyPatch, sent: list[tuple[int, int]]
) -> None:
    """The stop comes while the launcher removes its folder, the last thing it does. It still ends
    the way the stop asked."""
    launcher = types.ModuleType("launcher_under_test")
    exec(compile(_build_launcher_script("strict"), "launcher", "exec"), launcher.__dict__)
    monkeypatch.setitem(launcher.__dict__, "_load_libc", lambda: None)
    monkeypatch.setitem(launcher.__dict__, "_make_scratch", lambda: "")
    handlers: dict[int, Any] = {}
    monkeypatch.setattr(signal, "signal", handlers.__setitem__)
    monkeypatch.setattr(os, "fork", lambda: NUMBER)
    monkeypatch.setattr(os, "waitpid", lambda pid, _options: (pid, 0))
    monkeypatch.setattr(
        shutil, "rmtree", lambda *_, **__: handlers[signal.SIGTERM](signal.SIGTERM, None)
    )
    monkeypatch.setattr(sys, "argv", ["launcher", "a-command"])

    with pytest.raises(SystemExit):
        launcher.main()

    assert sent == [(os.getpid(), signal.SIGTERM)]
