"""Each wrapped launch leaves its unanswered security-log rows in its own folder of the spool,
and the gateway takes every row in once, from every launch's folder and from the spool itself.

A launch is started with its own folder named in its environment
(``owner_only.AUDIT_SPOOL_LAUNCH_ENV``), its sandbox shows it that folder alone, and the gateway
removes the folder once it is empty and the launch has ended (``sel_intake._end_launch``). The
fence itself is held in a real sandbox by ``test_the_home_fence_holds_its_names``.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys

import pytest

from personalclaw import sandbox
from personalclaw import sel as sel_module
from personalclaw import sel_intake
from personalclaw.config.loader import config_dir
from personalclaw.owner_only import AUDIT_SPOOL, AUDIT_SPOOL_LAUNCH_ENV, AUDIT_SPOOL_LOCKS

pytestmark = pytest.mark.quick


@pytest.fixture(autouse=True)
def _a_fresh_gateway(monkeypatch):
    """Each test starts in a home that is there, since a launch gets a folder in no other, with no
    row taken lately, outside any launch, and with no grace for an ended launch's empty folder."""
    config_dir()
    monkeypatch.setattr(sel_intake, "_TAKEN_IDS", type(sel_intake._TAKEN_IDS)())
    monkeypatch.delenv(AUDIT_SPOOL_LAUNCH_ENV, raising=False)
    monkeypatch.setattr(sel_intake, "_LAUNCH_GRACE", 0.0)


def _row(event_id: str) -> dict:
    return {
        "event_id": event_id,
        "timestamp": "2026-12-17T03:00:00+00:00",
        "event_type": "tool_invocation",
        "caller_identity": "dashboard:abc",
        "agent": "personalclaw",
        "source": "mcp",
        "operation": "skill_search",
        "outcome": "completed",
    }


def _spool() -> os.PathLike:
    return config_dir() / AUDIT_SPOOL


def _logged_ids() -> list[str]:
    log = config_dir() / "security_events.jsonl"
    if not log.exists():
        return []
    return [json.loads(line)["event_id"] for line in log.read_text().splitlines()]


def _spooled_in(launch: str, event_id: str, monkeypatch) -> None:
    monkeypatch.setenv(AUDIT_SPOOL_LAUNCH_ENV, launch)
    sel_module.spool_row(config_dir(), _row(event_id), process="mcp-core")
    monkeypatch.delenv(AUDIT_SPOOL_LAUNCH_ENV)


def _running(launch: str) -> int:
    """The launch's lock, held as its processes hold it while it runs."""
    fd = os.open(_spool() / AUDIT_SPOOL_LOCKS / launch, os.O_RDWR)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def _a_pid_that_is_gone() -> int:
    child = subprocess.Popen([sys.executable, "-I", "-S", "-c", "pass"])
    child.wait()
    return child.pid


# closest: test_the_spool_is_taken_in_once_signed_as_spooled (test_a_reported_security_row_is_signed_by_the_gateway.py); not extended because that one takes in the spool itself, and this one each launch's folder and its lock  # noqa: E501
def test_each_launchs_rows_go_to_its_own_folder_and_are_taken_once(monkeypatch):
    launches = [sandbox._make_a_launch() for _ in range(3)]
    assert all(launches) and len(set(launches)) == 3
    for launch in launches:
        _spooled_in(launch, f"{launch[:8]}-a", monkeypatch)
        _spooled_in(launch, f"{launch[:8]}-b", monkeypatch)
        assert len(os.listdir(_spool() / launch)) == 2
    live = _running(launches[0])
    try:
        assert sel_intake.take_in_spool() == 6
        assert sel_intake.take_in_spool() == 0
        assert sorted(_logged_ids()) == sorted(
            f"{launch[:8]}-{part}" for launch in launches for part in "ab"
        )
        # The running launch keeps its folder and its lock; the two that ended keep neither.
        assert (_spool() / launches[0]).is_dir()
        assert (_spool() / AUDIT_SPOOL_LOCKS / launches[0]).exists()
        for ended in launches[1:]:
            assert not (_spool() / ended).exists()
            assert not (_spool() / AUDIT_SPOOL_LOCKS / ended).exists()
    finally:
        os.close(live)
    sel_intake.take_in_spool()
    assert not (_spool() / launches[0]).exists()


# closest: test_each_launchs_rows_go_to_its_own_folder_and_are_taken_once; not extended because that one ends launches past the grace, and this one keeps an empty folder inside it  # noqa: E501
def test_a_launch_folder_younger_than_the_grace_is_kept(monkeypatch):
    monkeypatch.setattr(sel_intake, "_LAUNCH_GRACE", 3600.0)
    launch = sandbox._make_a_launch()
    assert sel_intake.take_in_spool() == 0
    assert (_spool() / launch).is_dir()


