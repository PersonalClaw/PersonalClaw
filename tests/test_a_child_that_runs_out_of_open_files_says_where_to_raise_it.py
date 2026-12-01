"""A child that runs out of open files at the ceiling says where the limit is set.

A child an agent's work starts (a command, an MCP server, an app's backend, a scheduled script)
holds its open-file limit at Settings › Security › Child process ceilings › Max open files
(``sandbox.nofile``). One that needs more fails with EMFILE, and its own words ("Too many open
files") never say where that limit is set. Now its error ends with the limit and the setting, each
such failure leaves one audit row, and the Doctor's ``sandbox.open_file_limit`` row lists the
last day's.

The command and the scheduled script below really run out: each opens files under a ceiling of
137 until the operating system refuses.
"""

from __future__ import annotations

import ast
import asyncio
import json
import sys
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import personalclaw.schedule_script as ss
from personalclaw import gateway_base, sandbox, sel
from personalclaw.child_output import ChildOutput
from personalclaw.resilience.doctor import DoctorContext

pytestmark = pytest.mark.deep

_CEILING = 137
_SETTING = "Settings › Security › Child process ceilings › Max open files"
_TIMEOUT = 90

#: Opens files until the operating system refuses, then fails with its error.
_RUNS_OUT = "import os\nfiles = [os.open('/dev/null', os.O_RDONLY) for _ in range(400)]\n"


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


def _ceilings(nofile: int = _CEILING) -> sandbox.ResourceCeilings:
    return sandbox.ResourceCeilings(nofile=nofile, max_pids=0, max_rss_mb=0)


def _rows() -> list[dict]:
    """This home's open-file-limit rows, once the log's own thread wrote what it was handed."""
    sel._WRITER.submit(lambda: None).result(timeout=10)
    return [r for r in sel.sel().recent(500) if r.get("operation") == "child.open_file_limit"]


def _doctor(home: Path | None = None):
    from personalclaw.resilience.doctor import _probe_open_file_limit

    ctx = DoctorContext() if home is None else DoctorContext(home=home)
    return asyncio.run(_probe_open_file_limit(ctx))


# ── The sentence ─────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "output",
    [
        "OSError: [Errno 24] Too many open files: '/dev/null'",
        "Error: EMFILE: too many open files, open '/srv/app/index.js'",
        "accept: too many open files",
    ],
)
def test_a_child_that_ran_out_says_the_limit_and_the_setting(output):
    words = sandbox.open_file_limit_words(output, child="a test child", ceilings=_ceilings())
    assert f"the limit of {_CEILING}" in words and _SETTING in words, words


@pytest.mark.parametrize(
    "output",
    ["Too many open files in system", "connection refused", ""],
)
def test_anything_else_says_nothing(output):
    """The whole machine's table (ENFILE) is not a ceiling PersonalClaw set."""
    assert sandbox.open_file_limit_words(output, child="x", ceilings=_ceilings()) == ""


def test_with_the_ceiling_off_it_says_nothing():
    words = "[Errno 24] Too many open files"
    assert sandbox.open_file_limit_words(words, child="x", ceilings=_ceilings(0)) == ""
    assert _rows() == []


# ── Real children ────────────────────────────────────────────────────────────────────────────────


def test_a_command_an_agent_ran_says_where_to_raise_it(capped):
    """🔴 Before: the error ended at "Too many open files"."""
    from personalclaw.agents.native.builtin_tools import NativeBuiltinToolProvider

    script = capped / "runs_out.py"
    script.write_text(_RUNS_OUT, encoding="utf-8")
    tools = NativeBuiltinToolProvider(capped, sandbox_mode="off")
    result = asyncio.run(tools.invoke("bash", {"command": f"'{sys.executable}' '{script}'"}))
    assert not result.success
    assert f"the limit of {_CEILING}" in str(result.error) and _SETTING in str(result.error)
    assert [r.get("resources") for r in _rows()] == ["a command an agent ran"]


def test_a_scheduled_script_says_where_to_raise_it(monkeypatch, capped):
    # The script's launcher runs the first python3 on PATH: this interpreter's, not a version
    # manager's shim, which could lift its own limit before the script runs.
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}:/usr/bin:/bin")
    crons = capped / "crons"
    crons.mkdir()
    monkeypatch.setattr(ss, "_crons_dir", lambda: crons)
    monkeypatch.setattr(ss, "validate_file_path", lambda p: p)
    script = crons / "runs_out.py"
    script.write_text(f"def run(ctx):\n{textwrap.indent(_RUNS_OUT, '    ')}", encoding="utf-8")
    result = ss.run_script_sandboxed(f"{script}:run", "job", "", timeout=_TIMEOUT)
    assert result.get("status") == "error", result
    assert f"the limit of {_CEILING}" in result["error"] and _SETTING in result["error"], result
    assert [r.get("resources") for r in _rows()] == ["the scheduled script runs_out.py:run"]


