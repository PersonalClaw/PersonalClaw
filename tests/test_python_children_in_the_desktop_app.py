"""Every child PersonalClaw starts with its own interpreter is one the desktop app can start.

In the desktop app ``sys.executable`` is the frozen bundle's executable, whose entry script is the
CLI. A child started as an interpreter would start it (``<sys.executable> -m …``, ``-c …``, a
script path) reached that CLI's parser and exited at once with a usage error: a restart's new
gateway, ``personalclaw restart``'s and ``personalclaw run``'s gateways, the update's agent-config
refresh, and the resource-ceiling shim in front of every tool command, MCP server, app backend and
worker the gateway starts.

So there are two ways a child starts, and each call site takes one:

* **this install's CLI**, through ``self_update.cli_argv`` (the bundle's executable, or this
  interpreter's ``-m personalclaw``), and nowhere else;
* **one of the package's own child modules** through ``self_update.python_child_argv``
  (``<sys.executable> -P -m <module>``), which the bundle's entry script runs the way
  ``python -m`` does, for exactly the modules ``_frozen_child.CHILD_MODULES`` declares (and which
  the bundle therefore carries).

From an interpreter every one of them carries ``-P``: ``-m`` alone puts the child's working folder
first on its import path, so a folder holding a ``personalclaw`` package (a checkout's ``src/``,
any project with one at its top) ran its own code in place of this install's, and in the folder an
agent works in, ahead of the sandbox the ceiling shim then starts.

What is left needs a real Python interpreter, which the desktop app does not have, and is named
below with the reason and where the desktop app refuses it before it starts (``python_children``,
whose sentence each refusal says; ``test_the_desktop_app_refuses_python_children`` holds each
one to it), or why the desktop app never reaches it. The census is an AST walk over every list or
tuple whose first item is ``sys.executable``, and every call of ``python_child_argv``: a new one
reds :func:`test_every_interpreter_child_is_classified` until its author says which kind it is.
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from python_children_in_the_desktop_app_shared import _REPO, _declared

from personalclaw import self_update
from personalclaw.cli import build_parser


def test_every_declared_module_is_a_module_of_the_package():
    missing = [module for module in _declared() if importlib.util.find_spec(module) is None]
    assert not missing, missing


@pytest.mark.timeout(40)
def test_the_bundle_carries_every_declared_module():
    """Nothing imports them, so the bundle has them only because the spec asks for every module
    the package names (``backend_bundle_manifest.by_name_modules``), these among them."""
    spec = importlib.util.spec_from_file_location(
        "backend_bundle_manifest", _REPO / "scripts" / "backend_bundle_manifest.py"
    )
    assert spec and spec.loader
    manifest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(manifest)
    missing = set(_declared()) - set(manifest.by_name_modules(_REPO))
    assert not missing, sorted(missing)
    assert "manifest.by_name_modules()" in (_REPO / "personalclaw-backend.spec").read_text(
        encoding="utf-8"
    )


class TestTheEntryRunsOnlyDeclaredModules:
    def test_a_declared_module_is_run(self):
        from personalclaw import _frozen_child

        argv = ["/app/personalclaw-backend", "-m", "personalclaw._spawn_exec_shim", "{}", "--", "x"]
        assert _frozen_child.child_module(argv) == "personalclaw._spawn_exec_shim"

    @pytest.mark.parametrize(
        "argv",
        [
            ["/app/personalclaw-backend", "gateway", "--port", "auto"],
            ["/app/personalclaw-backend", "-m", "personalclaw", "gateway"],
            ["/app/personalclaw-backend", "-m", "os"],
            ["/app/personalclaw-backend", "-c", "pass"],
            ["/app/personalclaw-backend", "-m"],
            ["/app/personalclaw-backend"],
        ],
    )
    def test_anything_else_is_the_clis_to_decide(self, argv):
        from personalclaw import _frozen_child

        assert _frozen_child.child_module(argv) is None


#: Python code that runs the package's entry script as the frozen bundle runs it, with the command
#: line it is given.
_THE_BUNDLE = (
    "import runpy, sys\n"
    "sys.frozen = True\n"
    "sys.argv = [sys.executable, *sys.argv[1:]]\n"
    "runpy.run_module('personalclaw', run_name='__main__')\n"
)


def _frozen_entry(
    tmp_path: Path,
    *args: str,
    env: dict[str, str] | None = None,
    stdin: str = "",
    prelude: str = "",
) -> subprocess.CompletedProcess[str]:
    """Run the package's entry script as the frozen bundle runs it: as ``__main__``, in a process
    that reads as frozen, with ``sys.executable`` first on its command line and *args* after it,
    and *stdin* on its standard input, after the code *prelude*. A scratch home, and the shim's
    own environment otherwise, so nothing reaches the real one."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home),
        "PERSONALCLAW_HOME": str(home / ".personalclaw"),
        # The package this test imports, where a path names it, and not another install's.
        **({"PYTHONPATH": os.environ["PYTHONPATH"]} if "PYTHONPATH" in os.environ else {}),
        **(env or {}),
    }
    return subprocess.run(
        [sys.executable, "-c", prelude + _THE_BUNDLE, *args],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
        cwd=str(tmp_path),
    )


