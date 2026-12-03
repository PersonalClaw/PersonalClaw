"""The open-file ceiling a tool child runs under is its hard limit too.

The ``tool`` profile set only the soft NOFILE limit and left the hard limit inherited, so anything
in the child's chain could raise the soft limit back up to it: an interpreter shim that lifts its
own limit (a version manager's ``python3``), a ``ulimit -n``, a ``setrlimit``, a runtime that raises
its own on start. Now both limits are the ceiling, and nothing past the shim can lift either; the
shim still clamps to an inherited hard limit below the ceiling, ``session_host`` and ``build``
still raise to the inherited hard limit, and ``sandbox.nofile = 0`` still turns the cap off.

Every number below is the child's own ``getrlimit``, read through the real cron and agent-shell
spawns.
"""

from __future__ import annotations

import json
import os
import resource
import stat
import sys
import textwrap
from pathlib import Path

import pytest

import personalclaw.schedule_script as ss
from personalclaw import _spawn_exec_shim as shim
from personalclaw import gateway_base
from personalclaw.sandbox import PROFILE_TOOL, ResourceCeilings

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="POSIX rlimits"),
    pytest.mark.quick,
]

_TIMEOUT = 90
#: Not any plausible host default, so a child reporting it can only have it from the ceiling.
_CEILING = 137


@pytest.fixture(autouse=True)
def _a_gateway_to_address(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(gateway_base.PORT_ENV, "7777")


@pytest.fixture
def capped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The live config's ``sandbox.nofile`` at the ceiling, read the way an operator sets it."""
    from personalclaw.config import loader as loader_mod

    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"sandbox": {"nofile": _CEILING, "max_pids": 0, "max_rss_mb": 0}}))
    monkeypatch.setattr(loader_mod, "config_path", lambda: cfg)
    return tmp_path


def _cron(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, body: str) -> dict:
    crons = tmp_path / "crons"
    crons.mkdir(exist_ok=True)
    monkeypatch.setattr(ss, "_crons_dir", lambda: crons)
    monkeypatch.setattr(ss, "validate_file_path", lambda p: p)
    script = crons / "limits.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    return ss.run_script_sandboxed(f"{script}:run", "script-job", "", timeout=_TIMEOUT)


#: A soft limit above the ceiling and below any host's hard limit: a raise to it succeeds unless
#: the hard limit is the ceiling, on every platform (an unlimited hard limit macOS refuses to
#: be raised to would make a raise to the hard limit itself prove nothing there).
_RAISED = 1000

#: A cron script that raises its own soft limit, then reports both limits and how many
#: descriptors it could open.
_RAISES_ITS_OWN = """
    import os
    import resource

    def run(ctx):
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (RAISED, hard))
        except (ValueError, OSError):
            pass
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        opened = []
        try:
            for _ in range(400):
                opened.append(os.open("/dev/null", os.O_RDONLY))
        except OSError:
            pass
        finally:
            for fd in opened:
                os.close(fd)
        return "%d|%d|%d" % (soft, hard, len(opened))
    """


def test_a_cron_child_that_raises_its_soft_limit_stays_at_the_ceiling(monkeypatch, capped):
    """🔴 Before: the hard limit was the parent's, so the raise took the child past the ceiling
    and it opened every descriptor it asked for."""
    r = _cron(monkeypatch, capped, _RAISES_ITS_OWN.replace("RAISED", str(_RAISED)))
    assert r["status"] == "ok", r
    soft, hard, opened = (int(n) for n in r["message"].split("|"))
    assert soft <= _CEILING and hard <= _CEILING, r["message"]
    assert opened < _CEILING, r["message"]


