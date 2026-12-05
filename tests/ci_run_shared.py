"""What the CI runner's two test modules share: the jobs they start, the runner in a child of its
own, and how each finds what a job left.

The quick module: ``tests/test_ci_run.py``, which reads a job's time, its stop and its watch on a
clock and a process group of its own. The deep module:
``tests/test_ci_run_stops_real_process_groups.py``, which reads them on real processes and the
real clock.

This module sits beside the suite so that neither test module imports the other.
"""

from __future__ import annotations

import contextlib
import json
import os
import pwd
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

from tools.ci import run

REPO = Path(__file__).resolve().parents[1]


PATH = os.environ["PATH"]


def _planted_real_home(monkeypatch, home: Path | str) -> None:
    """Make the user database name *home* as this account's home, for the test's duration."""
    real = pwd.getpwuid

    def planted(uid: int):
        fields = list(real(uid))
        fields[5] = str(home)
        return pwd.struct_passwd(fields)

    monkeypatch.setattr(pwd, "getpwuid", planted)


#: The home the user database names in every test here unless the test plants another: a folder
#: under the test's own, never made, so the runner's real-home check (j) never looks at the real
#: one. RUNNER's child plants the same.
_PLANTED_REAL_HOME = "the-real-home"


def _scratch(tmp_path: Path, name: str = "scratch") -> run.Scratch:
    return run.Scratch.create(tmp_path / name)


def _run(
    tmp_path: Path, argv: list[str], *, scratch: run.Scratch | None = None, **kw
) -> run.Result:
    scratch = scratch or _scratch(tmp_path)
    kw.setdefault("timeout", 60.0)
    return run.run_job(argv, cwd=tmp_path, scratch=scratch, path=PATH, **kw)


def _gone(pgid: int) -> bool:
    """Whether no process is left running in group *pgid*. A killed job's child is reaped by
    the system, not by the runner, so this polls for that briefly rather than taking one look.
    On macOS a group whose processes have all exited, but are not reaped yet, answers EPERM."""
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except (ProcessLookupError, PermissionError):
            return True
        time.sleep(0.05)
    return False


def _kill_group(pgid: int) -> None:
    """Kill what is left of a job's group the test started, if the runner left any of it."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)


#: A job that starts a child of its own, says both pids, and waits to be stopped.
BLOCKED = (
    "import os, signal, subprocess, sys\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import signal; signal.pause()'])\n"
    "print('ready', os.getpid(), child.pid, flush=True)\n"
    "signal.pause()\n"
)


#: BLOCKED, with the job and its child both ignoring SIGTERM.
DEAF = BLOCKED.replace(
    "import os, signal, subprocess, sys\n",
    "import os, signal, subprocess, sys\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n",
)


#: The runner in a child interpreter, so the test can signal it the way a terminal would. Its
#: arguments: the repository, the run's folder, the job's argv and run_job's keywords as JSON,
#: then, optionally, when the runner signals itself and with which signal: ``started`` as Popen
#: returns the job, ``ended`` as the runner kills what is left of the group of a job that ended.
#: Its user database names ``the-real-home`` under the run's folder (:data:`_PLANTED_REAL_HOME`).
RUNNER = """\
import json, os, pwd, signal, subprocess, sys, time
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from tools.ci import run

base, argv, kw = Path(sys.argv[2]), json.loads(sys.argv[3]), json.loads(sys.argv[4])
_entry = pwd.getpwuid
pwd.getpwuid = lambda uid: pwd.struct_passwd(
    [*_entry(uid)[:5], str(base / "the-real-home"), *_entry(uid)[6:]]
)
when, signum = (sys.argv[5], int(sys.argv[6])) if len(sys.argv) > 6 else (None, 0)
if when == "started":
    class Started(subprocess.Popen):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            print("started", self.pid, flush=True)
            os.kill(os.getpid(), signum)
    subprocess.Popen = Started
elif when == "ended":
    killpg, fired = os.killpg, []
    def killpg_then_signal(pgid, sig):
        try:
            killpg(pgid, sig)
        finally:
            if sig == signal.SIGKILL and not fired:
                fired.append(sig)
                os.kill(os.getpid(), signum)
    os.killpg = killpg_then_signal
began = time.monotonic()
r = run.run_job(argv, cwd=base, scratch=run.Scratch.create(base / "scratch"),
                path=os.environ["PATH"], **kw)
print("result", r.code, f"{time.monotonic() - began:.2f}", *r.violations, sep="|", flush=True)
sys.exit(r.code)
"""


@contextlib.contextmanager
def _runner(
    tmp_path: Path,
    job: list[str],
    kw: dict[str, float],
    *,
    when: str | None = None,
    signum: int = 0,
    stdin: int | None = None,
) -> Iterator[tuple[subprocess.Popen[str], Path, list[int]]]:
    """Start RUNNER on *job*; yield it, the file its stdout and the job's go to (a file, not a
    pipe, so a process left behind can't hang the test on it), and a list the test adds the
    job's group to. Afterwards whatever the runner left of the group, and the runner, are
    killed."""
    out = tmp_path / "runner.out"
    extra = [when, str(int(signum))] if when else []
    with open(out, "w") as sink:
        runner = subprocess.Popen(
            [sys.executable, "-c", RUNNER, str(REPO), str(tmp_path), json.dumps(job)]
            + [json.dumps(kw), *extra],
            stdout=sink,
            stdin=stdin,
            text=True,
        )
    groups: list[int] = []
    try:
        yield runner, out, groups
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait()
        for pgid in groups:
            _kill_group(pgid)


def _line(out: Path, first: str, seconds: float = 30.0) -> list[str]:
    """The first line in *out* whose first word is *first*, split into words."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        for line in out.read_text().splitlines():
            if line.split(" ", 1)[0] == first:
                return line.split()
        time.sleep(0.05)
    raise AssertionError(f"no {first!r} line in {out.read_text()!r}")


def _result(out: Path) -> tuple[int, float, list[str]]:
    """The runner's result line: its code, how long run_job took, and the violations."""
    for line in out.read_text().splitlines():
        if line.startswith("result|"):
            _, code, took, *violations = line.split("|")
            return int(code), float(took), violations
    raise AssertionError(f"the runner wrote no result: {out.read_text()!r}")