def test_the_frozen_entry_runs_the_ceiling_shim_like_python_dash_m(tmp_path):
    """🔴 The shim fronts every tool command, MCP server, app backend and worker. Frozen, its
    command line used to reach the CLI's parser, which refused it (exit 2), so none started."""
    done = _frozen_entry(
        tmp_path,
        "-m",
        "personalclaw._spawn_exec_shim",
        '{"limits": {}, "oom_score_adj": null}',
        "--",
        "/bin/echo",
        "the child ran",
    )
    assert (done.returncode, done.stdout) == (0, "the child ran\n"), done.stderr


def test_the_frozen_entry_runs_the_content_scan_child_like_python_dash_m(tmp_path):
    """Every upload, Knowledge write and artifact save waits for a scan's child: in the desktop
    app it is the bundle running the scan's module, and it answers the verdict on its stdout."""
    done = _frozen_entry(
        tmp_path,
        "-m",
        "personalclaw.uploads.scan_child",
        stdin="Shopping list for Saturday: eggs, flour, apples.\n",
    )
    assert (done.returncode, done.stdout) == (0, '{"dangerous": false}\n'), done.stderr


#: Records, in the child, each ``os.setsid`` and each ``os.close`` above 2, and writes them on
#: its stderr as it ends.
_STEPS_RECORDED = (
    "import atexit, os, sys\n"
    "steps = []\n"
    "real_close, real_setsid = os.close, os.setsid\n"
    "def close(fd):\n"
    "    if fd > 2:\n"
    "        steps.append(['close', fd])\n"
    "    return real_close(fd)\n"
    "def setsid():\n"
    "    steps.append(['setsid'])\n"
    "    return real_setsid()\n"
    "os.close, os.setsid = close, setsid\n"
    "atexit.register(lambda: sys.stderr.write('STEPS ' + repr(steps) + '\\n'))\n"
)


def test_the_frozen_entry_hands_the_scan_child_exactly_the_descriptors_it_names(tmp_path):
    """The gateway starts the scan's child naming the descriptors it inherits
    (``content_scan.start_argv``: ``<bundle> -m personalclaw.uploads.scan_child --close-fds
    5,9``). The bundle's entry takes the ``-m <module>`` pair off, so the child's first step gets
    exactly the descriptors named. Were the pair left on, the step would refuse its arguments, and
    every upload in the desktop app would come back unchecked."""
    from personalclaw import _frozen_child
    from personalclaw.uploads import content_scan, scan_child

    assert content_scan.CHILD_MODULE in _frozen_child.CHILD_MODULES
    done = _frozen_entry(
        tmp_path,
        "-m",
        content_scan.CHILD_MODULE,
        *scan_child.close_args([5, 9]),
        stdin="Shopping list for Saturday: eggs, flour, apples.\n",
        prelude=_STEPS_RECORDED,
    )
    assert (done.returncode, done.stdout) == (0, '{"dangerous": false}\n'), done.stderr
    (steps,) = [line for line in done.stderr.splitlines() if line.startswith("STEPS ")]
    assert steps == "STEPS [['setsid'], ['close', 5], ['close', 9]]", steps


#: A launch's own command, given its lock and the name of the variable that holds its name: it
#: tries to take the lock, and prints its name and whether the lock was already held.
_TRIES_ITS_LOCK = (
    "import fcntl, os, sys\n"
    "fd = os.open(sys.argv[1], os.O_RDWR)\n"
    "try:\n"
    "    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
    "except BlockingIOError:\n"
    "    print(os.environ[sys.argv[2]], 'holds its lock')\n"
    "else:\n"
    "    print(os.environ[sys.argv[2]], 'runs without its lock')\n"
)