def test_a_python3_on_the_path_that_lifts_its_limit_before_the_interpreter_runs_changes_nothing(
    monkeypatch, capped
):
    """The shape that failed on this Mac: a ``python3`` earlier on PATH (a version manager's
    shim) that raises NOFILE as it starts, then execs the interpreter. 🔴 Before: the child
    reported the shim's number, not the ceiling."""
    bin_dir = capped / "bin"
    bin_dir.mkdir()
    surrogate = bin_dir / "python3"
    surrogate.write_text(
        f'#!/bin/sh\nulimit -S -n {_RAISED} 2>/dev/null\nexec "{sys.executable}" "$@"\n'
    )
    surrogate.chmod(surrogate.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    r = _cron(
        monkeypatch,
        capped,
        """
        import resource

        def run(ctx):
            return str(resource.getrlimit(resource.RLIMIT_NOFILE)[0])
        """,
    )
    assert r["status"] == "ok", r
    assert r["message"] == str(_CEILING), r["message"]


@pytest.mark.parametrize("raise_it", [f"ulimit -S -n {_RAISED} 2>/dev/null; ulimit -n"])
def test_an_agent_shell_command_that_raises_its_soft_limit_stays_at_the_ceiling(capped, raise_it):
    """The agent's own shell, through its spawn: a ``ulimit -n`` past the ceiling is refused.
    🔴 Before: it reached the number asked for."""
    import asyncio

    from personalclaw.agents.native.builtin_tools import NativeBuiltinToolProvider

    tools = NativeBuiltinToolProvider(capped, sandbox_mode="off")
    result = asyncio.run(tools.invoke("bash", {"command": raise_it}))
    assert result.success, result.error
    reported = str(result.output).strip().splitlines()[-1]
    assert reported.isdigit() and int(reported) <= _CEILING, result.output


def test_the_shim_gets_the_operator_s_ceilings_not_the_defaults(monkeypatch, tmp_path):
    """Only the shim sets the process limit, so a cron child reporting the operator's
    ``sandbox.max_pids`` proves the shim was handed the one read of the operator's ceilings
    (``ResourceCeilings.from_config``), never ``ResourceCeilings()``'s defaults (0, no limit).

    The ceiling asked for sits under both of this process's limits. An unprivileged child can't go
    above its hard limit (a macOS runner's is 1333, so 4000 came back as 1333), and macOS also
    holds the soft limit to ``kern.maxprocperuid`` (8000 on a Mac whose hard limit is 12000, so
    11999 came back as 8000). Under the soft limit, it is never what the child would inherit
    without the shim either."""
    from personalclaw.config import loader as loader_mod

    soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
    finite = [limit for limit in (soft, hard) if limit != resource.RLIM_INFINITY]
    pids = min(finite) - 1 if finite else 4000
    assert pids > 0, (soft, hard)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"sandbox": {"nofile": _CEILING, "max_pids": pids, "max_rss_mb": 0}}))
    monkeypatch.setattr(loader_mod, "config_path", lambda: cfg)
    r = _cron(
        monkeypatch,
        tmp_path,
        """
        import resource

        def run(ctx):
            return str(resource.getrlimit(resource.RLIMIT_NPROC)[0])
        """,
    )
    assert r["status"] == "ok", r
    assert r["message"] == str(pids), (r["message"], soft, hard)


class _Planted:
    """A ``resource`` module whose parent limits are planted: soft 1048576, hard unlimited."""

    RLIMIT_NOFILE = resource.RLIMIT_NOFILE
    RLIM_INFINITY = resource.RLIM_INFINITY

    def __init__(self) -> None:
        self.set: list[tuple[int, int]] = []

    def getrlimit(self, _which):
        return (1048576, resource.RLIM_INFINITY)

    def setrlimit(self, _which, pair):
        self.set.append(tuple(pair))


def test_a_parent_at_1048576_with_no_hard_limit_still_gives_exactly_the_ceiling(monkeypatch):
    """The shim, given the tool policy over a planted parent: both limits are the ceiling.
    🔴 Before: the hard limit stayed unlimited, which anything after the shim could use."""
    planted = _Planted()
    monkeypatch.setattr(shim, "_resource", planted)
    shim._apply_limits(
        ResourceCeilings(nofile=_CEILING, max_pids=0, max_rss_mb=0).policy(PROFILE_TOOL)
    )
    assert planted.set == [(_CEILING, _CEILING)]


def test_a_lower_inherited_hard_limit_is_still_the_one_kept(monkeypatch):
    """The control: the shim never asks for more than the parent's own hard limit."""
    planted = _Planted()
    planted.getrlimit = lambda _which: (64, 100)  # type: ignore[method-assign]
    monkeypatch.setattr(shim, "_resource", planted)
    shim._apply_limits(
        ResourceCeilings(nofile=_CEILING, max_pids=0, max_rss_mb=0).policy(PROFILE_TOOL)
    )
    assert planted.set == [(100, 100)]


def test_a_session_host_and_a_build_still_raise_to_the_inherited_hard_limit():
    cel = ResourceCeilings(nofile=_CEILING, max_pids=0, max_rss_mb=0)
    for profile in ("session_host", "build"):
        assert cel.policy(profile)["limits"]["RLIMIT_NOFILE"] == ["hard", "hard"]


def test_a_cap_of_zero_still_turns_it_off():
    assert "RLIMIT_NOFILE" not in (
        ResourceCeilings(nofile=0).policy(PROFILE_TOOL).get("limits") or {}
    )
