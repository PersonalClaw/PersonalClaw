"""A CI job's time, its stop and its watch, on real processes and the real clock.

Moved unchanged from ``tests/test_ci_run.py``, which reads each of these behaviours on a clock and
a process group of its own, in the quick tier. Here a real job runs past a real timeout, a real
group gets SIGTERM and then SIGKILL, and a real child takes its grace: each case waits whole
seconds and can race a loaded machine, which is deep. The runner's child runs
``tools/ci/run.py``, which ``tools/ci/security_gaps.py``'s ``REACHES`` names for this module.
"""

from __future__ import annotations

import os
import signal
import sys

import pytest
from ci_run_shared import (
    _PLANTED_REAL_HOME,
    BLOCKED,
    DEAF,
    _gone,
    _kill_group,
    _line,
    _planted_real_home,
    _result,
    _run,
    _runner,
)

from tools.ci import run

# Deep: real processes past real timeouts and graces.
pytestmark = [pytest.mark.security, pytest.mark.deep]


@pytest.fixture(autouse=True)
def _the_user_database_names_a_planted_home(tmp_path, monkeypatch):
    _planted_real_home(monkeypatch, tmp_path / _PLANTED_REAL_HOME)


# (h) a job past its time is red, its group is gone, and its watch looks on meanwhile

#: A job whose own process dies at once on SIGTERM, while its child, on SIGTERM, takes 0.3 s to
#: write the marker the job's first argument names before it exits.
CLEANING_CHILD = """\
import os, signal, subprocess, sys
child = subprocess.Popen([sys.executable, "-c", '''
import signal, sys, time
def clean_up(*_):
    time.sleep(0.3)
    open(sys.argv[1], "w").write("cleaned up")
    sys.exit(0)
signal.signal(signal.SIGTERM, clean_up)
print("armed", flush=True)
signal.pause()
''', sys.argv[1]], stdout=subprocess.PIPE, text=True)
child.stdout.readline()
print("ready", os.getpid(), child.pid, flush=True)
signal.pause()
"""


#: BLOCKED, with its pids written to the file its first argument names.
BLOCKED_WRITING_PIDS = BLOCKED.replace(
    "print('ready', os.getpid(), child.pid, flush=True)",
    "open(sys.argv[1], 'w').write(f'{os.getpid()} {child.pid}')",
)


#: A job that writes its pid to the file its first argument names and, on SIGTERM, writes
#: "terminated" to the file its second argument names before it exits.
MARKS_SIGTERM = (
    "import os, signal, sys\n"
    "def marked(*_):\n"
    "    open(sys.argv[2], 'w').write('terminated')\n"
    "    sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, marked)\n"
    "open(sys.argv[1], 'w').write(str(os.getpid()))\n"
    "signal.pause()\n"
)


#: A job that writes its pid to the file its first argument names, then runs for a second.
_A_SECOND = "import os, sys, time; open(sys.argv[1], 'w').write(str(os.getpid())); time.sleep(1)"


def _gone_now(pgid: int) -> bool:
    """One look: whether group *pgid* holds no process the test can signal."""
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):
        return True
    return False


def test_an_interrupted_job_that_ignores_sigterm_is_killed_after_the_grace(tmp_path):
    kw = {"timeout": 120.0, "grace": 0.5}
    with _runner(tmp_path, [sys.executable, "-c", DEAF], kw) as (runner, out, groups):
        job = int(_line(out, "ready")[1])
        groups.append(job)
        runner.send_signal(signal.SIGINT)
        assert runner.wait(timeout=30) == run.PARTIAL
        assert _result(out)[2] == ["interrupted by SIGINT"]
        assert _gone(job), "a process of the job's group outlived its SIGKILL"


def test_a_stopped_group_gets_the_grace_not_only_the_jobs_own_process(tmp_path):
    assert run.GRACE == 5.0, "docs/maintainers/ci.md says a group gets 5 seconds after SIGTERM"
    marker = tmp_path / "cleaned-up"
    job_argv = [sys.executable, "-c", CLEANING_CHILD, str(marker)]
    with _runner(tmp_path, job_argv, {"timeout": 120.0}) as (runner, out, groups):
        job = int(_line(out, "ready")[1])
        groups.append(job)
        runner.send_signal(signal.SIGINT)
        assert runner.wait(timeout=30) == run.PARTIAL
        assert marker.exists(), "the job's child got SIGKILL before it could clean up"
        assert _gone(job)


def test_a_job_past_its_time_is_red_and_its_group_is_killed(tmp_path):
    pids = tmp_path / "pids"
    job = [sys.executable, "-c", BLOCKED_WRITING_PIDS, str(pids)]
    result = _run(tmp_path, job, timeout=5.0, grace=0.5)
    assert result.code == run.RED
    assert result.violations == ("the job timed out after 5s",)
    job_pid = int(pids.read_text().split()[0])
    try:
        assert _gone(job_pid), "a process of the job's group (the job or its child) survived"
    finally:
        _kill_group(job_pid)


