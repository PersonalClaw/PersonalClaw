"""A ``personalclaw`` command run in the sandbox answers as it does outside it, or says in a
sentence that it has to be run in the owner's own terminal.

A command in the sandbox reads the PersonalClaw home and writes a few places in it. Each command
but three opened the gateway's log, at the top of the home, before it looked at what it was asked,
so once the sandbox stopped writing there every one of them ended in a traceback: a step that
listed the schedules, an agent that asked where the reference lies. The commands are started here
for real, by a step's launch (``sandbox.wrap_argv``) and by an agent CLI's
(``sandbox.wrap_program_argv`` inside ``sandbox_writes.serving_tools``), in the sandbox of the
system the test runs on.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import namespace_sandbox
import pytest
from fakes import released_port

from personalclaw import cli, cli_commands, sandbox, sandbox_writes, schedule_trigger
from personalclaw.providers import loader
from personalclaw.triggers.store import TriggerStore
from personalclaw.workflows import store
from personalclaw.workflows.models import WorkflowRun

pytestmark = pytest.mark.quick

needs_a_sandbox = (
    pytest.mark.skipif(shutil.which("sandbox-exec") is None, reason="needs macOS sandbox-exec")
    if sys.platform == "darwin"
    else namespace_sandbox.needs_it()
)

#: Runs each command it is given and prints what each did: its exit status, stdout and stderr.
_EACH = """
import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor

def run(command):
    done = subprocess.run(
        [sys.executable, "-m", "personalclaw", *command.split()],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
    )
    return done.returncode, done.stdout, done.stderr

with ThreadPoolExecutor(4) as pool:
    print(json.dumps(list(pool.map(run, json.loads(sys.argv[1])))))
"""

#: The commands that only read what the sandbox is shown.
_ANSWERED = (
    "agent list",
    "cron list",
    "doctor --paths",
    "project export no-such-project",
    "security deny-list",
    "skills list",
    "workflow replay {run}",
)
#: The commands the sandbox refuses, with what each says.
_REFUSED = {
    "config get agent.log_level": cli._WRITES_THE_SECURITY_LOG,
    "cron trigger no-such-schedule": cli._WRITES_THE_SECURITY_LOG,
    "footprint": cli._NEEDS_ITS_OWN_FILES,
    "learn list": cli._NEEDS_ITS_OWN_FILES,
    "memory list": cli._NEEDS_ITS_OWN_FILES,
    "memory partitions": cli._NEEDS_ITS_OWN_FILES,
    "memory search tea": cli._NEEDS_ITS_OWN_FILES,
    "memory stats": cli._NEEDS_ITS_OWN_FILES,
}


@pytest.fixture(scope="module")
def used_home(tmp_path_factory: pytest.TempPathFactory) -> tuple[dict[str, str], list[str]]:
    """A home that has been used, with one workflow run in it, and no gateway: the environment that
    names it, and the commands of :data:`_ANSWERED` about it. Made once, since each command is a
    start of the whole program."""
    user = tmp_path_factory.mktemp("user")
    env = {
        "HOME": str(user),
        "PERSONALCLAW_HOME": str(user / "home"),
        "PERSONALCLAW_PORT": str(released_port()),
    }
    with pytest.MonkeyPatch.context() as patch:
        for name, value in env.items():
            patch.setenv(name, value)
        run = store.create(WorkflowRun(id="", workflow_name="noisy"))
        _run(["config get agent.log_level"], "nowhere")
    return env, [command.format(run=run.id) for command in _ANSWERED]


@pytest.fixture
def answered(used_home: tuple[dict[str, str], list[str]], monkeypatch: pytest.MonkeyPatch):
    env, commands = used_home
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return commands


def _run(commands: list[str], where: str) -> dict[str, tuple[int, str, str]]:
    """What each of *commands* did ``"nowhere"`` (in no sandbox), in ``"a step"``'s sandbox or in
    ``"an agent CLI"``'s."""
    argv, cleanup = [sys.executable, "-c", _EACH, json.dumps(commands)], None
    with contextlib.ExitStack() as stack:
        if where == "an agent CLI":
            stack.enter_context(sandbox_writes.serving_tools())
            argv, cleanup = sandbox.wrap_program_argv(argv)
        elif where == "a step":
            argv, cleanup = sandbox.wrap_argv(argv)
        env = sandbox.build_child_env(site="bash-action")
    try:
        done = subprocess.run(argv, input="", capture_output=True, text=True, env=env, timeout=300)
    finally:
        sandbox.remove_wrap(cleanup)
    assert done.returncode == 0, done.stderr
    return dict(zip(commands, map(tuple, json.loads(done.stdout)), strict=True))


@needs_a_sandbox
@pytest.mark.parametrize("where", ["a step", "an agent CLI"])
def test_a_sandboxed_command_that_only_reads_answers_as_it_does_outside(
    answered: list[str], where: str
) -> None:
    """🔴 Red on integration: every one ended in "Operation not permitted" at the gateway's log."""
    outside, inside = _run(answered, "nowhere"), _run(answered, where)
    for command in answered:
        assert inside[command][:2] == outside[command][:2], (command, inside[command])
        assert "Traceback" not in inside[command][2], (command, inside[command])


