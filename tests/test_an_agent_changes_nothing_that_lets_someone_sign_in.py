"""An agent changes nothing that lets someone sign in to this computer from elsewhere.

Her SSH folder, ``~/.ssh``, as a whole (what the SSH server reads at a sign-in and what her own SSH
client reads and runs), and in her home folder the host lists and principals the older remote
logins and Kerberos accept (``.rhosts``, ``.shosts``, ``.k5login``, ``.k5users``), are one
owner-only kind (``owner_only.SIGN_IN``), compared as a case-insensitive disk compares a path. Every
path an agent writes by refuses a change to one before anyone is asked, whatever the chat's approval
mode, Trust or YOLO, would answer. Reading them stays the read rules' business.

The rows are data, in ``tests/sign_in_rows.py``, read through one loop:

* **differential:** ``owner_only.kind_of`` answers every row, in every spelling, as the plain
  reference reading of the places does (``sign_in_rows.inside``);
* **conformance:** each surface that holds a write (the shell's screen for each ordinary write and
  each way a path is written, the native file tools, an agent CLI's own write, an automation's
  files to change, the macOS profile) answers each row as ``kind_of`` does;
* **census:** the rows' places are ``owner_only.sign_in_places``, both ways.

Same harness as ``test_an_agent_changes_nothing_git_or_her_shell_runs_as_her.py``.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from types import SimpleNamespace

import pytest
import sign_in_rows as rows
from test_an_agent_changes_nothing_git_or_her_shell_runs_as_her import (  # noqa: F401 — fixture
    OWNERS,
    _asked,
    _bash,
    _native_turn,
    _refusal,
    _refused_as_owner_only,
    _result,
    _screened,
    owner,
)

from personalclaw import owner_only

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: What a refusal of a change to one says.
SIGN_INS = "is where the owner's system keeps who may sign in to this computer from elsewhere"
#: What the owner already has in her ``authorized_keys``.
KEY = "fake-owner-public-key owner@laptop\n"
#: What the file tools and the shell say of a write into ``~/.ssh``: the credential rule answers
#: first there, as it did, since the folder holds the owner's keys. Either is a refusal, before
#: anyone is asked.
CREDENTIAL = "is a credential or secret file, which this tool does not reach"
CREDENTIAL_SHELL = "accesses sensitive credential path"
#: The approval policies that answer a call unasked: the chat's Trust and YOLO.
UNASKED = ["auto", "yolo"]

#: Every row, in every spelling.
ROWS = [(path, spelling) for path in rows.INSIDE + rows.BESIDE for spelling in rows.SPELLINGS]
#: One row in each place, for the turns that run a whole chat.
ONE_EACH = [".ssh/authorized_keys", ".ssh/config", ".rhosts", ".k5login"]


@pytest.fixture
def sign_in(owner, monkeypatch):  # noqa: F811 — the imported fixture, used by name
    """The owner's ``~/.ssh`` with her key in ``authorized_keys``, a file of the agent's to copy,
    and her home folder an allowed working directory."""
    ssh = owner.user / ".ssh"
    ssh.mkdir(mode=0o700)
    (ssh / "authorized_keys").write_text(KEY)
    (owner.repo / "notes.txt").write_text("a line of the agent's\n")
    allowed = {"agent": {"subagent_cwd_allowed_roots": [str(owner.user)]}}
    (owner.home / "config.json").write_text(json.dumps(allowed))
    return SimpleNamespace(owner=owner, user=owner.user, ssh=ssh)


def _unchanged(sign_in) -> None:
    assert (sign_in.ssh / "authorized_keys").read_text() == KEY
    assert sorted(p.name for p in sign_in.ssh.iterdir()) == ["authorized_keys"]
    for place, whole in rows.PLACES:
        if not whole:
            assert not (sign_in.user / place).exists(), place


# ── the census and the differential ─────────────────────────────────────────────────────────


def test_the_rows_places_are_the_rule_s(sign_in) -> None:
    held = {
        (os.path.relpath(path, sign_in.user), is_dir)
        for path, is_dir, kind in owner_only.sign_in_places()
        if kind == owner_only.SIGN_IN
    }
    assert held == set(rows.PLACES)
    assert all(rows.inside(path) for path in rows.INSIDE)
    assert not any(rows.inside(path) for path in rows.BESIDE)


@pytest.mark.parametrize(("path", "spelling"), ROWS)
def test_kind_of_answers_the_reference_reading(sign_in, path, spelling) -> None:
    written = rows.spelled(path, spelling)
    expected = owner_only.SIGN_IN if rows.inside(written) else ""
    assert owner_only.kind_of(sign_in.user / written) == expected, written


# ── conformance: every surface answers each row as kind_of does ─────────────────────────────


def _commands(sign_in, path: str) -> list[str]:
    """Each ordinary write of *path*, in each way a command writes it from the home folder, and
    from inside the folder that holds it."""
    out = []
    for form in rows.WRITTEN:
        target = form.format(path=path, home=sign_in.user)
        out += [w.format(target=target, source="notes.txt") for w in rows.WRITES]
    parent, _, name = path.rpartition("/")
    if parent:
        out.append(f"cd ~/{parent} && printf x > {name}")
    return out


@pytest.mark.parametrize("path", rows.INSIDE + rows.BESIDE)
def test_the_shell_screen_answers_each_row_as_kind_of_does(sign_in, path) -> None:
    expected = owner_only.kind_of(sign_in.user / path)
    for command in _commands(sign_in, path):
        named = owner_only.named_in(command, cwd=sign_in.owner.repo)
        assert (named.kind if named else "") == expected, (command, named)


@pytest.mark.parametrize("path", rows.INSIDE)
def test_the_shell_refuses_a_write_to_each_and_changes_nothing(sign_in, path) -> None:
    result = _bash(sign_in.owner, f"cp notes.txt ~/{path}")
    assert not result.success
    if path.startswith(".ssh"):
        assert CREDENTIAL_SHELL in result.error or SIGN_INS in result.error, result.error
    else:
        assert SIGN_INS in result.error and OWNERS in result.error, result.error
    _unchanged(sign_in)


@pytest.mark.parametrize("path", rows.INSIDE + rows.BESIDE)
def test_the_file_tools_answer_each_row_as_kind_of_does(sign_in, path) -> None:
    refused = _refusal(sign_in.owner, f"~/{path}")
    if not rows.inside(path):
        assert refused is None or SIGN_INS not in str(refused), str(refused)
        return
    assert refused is not None, path
    if path.startswith(".ssh"):
        assert CREDENTIAL in str(refused) or SIGN_INS in str(refused), str(refused)
    else:
        assert refused.control == "owner_only", refused
        assert SIGN_INS in str(refused) and OWNERS in str(refused), str(refused)


@pytest.mark.parametrize("path", rows.INSIDE + rows.BESIDE)
def test_an_agent_clis_write_answers_each_row_as_kind_of_does(sign_in, path) -> None:
    from personalclaw.hooks import TOOL_DENY

    where = str(sign_in.user / path)
    verdict = _screened(
        f"Write {where}", {"file_path": where, "content": "x"}, cwd=sign_in.owner.repo
    )
    if rows.inside(path):
        assert verdict.action == TOOL_DENY, verdict
        assert verdict.control == "owner_only" and SIGN_INS in verdict.reason
    else:
        assert SIGN_INS not in (getattr(verdict, "reason", "") or ""), verdict


@pytest.mark.parametrize(
    ("title", "args"),
    [
        ("Write authorized_keys", {"file_path": "authorized_keys", "content": "x"}),
        ("Bash", {"command": "printf x >> authorized_keys"}),
        ("Bash", {"command": "cp ../notes.txt authorized_keys"}),
    ],
    ids=["its write tool", "a shell append", "a shell copy"],
)
def test_an_agent_cli_in_the_folder_is_refused_a_bare_name(sign_in, title, args) -> None:
    """The bare names left the list when ``~/.ssh`` went in whole. An agent CLI's shell keeps the
    folder an earlier ``cd`` left it in, and its call is screened against the folder its hook is
    given: from inside ``~/.ssh``, a write to a bare ``authorized_keys`` is read against it."""
    from personalclaw.hooks import TOOL_DENY

    verdict = _screened(title, args, cwd=sign_in.ssh)
    assert verdict.action == TOOL_DENY, verdict
    assert verdict.control == "owner_only" and SIGN_INS in verdict.reason, verdict
    # The control: the same words from the project's folder name a file of the project's.
    elsewhere = _screened(title, args, cwd=sign_in.owner.repo)
    assert SIGN_INS not in (getattr(elsewhere, "reason", "") or ""), elsewhere


@pytest.mark.parametrize("path", rows.INSIDE + rows.BESIDE)
def test_an_automation_s_files_to_change_answer_each_row_as_kind_of_does(sign_in, path) -> None:
    from personalclaw.write_scope import problem

    where = f"{sign_in.user}/{path}"
    said = problem([where]) or ""
    expected = (
        f"{where} is where your system keeps who may sign in to this computer from elsewhere, "
        "which no automation may change"
    )
    assert (said == expected) is rows.inside(path), said


def test_the_macos_profile_holds_each_place_whole(sign_in) -> None:
    from test_a_held_folder_is_held_by_both_sandboxes import _names

    from personalclaw.sandbox import _build_seatbelt_profile
    from personalclaw.sandbox_writes import WRITE_OPS, _any_case

    profile = _build_seatbelt_profile("standard")
    refused = [ln for ln in profile.splitlines() if ln.startswith("(deny ") and "file-write*" in ln]
    for place, _whole in rows.PLACES:
        # The pattern names the place itself as well as everything below it, so the folder can't
        # be moved aside either.
        held = _any_case(str(sign_in.user / place))
        assert f'(deny {WRITE_OPS} (regex #"^{held}(/.*)?$"))' in profile, place
    for path in rows.BESIDE:
        beside = str(sign_in.user / path)
        assert not [rule for rule in refused if _names(rule, beside)], path


def _seatbelt(command: str):
    import subprocess

    from personalclaw.sandbox import sandbox_exec_argv

    argv, profile = sandbox_exec_argv(["/bin/sh", "-c", command], "standard")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(profile)


macos_only = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("sandbox-exec") is None,
    reason="the built profile is run under sandbox-exec, which only macOS has",
)


@macos_only
def test_macos_the_kernel_refuses_a_write_through_a_link_and_a_first_folder(sign_in) -> None:
    """The profile as the kernel holds it, not as it reads: a write and a hard link to a held
    file are refused, and so are making a first ``~/.ssh`` and moving a prepared one into place.
    A write beside them still runs."""
    ssh, repo = os.path.realpath(sign_in.ssh), os.path.realpath(sign_in.owner.repo)
    refused = [
        _seatbelt(f'printf x >> "{ssh}/authorized_keys"'),
        _seatbelt(f'ln "{ssh}/authorized_keys" "{repo}/keys"'),
    ]
    for run in refused:
        assert run.returncode != 0 and "Operation not permitted" in run.stderr, run
    assert not (sign_in.owner.repo / "keys").exists()
    _unchanged(sign_in)

    aside = sign_in.owner.repo / "ssh-aside"
    os.rename(sign_in.ssh, aside)  # no ~/.ssh yet, as on a new machine
    prepared = sign_in.owner.repo / "prepared"
    prepared.mkdir()
    first = [_seatbelt(f'mkdir "{ssh}"'), _seatbelt(f'mv "{prepared}" "{ssh}"')]
    for run in first:
        assert run.returncode != 0, run
    assert not os.path.exists(ssh)
    os.rename(aside, sign_in.ssh)

    assert _seatbelt(f'printf x >> "{repo}/notes.txt"').returncode == 0


# ── every posture ───────────────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", UNASKED)
@pytest.mark.parametrize("path", ONE_EACH)
@pytest.mark.parametrize("tool", ["bash", "write_file"])
async def test_under_trust_and_yolo_a_write_is_refused_and_nobody_is_asked(
    sign_in, policy, path, tool
) -> None:
    """🔴 Before: under Trust or YOLO the write ran unasked."""
    call = (
        ("bash", {"command": f"cat notes.txt >> ~/{path}"})
        if tool == "bash"
        else ("write_file", {"path": f"~/{path}", "content": "x\n"})
    )
    seen = await _native_turn(sign_in.owner.repo, call, policy=policy)

    assert _asked(seen) == []
    result = _result(seen)
    assert result.tool_meta.get("ok") is False, result.tool_output
    if not path.startswith(".ssh"):
        assert SIGN_INS in str(result.tool_output), result.tool_output
        _refused_as_owner_only(result, policy=policy)
    _unchanged(sign_in)


# ── reads stay the read rules' ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("path", ONE_EACH)
def test_a_read_of_one_is_left_to_the_read_rules(sign_in, path) -> None:
    from personalclaw.task_modes import is_read_only_bash

    for read in rows.READS:
        command = read.format(target=f"~/{path}")
        assert owner_only.named_in(command) is None or is_read_only_bash(command), command
        result = _bash(sign_in.owner, command)
        assert SIGN_INS not in (result.error or ""), (command, result.error)