# closest: test_a_spooled_row_the_log_cannot_take_stays_for_the_next (test_a_reported_security_row_is_signed_by_the_gateway.py); not extended because that one keeps a row the log refused, and this one takes the claims a stopped gateway left  # noqa: E501
def test_a_gateway_that_stopped_mid_intake_loses_no_row_and_doubles_none(monkeypatch):
    launch = sandbox._make_a_launch()
    _spooled_in(launch, "taken-then-stopped", monkeypatch)
    _spooled_in(launch, "claimed-then-stopped", monkeypatch)
    folder = _spool() / launch
    gone = _a_pid_that_is_gone()
    for name in os.listdir(folder):
        os.rename(folder / name, folder / f"{sel_intake._CLAIMED}{gone}-{name}")
    # The stopped gateway had written the first row and not yet removed its file.
    first = next(
        name
        for name in os.listdir(folder)
        if json.loads((folder / name).read_text())["row"]["event_id"] == "taken-then-stopped"
    )
    spooled = json.loads((folder / first).read_text())
    event = sel_intake.event_of(spooled["row"], process="mcp-core", pid=7, session="", spooled=True)
    assert sel_intake.take(event)
    monkeypatch.setattr(sel_intake, "_TAKEN_IDS", type(sel_intake._TAKEN_IDS)())

    assert sel_intake.take_in_spool() == 1
    assert sorted(_logged_ids()) == ["claimed-then-stopped", "taken-then-stopped"]
    assert not folder.exists()


# closest: test_each_launchs_rows_go_to_its_own_folder_and_are_taken_once; not extended because that one makes every launch before the intake, and this one makes one during it  # noqa: E501
def test_a_launch_folder_made_during_an_intake_is_taken_by_the_next(monkeypatch):
    first = sandbox._make_a_launch()
    _spooled_in(first, "before", monkeypatch)
    made: list[str] = []
    real = sel_intake._take_launch

    def and_one_more(spool, name, run):
        if not made:
            made.append(sandbox._make_a_launch())
            _spooled_in(made[0], "during", monkeypatch)
        return real(spool, name, run)

    monkeypatch.setattr(sel_intake, "_take_launch", and_one_more)
    assert sel_intake.take_in_spool() == 1
    assert _logged_ids() == ["before"]
    assert sel_intake.take_in_spool() == 1
    assert sorted(_logged_ids()) == ["before", "during"]


# closest: test_the_spool_is_taken_in_once_signed_as_spooled (test_a_reported_security_row_is_signed_by_the_gateway.py); not extended because that one has the spool itself alone, and this one has a launch's folder beside it  # noqa: E501
def test_rows_in_the_spool_itself_are_still_taken(monkeypatch):
    sel_module.spool_row(config_dir(), _row("flat"), process="mcp-core")
    launch = sandbox._make_a_launch()
    _spooled_in(launch, "in-a-folder", monkeypatch)
    assert sel_intake.take_in_spool() == 2
    assert sorted(_logged_ids()) == ["flat", "in-a-folder"]


# closest: test_a_link_in_the_spool_is_neither_read_nor_followed (test_a_reported_security_row_is_signed_by_the_gateway.py); not extended because that one is the intake's read, and this one is where a row is written  # noqa: E501
@pytest.mark.parametrize("named", ["../elsewhere", "ABCDEF", "0" * 31, f"{'0' * 32}/x", ""])
def test_a_name_that_is_no_launchs_is_not_written_into(monkeypatch, named):
    monkeypatch.setenv(AUDIT_SPOOL_LAUNCH_ENV, named)
    written = sel_module.spool_row(config_dir(), _row("named"), process="mcp-core")
    assert written.parent == _spool()


# closest: test_each_launchs_rows_go_to_its_own_folder_and_are_taken_once; not extended because that one holds a launch's lock by hand, and this one through the wrap a launch runs in  # noqa: E501
def test_a_wrapped_launch_holds_its_lock_and_names_its_folder(monkeypatch):
    launch = sandbox._make_a_launch()
    wrapped = sandbox._held(["/bin/true"], launch)
    assert wrapped[:3] == [sys.executable, "-I", "-S"]
    assert wrapped[3].endswith(os.path.join("personalclaw", "_launch_lock.py"))
    lock = _spool() / AUDIT_SPOOL_LOCKS / launch
    assert os.path.realpath(wrapped[4]) == os.path.realpath(lock)
    assert wrapped[5:] == [launch, "--", "/bin/true"]
    assert sandbox._held(["/bin/true"], "") == ["/bin/true"]
    shown = subprocess.run(
        [*wrapped[:6], "--", sys.executable, "-I", "-S", "-c", _show(str(lock))],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(shown.stdout) == {"launch": launch, "held": True}
    # Once the launch has stopped, its lock is free.
    free = os.open(lock, os.O_RDWR)
    try:
        fcntl.flock(free, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        os.close(free)


def _show(lock: str) -> str:
    """Run by the launch: the folder its environment names, and whether its lock is held (a lock
    a fresh open in this process cannot take is held, here by the launch itself)."""
    return (
        "import fcntl, json, os\n"
        f"name = os.environ.get({AUDIT_SPOOL_LAUNCH_ENV!r}, '')\n"
        f"fd = os.open({lock!r}, os.O_RDWR)\n"
        "try:\n"
        "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "    held = False\n"
        "except OSError:\n"
        "    held = True\n"
        "print(json.dumps({'launch': name, 'held': held}))\n"
    )