@needs_a_sandbox
@pytest.mark.usefixtures("answered")
@pytest.mark.parametrize("where", ["a step", "an agent CLI"])
def test_a_command_the_sandbox_refuses_says_where_to_run_it(where: str) -> None:
    """🔴 Red on integration, as the ones that only read; footprint, on Linux, went on after it."""
    inside = _run([*_REFUSED], where)
    for command, sentence in _REFUSED.items():
        assert inside[command] == (1, "", sentence + "\n"), command


@needs_a_sandbox
@pytest.mark.usefixtures("answered")
def test_outside_the_sandbox_the_refused_commands_answer() -> None:
    """The control: each has an answer where it may be run."""
    asked = [command for command in _REFUSED if not command.startswith("cron")]
    for command, (code, out, err) in _run(asked, "nowhere").items():
        assert code == 0 and out.strip(), (command, err)


#: The commands that acted before they opened the log or the memory, with the function each runs.
_ACTED_FIRST = {
    "consolidate --all": "_consolidate_cmd",
    "restart": "_restart",
    "service install": "_service_cmd",
    "service uninstall": "_service_cmd",
    "stop": "_stop",
}


def _start(command: str, monkeypatch: pytest.MonkeyPatch, *, in_a_sandbox: bool) -> list[str]:
    """Start *command* in this process with what it runs replaced, never the real one: what ran."""
    ran: list[str] = []
    monkeypatch.setattr(cli, "_home_is_only_read", lambda: in_a_sandbox)
    monkeypatch.setattr(loader, "bootstrap_cli_providers", lambda: ran.append("the apps"))

    def acts(*_args: object) -> None:
        ran.append(command)

    async def acts_later(*_args: object) -> None:
        ran.append(command)

    for name in {*_ACTED_FIRST.values()}:
        monkeypatch.setattr(cli, name, acts_later if name == "_consolidate_cmd" else acts)
    monkeypatch.setattr(sys, "argv", ["personalclaw", *command.split()])
    with pytest.raises(SystemExit) if in_a_sandbox else contextlib.suppress(SystemExit) as ended:
        cli.main()
    assert not in_a_sandbox or ended.value.code == 1
    return ran


@pytest.mark.parametrize("command", sorted(_ACTED_FIRST))
def test_a_command_that_acts_before_its_log_is_refused_before_it_acts(
    command: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """🔴 `stop` ended the gateway, and `service` its service, before the row that names it could be
    written. Outside a sandbox each still starts."""
    assert _start(command, monkeypatch, in_a_sandbox=True) == []
    said = capsys.readouterr()
    log = not command.startswith("consolidate")
    sentence = cli._WRITES_THE_SECURITY_LOG if log else cli._NEEDS_ITS_OWN_FILES
    assert (said.out, said.err) == ("", sentence + "\n")
    assert _start(command, monkeypatch, in_a_sandbox=False)[-1:] == [command]


def test_the_services_status_is_no_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """It only reads."""
    monkeypatch.setattr(cli, "_home_is_only_read", lambda: True)
    assert cli._refuse_in_a_sandbox(cli.build_parser().parse_args(["service", "status"])) is None


def test_a_trigger_the_log_cannot_name_fires_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """🔴 The automation was fired first, so from an agent CLI's shell it ran and the command then
    said that it had not."""
    fired: list[str] = []

    def fire(job_id: str) -> tuple[bool, str]:
        fired.append(job_id)
        return True, "fired"

    def no_log() -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(cli_commands, "sel", no_log)
    monkeypatch.setattr(TriggerStore, "get", lambda _store, _id: object())
    monkeypatch.setattr(schedule_trigger, "trigger_schedule_job", fire)
    with pytest.raises(PermissionError):
        cli_commands._cron(argparse.Namespace(cron_action="trigger", job_id="clock:nightly"))
    assert fired == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into any folder")
def test_a_home_that_lost_its_write_bit_is_not_called_a_sandbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In a sandbox the folder still lets its owner write. One that doesn't is a fault, and running
    the command elsewhere would not mend it."""
    monkeypatch.setattr(cli, "config_dir", lambda: tmp_path)
    tmp_path.chmod(0o500)
    try:
        refused = PermissionError(13, "Permission denied", str(tmp_path / "kept.json"))
        assert cli._what_a_sandbox_refused(refused) == ""
    finally:
        tmp_path.chmod(0o700)


@pytest.mark.parametrize(
    "error",
    [
        FileNotFoundError(2, "No such file or directory", "{home}/gone.json"),
        PermissionError(13, "Permission denied", "{home}/kept.json"),
        PermissionError(13, "Permission denied", "/elsewhere/kept.json"),
        ValueError("wrong"),
    ],
    ids=["a missing file", "one of the home's", "one elsewhere", "another error"],
)
def test_only_a_refused_file_of_the_homes_is_said_to_be_the_sandboxs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Every other error keeps its traceback, and so does each one where the home may be written."""
    monkeypatch.setattr(cli, "config_dir", lambda: tmp_path)
    if isinstance(error, OSError):
        error = type(error)(error.errno, error.strerror, error.filename.format(home=tmp_path))
    assert cli._what_a_sandbox_refused(error) == ""
    monkeypatch.setattr(cli, "_home_is_only_read", lambda: True)
    refused = isinstance(error, PermissionError) and "elsewhere" not in error.filename
    assert cli._what_a_sandbox_refused(error) == (cli._NEEDS_ITS_OWN_FILES if refused else "")