def test_before_stop_is_given_the_group_of_a_job_past_its_time_while_it_still_runs(tmp_path):
    pids = tmp_path / "pids"
    job = [sys.executable, "-c", BLOCKED_WRITING_PIDS, str(pids)]
    seen: list[tuple[int, bool]] = []

    def before_stop(pgid: int) -> None:
        seen.append((pgid, not _gone_now(pgid)))

    result = _run(tmp_path, job, timeout=3.0, grace=0.5, before_stop=before_stop)
    job_pid = int(pids.read_text().split()[0])
    try:
        assert seen == [(job_pid, True)], "before_stop never saw the live group"
        assert result.code == run.RED
        assert result.violations == ("the job timed out after 3s",)
        assert _gone(job_pid), "a process of the job's group outlived the stop"
    finally:
        _kill_group(job_pid)


def test_a_before_stop_that_raises_still_leaves_no_process_of_the_group(tmp_path):
    pids = tmp_path / "pids"
    job = [sys.executable, "-c", BLOCKED_WRITING_PIDS, str(pids)]

    def before_stop(pgid: int) -> None:
        raise OSError("the lister broke")

    with pytest.raises(OSError, match="the lister broke"):
        _run(tmp_path, job, timeout=3.0, grace=0.5, before_stop=before_stop)
    job_pid = int(pids.read_text().split()[0])
    try:
        assert _gone(job_pid), "a raising before_stop left the group running"
    finally:
        _kill_group(job_pid)


def test_a_before_stop_that_raises_is_followed_by_the_stop_sigterm_first(tmp_path):
    pids, marker = tmp_path / "pids", tmp_path / "terminated"
    job = [sys.executable, "-c", MARKS_SIGTERM, str(pids), str(marker)]

    def before_stop(pgid: int) -> None:
        raise OSError("the lister broke")

    with pytest.raises(OSError, match="the lister broke"):
        _run(tmp_path, job, timeout=3.0, grace=5.0, before_stop=before_stop)
    job_pid = int(pids.read_text())
    try:
        assert marker.read_text() == "terminated", "the group got SIGKILL with no SIGTERM first"
    finally:
        _kill_group(job_pid)


def test_watch_is_given_the_jobs_group_again_and_again_while_it_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "WATCH_S", 0.1)
    pid = tmp_path / "pid"
    seen: list[int] = []
    result = _run(tmp_path, [sys.executable, "-c", _A_SECOND, str(pid)], watch=seen.append)
    assert result.code == run.OK
    assert len(seen) >= 3 and set(seen) == {int(pid.read_text())}, seen


def test_a_watch_that_raises_is_said_once_and_the_job_runs_on(tmp_path, monkeypatch, capfd):
    monkeypatch.setattr(run, "WATCH_S", 0.1)
    calls: list[int] = []

    def watch(pgid: int) -> None:
        calls.append(pgid)
        raise OSError("the watch broke")

    result = _run(tmp_path, [sys.executable, "-c", _A_SECOND, str(tmp_path / "pid")], watch=watch)
    assert result.code == run.OK, result.violations
    assert len(calls) == 1
    err = capfd.readouterr().err
    assert err.count("run: the job's watch raised OSError: the watch broke") == 1, err


def test_a_job_that_ignores_sigterm_past_its_time_is_killed_after_the_grace(tmp_path):
    kw = {"timeout": 3.0, "grace": 0.5}
    with _runner(tmp_path, [sys.executable, "-c", DEAF], kw) as (runner, out, groups):
        job = int(_line(out, "ready")[1])
        groups.append(job)
        assert runner.wait(timeout=30) == run.RED, "the runner never killed the job"
        _, took, violations = _result(out)
        assert violations == ["the job timed out after 3s"]
        assert took < 3.0 + 0.5 + 5.0, took
        assert _gone(job), "a process of the job's group outlived its SIGKILL"


@pytest.mark.parametrize(
    ("ending", "first"),
    [("exits 1", "the job exited 1"), ("times out", "the job timed out after 3s")],
)
def test_a_job_that_made_the_real_homes_personalclaw_and_failed_is_named_for_both(
    tmp_path, monkeypatch, ending, first
):
    planted = tmp_path / "real-home"
    planted.mkdir()
    _planted_real_home(monkeypatch, planted)
    made = planted / ".personalclaw"
    then = {"exits 1": "sys.exit(1)", "times out": "signal.pause()"}[ending]
    job = [sys.executable, "-c", f"import os, signal, sys; os.makedirs({str(made)!r}); {then}"]

    result = _run(tmp_path, job, timeout=3.0, grace=0.5)

    assert result.code == run.RED, result
    assert result.violations == (
        first,
        f"the job made the real home's {made}, which was absent as it started",
    )


def test_a_job_stopped_past_its_time_reports_no_peak(tmp_path):
    result = _run(tmp_path, [sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
    assert result.code == run.RED
    assert result.peak_mb is None