# closest: test_the_frozen_entry_runs_the_ceiling_shim_like_python_dash_m (this file); not extended because that one runs the shim, and this one the lock's module, which holds a lock for what it becomes  # noqa: E501
def test_the_frozen_entry_takes_a_launchs_lock_and_becomes_the_launch(tmp_path):
    """Every sandboxed launch starts through ``_launch_lock``, which in the desktop app is the
    bundle running that module: the command runs in its place with the launch's lock held and the
    launch's name in its environment, and the lock is free once it ends."""
    import fcntl

    from personalclaw import _frozen_child, owner_only

    assert "personalclaw._launch_lock" in _frozen_child.CHILD_MODULES
    lock = tmp_path / "launch.lock"
    lock.touch(mode=0o600)
    done = _frozen_entry(
        tmp_path,
        "-m",
        "personalclaw._launch_lock",
        str(lock),
        "launch-7",
        "--",
        sys.executable,
        "-c",
        _TRIES_ITS_LOCK,
        str(lock),
        owner_only.AUDIT_SPOOL_LAUNCH_ENV,
    )
    assert (done.returncode, done.stdout) == (0, "launch-7 holds its lock\n"), done.stderr
    with lock.open("r+") as ended:
        fcntl.flock(ended, fcntl.LOCK_EX | fcntl.LOCK_NB)


# closest: test_the_frozen_entry_takes_a_launchs_lock_and_becomes_the_launch (this file); not extended because that one starts at the lock, and this one at the shim, with an exit code to bring back  # noqa: E501
def test_the_shim_starts_a_launch_whose_exit_code_comes_back_through_its_lock(tmp_path):
    """A tool's sandboxed command starts twice in the desktop app: the bundle runs the ceiling
    shim, which starts the bundle again to take the launch's lock. The command it ends up as holds
    the lock, finds the launch's name in its environment, and ends the whole with its own code."""
    from personalclaw import owner_only

    lock = tmp_path / "launch.lock"
    lock.touch(mode=0o600)
    done = _frozen_entry(
        tmp_path,
        "-m",
        "personalclaw._spawn_exec_shim",
        '{"limits": {}, "oom_score_adj": null}',
        "--",
        sys.executable,
        "-c",
        _THE_BUNDLE,
        "-m",
        "personalclaw._launch_lock",
        str(lock),
        "launch-7",
        "--",
        sys.executable,
        "-c",
        _TRIES_ITS_LOCK + "sys.exit(7)\n",
        str(lock),
        owner_only.AUDIT_SPOOL_LAUNCH_ENV,
    )
    assert (done.returncode, done.stdout) == (7, "launch-7 holds its lock\n"), done.stderr


def test_what_the_shim_runs_gets_the_environment_it_was_given(tmp_path):
    """The bundle's bootloader sets its own ``_PYI_…`` variables before any Python runs (measured
    on a built bundle: its archive and its process level). The shim used to hand them on to every
    command it ran, past the child environment the gateway had built without them."""
    done = _frozen_entry(
        tmp_path,
        "-m",
        "personalclaw._spawn_exec_shim",
        '{"limits": {}, "oom_score_adj": null}',
        "--",
        "/usr/bin/env",
        env={"_PYI_ARCHIVE_FILE": "/app/personalclaw-backend", "_PYI_PARENT_PROCESS_LEVEL": "1"},
    )
    assert done.returncode == 0, done.stderr
    names = {line.split("=", 1)[0] for line in done.stdout.splitlines()}
    assert "PERSONALCLAW_HOME" in names, "the floor: the environment it was given reached it"
    assert not {n for n in names if n.startswith("_PYI_")}, sorted(names)