# ── A supervised process (app backends, workers, local-model engines) ───────────────────────────


def _ended(code: int, *lines: str, stopped: bool = False, ceiling: int = _CEILING) -> ChildOutput:
    out = ChildOutput(app="notes", process="backend", pid=4242)
    for text in lines:
        out.line("stderr", text)
    if stopped:
        out.stopping()
    out.ended(code)
    return out


def test_a_backend_that_ran_out_says_so_where_its_end_is_shown(capped):
    out = _ended(1, "Traceback (most recent call last):", "OSError: [Errno 24] Too many open files")
    report = out.report()
    assert report is not None and _SETTING in report["cause"], report
    out.ended(1)  # a second end is not a second death
    assert [r.get("resources") for r in _rows()] == ["notes's backend"]


@pytest.mark.parametrize("code, stopped", [(0, False), (1, True)])
def test_a_clean_end_or_one_personalclaw_made_says_nothing(capped, code, stopped):
    out = _ended(code, "[Errno 24] Too many open files", stopped=stopped)
    assert out.limit_note == "" and _rows() == []


# ── The Doctor ───────────────────────────────────────────────────────────────────────────────────


def test_the_doctor_lists_the_last_days_children(capped):
    """🔴 Before: no row said a child had stopped at the limit."""
    _ended(1, "[Errno 24] Too many open files")
    sandbox.open_file_limit_words("EMFILE", child="the MCP server github", ceilings=_ceilings())
    _rows()
    result = _doctor()
    assert not result.ok
    assert result.evidence["count"] == 2 and result.evidence["limit"] == _CEILING
    assert result.evidence["children"] == ["notes's backend", "the MCP server github"]
    assert _SETTING in result.remedy


def test_a_row_older_than_a_day_is_not_listed(capped, monkeypatch):
    old = (datetime.now(tz=timezone.utc) - timedelta(days=2)).isoformat()
    monkeypatch.setattr(sel, "datetime", _Frozen(old), raising=False)
    sel.sel().log_api_access(
        caller="x", operation="child.open_file_limit", outcome="failed", resources="old child"
    )
    _rows()
    rows = [r for r in sel.sel().recent(50) if r.get("resources") == "old child"]
    assert rows and rows[0]["timestamp"] == old
    assert _doctor().ok


class _Frozen:
    """``datetime`` whose ``now`` is one fixed instant, so a row is written as if days ago."""

    def __init__(self, at: str) -> None:
        self._at = datetime.fromisoformat(at)

    def now(self, tz=None):
        return self._at


def test_on_a_home_with_no_audit_log_the_doctor_passes_and_writes_nothing(tmp_path, monkeypatch):
    from personalclaw.config import loader

    home = tmp_path / "fresh"
    monkeypatch.setattr(loader, "resolve_config_dir", lambda env=None: home)
    result = _doctor(home)
    assert result.ok and not home.exists()


# ── Every place a capped child's failure is put into words ──────────────────────────────────────

#: Where each kind of tool-profile child's failure becomes the text a person or the agent reads.
#: Each says where to raise the limit; a supervised process says it through ``ChildOutput``.
_SAYS_IT = [
    ("agents/native/builtin_tools.py", "NativeBuiltinToolProvider._t_bash"),
    ("action_providers/bash_provider.py", "BashActionProvider.execute"),
    ("schedule_script.py", "run_script_sandboxed"),
    ("loop/gates.py", "run_verify_command"),
    ("workflows/effects.py", "run_teardown"),
    ("workflows/provisioning.py", "run_step"),
    ("workflows/container_env.py", "_run_cli"),
    ("knowledge_providers/pack_parse.py", "run_parse_script"),
    ("computer_use/service.py", "_run_driver"),
    ("mcp_client.py", "McpServerConn._start_failure"),
    ("child_output.py", "ChildOutput.ended"),
]


def _function(tree: ast.Module, dotted: str) -> ast.AST | None:
    node: ast.AST = tree
    for part in dotted.split("."):
        node = next(
            (
                child
                for child in ast.iter_child_nodes(node)
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                and child.name == part
            ),
            None,
        )
        if node is None:
            return None
    return node


@pytest.mark.parametrize("path, function", _SAYS_IT)
def test_each_failure_a_capped_child_reports_says_where_to_raise_it(path, function):
    src = Path(sandbox.__file__).parent / path
    found = _function(ast.parse(src.read_text(encoding="utf-8")), function)
    assert found is not None, f"{path}::{function} is gone: name where its failure is put now"
    calls = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(found)
        if isinstance(node, ast.Call)
    }
    assert "open_file_limit_words" in calls, f"{path}::{function} never says where"