class TestTheBundleGivesBackItsEnvironment:
    def test_the_bootloaders_own_variables_go_and_nothing_else(self, monkeypatch):
        from personalclaw import _frozen_child

        monkeypatch.setenv("_PYI_ARCHIVE_FILE", "/app/personalclaw-backend")
        monkeypatch.setenv("_PYI_PARENT_PROCESS_LEVEL", "1")
        monkeypatch.setenv("PERSONALCLAW_INSTALL_KIND", "desktop")
        _frozen_child.restore_environment()
        assert not [name for name in os.environ if name.startswith("_PYI_")]
        assert os.environ["PERSONALCLAW_INSTALL_KIND"] == "desktop"

    def test_on_linux_the_library_path_it_replaced_goes_back(self, monkeypatch):
        from personalclaw import _frozen_child

        monkeypatch.setattr("sys.platform", "linux")
        monkeypatch.setattr("sys._MEIPASS", "/opt/PersonalClaw/backend/_internal", raising=False)
        monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/PersonalClaw/backend/_internal")
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", "/usr/local/lib")
        _frozen_child.restore_environment()
        assert os.environ["LD_LIBRARY_PATH"] == "/usr/local/lib"
        assert "LD_LIBRARY_PATH_ORIG" not in os.environ

    def test_on_linux_a_library_path_that_is_only_the_bundles_goes(self, monkeypatch):
        from personalclaw import _frozen_child

        monkeypatch.setattr("sys.platform", "linux")
        monkeypatch.setattr("sys._MEIPASS", "/opt/PersonalClaw/backend/_internal", raising=False)
        monkeypatch.setenv("LD_LIBRARY_PATH", "/opt/PersonalClaw/backend/_internal")
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
        _frozen_child.restore_environment()
        assert "LD_LIBRARY_PATH" not in os.environ

    def test_a_library_path_of_the_owners_own_is_left_alone(self, monkeypatch):
        from personalclaw import _frozen_child

        monkeypatch.setattr("sys.platform", "linux")
        monkeypatch.setattr("sys._MEIPASS", "/opt/PersonalClaw/backend/_internal", raising=False)
        monkeypatch.setenv("LD_LIBRARY_PATH", "/home/user/lib")
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
        _frozen_child.restore_environment()
        assert os.environ["LD_LIBRARY_PATH"] == "/home/user/lib"


def test_the_frozen_entry_still_refuses_what_is_not_declared(tmp_path):
    """The control: an interpreter's command line naming anything else is the CLI's, and its
    parser refuses it as it always has."""
    done = _frozen_entry(tmp_path, "-m", "personalclaw.cli")
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert "invalid choice: 'personalclaw.cli'" in done.stderr


class TestAModuleChildStartsInTheBundleAndAnInterpreter:
    def test_the_bundle_runs_it_as_its_entry_reads_it(self, frozen):
        """The entry runs a declared child only when ``-m`` is its first word
        (``_frozen_child.child_module``), and the bootloader puts no working folder on the path."""
        from personalclaw import _frozen_child

        argv = self_update.python_child_argv("personalclaw._spawn_exec_shim", "{}", "--", "x")
        assert argv == [frozen, "-m", "personalclaw._spawn_exec_shim", "{}", "--", "x"]
        assert _frozen_child.child_module(argv) == "personalclaw._spawn_exec_shim"

    def test_an_interpreter_runs_it_without_its_working_folder(self):
        argv = self_update.python_child_argv("personalclaw.evals.child", "cell.json")
        assert argv == [sys.executable, "-P", "-m", "personalclaw.evals.child", "cell.json"]


@pytest.fixture
def frozen(monkeypatch, tmp_path):
    """This process reads as the desktop app's frozen bundle, with an executable to name."""
    bundle = tmp_path / "personalclaw-backend"
    bundle.write_text("#!/bin/sh\n", encoding="utf-8")
    bundle.chmod(0o755)
    monkeypatch.setattr("sys.frozen", True, raising=False)
    monkeypatch.setattr("sys._MEIPASS", str(tmp_path / "_internal"), raising=False)
    monkeypatch.setattr("sys.executable", str(bundle))
    return str(bundle)


class TestASandboxedLaunchStartsInTheBundleAndAnInterpreter:
    """The desktop app has what macOS wraps a command with (``sandbox-exec``), so a sandboxed
    launch starts there too, and what starts it has to be a module the bundle runs."""

    LAUNCH = "0123456789abcdef0123456789abcdef"
    MODULE = "personalclaw._launch_lock"

    @pytest.fixture
    def wrap(self, monkeypatch):
        """Wraps a command as macOS does, with the profile and the launch's folder stood in."""
        from personalclaw import sandbox

        def _sandbox_exec(argv, level, **_):
            return ["/usr/bin/sandbox-exec", "-f", "/a/profile", *argv], "/a/profile"

        monkeypatch.setattr(sandbox, "detect_backend", lambda **_: "sandbox-exec")
        monkeypatch.setattr(sandbox, "_make_a_launch", lambda: self.LAUNCH)
        monkeypatch.setattr(sandbox, "sandbox_exec_argv", _sandbox_exec)
        return lambda *argv: sandbox._wrapped(list(argv), "auto", network=True)[0]

    # closest: test_a_declared_module_is_run (this file); not extended because that one is given a written command line, and this one takes the one sandbox._wrapped builds  # noqa: E501
    def test_the_bundle_runs_the_module_that_takes_its_lock(self, frozen, wrap):
        from personalclaw import _frozen_child, sandbox

        argv = wrap("/bin/echo", "hi")
        assert argv[0] == frozen
        assert _frozen_child.child_module(argv) == self.MODULE
        assert argv[4:6] == [self.LAUNCH, "--"]
        assert argv[6:] == ["/usr/bin/sandbox-exec", "-f", "/a/profile", "/bin/echo", "hi"]
        assert sandbox.held_launch(argv) == self.LAUNCH

    # closest: test_the_bundle_runs_the_module_that_takes_its_lock (this file); not extended because that one is the bundle's form, and this one an interpreter's  # noqa: E501
    def test_an_interpreter_runs_it_by_its_path_and_loads_nothing_else(self, wrap):
        from personalclaw import sandbox

        argv = wrap("/bin/echo", "hi")
        locker = os.path.join(os.path.dirname(os.path.abspath(sandbox.__file__)), "_launch_lock.py")
        assert argv[:4] == [sys.executable, "-I", "-S", locker]
        assert argv[5:7] == [self.LAUNCH, "--"]
        assert argv[7:] == ["/usr/bin/sandbox-exec", "-f", "/a/profile", "/bin/echo", "hi"]
        assert sandbox.held_launch(argv) == self.LAUNCH

    # closest: test_the_bundle_runs_the_module_that_takes_its_lock (this file); not extended because that one reads a launch back, and this one is given shapes that hold none  # noqa: E501
    @pytest.mark.parametrize(
        "rest",
        [
            ["-m", "personalclaw._spawn_exec_shim", "/a/lock", LAUNCH, "--", "/bin/echo"],
            ["-P", "-m", MODULE, "/a/lock", LAUNCH, "--", "/bin/echo"],
            ["-m", MODULE, "/a/lock", LAUNCH, "/bin/echo", "--"],
            ["-m", MODULE, "/a/lock", LAUNCH, "--"],
        ],
        ids=["another module", "another flag first", "no dashes after the name", "no command"],
    )
    def test_what_only_looks_like_it_holds_no_launch(self, rest):
        from personalclaw import sandbox

        assert sandbox.held_launch(["/app/personalclaw-backend", *rest]) == ""


def _accepted(argv: list[str], bundle: str) -> str:
    """*argv* starts the bundle and its CLI parser accepts the rest; returns the subcommand."""
    assert argv[0] == bundle, argv
    return build_parser().parse_args(argv[1:]).command  # a usage error raises SystemExit(2)


class TestEveryCliChildStartsInTheBundle:
    def test_the_cli_is_the_bundle_itself(self, frozen):
        assert self_update.cli_argv() == [frozen]

    def test_an_interpreter_runs_it_as_a_module(self):
        assert self_update.cli_argv() == [sys.executable, "-P", "-m", "personalclaw"]

    def test_the_availability_probe(self, frozen):
        from personalclaw.providers import availability

        assert _accepted(availability.probe_argv(["some-app"]), frozen) == "availability-probe"

    def test_personalclaw_restarts_detached_gateway(self, frozen, tmp_path, monkeypatch):
        """🔴 ``personalclaw restart`` with no service spawned ``<bundle> -m personalclaw``."""
        from personalclaw import cli_server

        monkeypatch.setattr(cli_server, "config_dir", lambda: tmp_path)
        with patch("personalclaw.cli_server.subprocess.Popen") as popen:
            cli_server._spawn_detached_gateway(10123)
        assert _accepted(list(popen.call_args.args[0]), frozen) == "gateway"

    def test_personalclaw_runs_transient_gateway(self, frozen):
        """🔴 ``personalclaw run`` with no gateway running spawned ``<bundle> -m personalclaw``."""
        from personalclaw import cli_run

        with (
            patch(
                "personalclaw.cli_run.subprocess.Popen", side_effect=OSError("stop here")
            ) as popen,
            pytest.raises(OSError),
        ):
            cli_run.start_transient_gateway()
        assert _accepted(list(popen.call_args.args[0]), frozen) == "gateway"

    def test_the_updates_agent_config_refresh(self, frozen, tmp_path):
        """🔴 It ran ``<bundle> -m personalclaw setup --agent-only``."""
        from personalclaw import cli_server

        with patch("personalclaw.cli_server.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            cli_server._refresh_agent_config(str(tmp_path))
        assert _accepted(list(run.call_args.args[0]), frozen) == "setup"
