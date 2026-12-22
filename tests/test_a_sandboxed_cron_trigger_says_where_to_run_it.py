"""A `personalclaw cron trigger` run inside the sandbox says where to run it instead.

The command signs in to its gateway with the home's internal sign-in (``X-Internal-Secret``,
``schedule_trigger.trigger_schedule_job``). A step, a hook or a schedule's command runs in the
sandbox outside ``sandbox_writes.serving_tools``, and that sandbox is shown neither of the home's
two secrets: macOS refuses the read, and the Linux launcher binds an empty file over each. The
command then said its local secret could not be read (macOS) or was empty and the gateway should
be restarted (Linux): the wrong secret, and a restart that cannot help. Now, as the local secret's
guard does for a sign-in (``home_gateway.HomeGateway._secret``), a process shown neither secret of
a gateway that answers is told the command cannot sign in from the sandbox, and where to run it.
On the host, each message names the secret its header carries.

macOS runs the command in its sandbox. Under the Linux launcher, its plan is read under a stand-in
kernel, and the empty files it binds are read on the host.
"""

from __future__ import annotations

import os
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest
from test_a_sandbox_writes_in_the_home_only_where_it_works import (  # noqa: F401
    _FILES,
    _launch,
    homes,
    on_macos,
)
from test_the_home_fence_holds_its_names import _MS_BIND, _launch_under_a_recording_kernel

from personalclaw import home_gateway, schedule_trigger

#: The fixture the tests here take by name. Named once, so the import counts as used.
_FIXTURES = (homes,)
pytestmark = [pytest.mark.security, pytest.mark.quick]

_LEVELS = ("standard", "strict")

#: What the command says inside the sandbox, word for word.
_FROM_THE_SANDBOX = (
    "This command uses PersonalClaw's internal sign-in, which a step, hook or schedule run inside "
    "PersonalClaw's sandbox cannot use, so run it in your own terminal, the default dashboard "
    "terminal or an agent's shell, or set that step's sandbox to off."
)

#: The two files the gateway writes as it starts, as the shared ``homes`` fixture names them.
_LOCAL, _INTERNAL = ".local_secret", ".internal_secret"


def _reached(home: Path) -> Any:
    """``home_gateway.reach`` stood in for: this home's gateway, as if it had answered on a port."""
    return lambda *_a, **_k: home_gateway.HomeGateway(home=home, port=10000, pid=0)


def _trigger_in(path: str, level: str, home: Path) -> tuple[int, str] | None:
    """`personalclaw cron trigger`'s own function run in one launch of *path* at *level*, with its
    gateway's reach stood in: what it said; or, in an agent CLI's launch, whether the gateway's
    own read of the internal secret gave the file's value."""
    import personalclaw

    src = os.path.dirname(os.path.dirname(personalclaw.__file__))
    code = (
        "import os, sys\n"
        f"os.environ['PERSONALCLAW_HOME'] = {str(home)!r}\n"
        "os.environ.pop('PERSONALCLAW_SESSION_KEY', None)\n"
        f"sys.path.insert(0, {src!r})\n"
        "from pathlib import Path\n"
        "from personalclaw import home_gateway, schedule_trigger\n"
        "home_gateway.reach = lambda *a, **k: home_gateway.HomeGateway(\n"
        f"    home=Path({str(home)!r}), port=10000, pid=0\n"
        ")\n"
    )
    if path == "agent_cli":
        expected = _FILES[_INTERNAL].decode()
        code += (
            "gateway = home_gateway.reach()\n"
            f"print('read' if gateway._secret('X-Internal-Secret') == {expected!r} else 'other')\n"
        )
    else:
        code += "print(schedule_trigger.trigger_schedule_job('clock:nightly')[1])\n"
    ran = _launch(path, level, {"trigger": f'"{sys.executable}" -B -c {shlex.quote(code)}'})
    said = ran["trigger"]
    return None if said is None else (said[0], said[1].decode().strip())


# closest: test_the_internal_credential_is_read_by_an_agent_clis_launch_alone (test_a_sandbox_writes_in_the_home_only_where_it_works.py); not extended because that one reads the file with cat, and this one runs the cron trigger's own sign-in in a step's launch  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_a_cron_trigger_in_a_steps_sandbox_says_where_to_run_it(homes, level):
    """In a step's sandbox the command cannot sign in from the home's files, and it says so in the
    words fixed for it, that a step, hook or schedule in the sandbox cannot use the internal
    sign-in, and where to run it."""
    active, _default = homes
    ran = _trigger_in("command", level, active)
    assert ran is not None, level
    assert ran[1] == _FROM_THE_SANDBOX, (level, ran)


# closest: test_the_internal_credential_is_read_by_an_agent_clis_launch_alone (test_a_sandbox_writes_in_the_home_only_where_it_works.py); not extended because that one reads the file with cat, and this one through the gateway's own read, which the guard sits in  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_an_agent_clis_sandbox_still_reads_the_internal_secret(homes, level):
    """Must not break: an agent CLI's sandbox, where its shell and its tool server run, is shown
    the internal secret, so the guard leaves its sign-in alone."""
    active, _default = homes
    assert _trigger_in("agent_cli", level, active) == (0, "read"), level


# closest: test_the_linux_launcher_hides_the_files_a_launch_does_not_read (test_a_sandbox_writes_in_the_home_only_where_it_works.py); not extended because that one checks the hides alone, and this one reads both secrets as hidden through the cron trigger  # noqa: E501
@pytest.mark.parametrize("level", _LEVELS)
def test_under_the_linux_launcher_a_cron_trigger_in_a_step_says_where_to_run_it(
    homes, level, tmp_path, monkeypatch
):
    """A step's launch binds an empty file of its own over each of the home in use's two secrets
    (read under a stand-in kernel). Read as those files read, the command says, in
    the words fixed for it, where to run it instead."""
    active, _default = homes
    run, mounts, _runtime = _launch_under_a_recording_kernel(tmp_path, level, fail=[])
    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    for name in (_LOCAL, _INTERNAL):
        path = os.path.join(os.path.realpath(active), name)
        over = [m for m in mounts if m[1] == path and m[0] and m[0] != path]
        assert len(over) == 1 and over[0][2] & _MS_BIND, (name, over)
    for name in (_LOCAL, _INTERNAL):
        (active / name).write_bytes(b"")
    monkeypatch.delenv("PERSONALCLAW_SESSION_KEY", raising=False)
    monkeypatch.setattr(home_gateway, "reach", _reached(active))
    ok, said = schedule_trigger.trigger_schedule_job("clock:nightly")
    assert not ok and said == _FROM_THE_SANDBOX, said


class _Answer:
    """What a gateway that triggered the job answers, read as ``open_loopback``'s response is."""

    status = 200

    def __enter__(self) -> _Answer:
        return self

    def __exit__(self, *_exc: object) -> None:
        return None

    def read(self, *_size: int) -> bytes:
        return b'{"ok": true, "name": "nightly"}'


# closest: test_success (test_schedule_trigger.py); not extended because that one stands in the gateway object, and this one sends through the gateway's own read of its secret  # noqa: E501
def test_on_the_host_a_cron_trigger_signs_in_with_the_internal_secret(homes, monkeypatch):
    """Must not break: on the host, with both secrets there, the command sends the internal secret
    and its job is triggered."""
    active, _default = homes
    sent: list[Any] = []

    def answered(request: Any, *, timeout: float) -> _Answer:
        sent.append(request)
        return _Answer()

    monkeypatch.delenv("PERSONALCLAW_SESSION_KEY", raising=False)
    monkeypatch.setattr(home_gateway, "reach", _reached(active))
    monkeypatch.setattr(home_gateway, "open_loopback", answered)
    assert schedule_trigger.trigger_schedule_job("clock:nightly") == (True, "triggered 'nightly'")
    assert len(sent) == 1
    assert sent[0].get_header("X-internal-secret") == _FILES[_INTERNAL].decode()


# closest: test_on_the_host_a_cron_trigger_signs_in_with_the_internal_secret; not extended because that one has both secrets there, and this one a home whose gateway has not written them  # noqa: E501
def test_on_the_host_a_secret_not_written_yet_is_named_and_is_no_sandbox(tmp_path, monkeypatch):
    """A home whose gateway has written neither secret (a host process before its gateway starts)
    is told the internal secret cannot be read, not the local one, and is not sent to run the
    command elsewhere."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    gateway = home_gateway.HomeGateway(home=home, port=10000, pid=0)
    with pytest.raises(home_gateway.GatewayError) as refused:
        gateway._secret("X-Internal-Secret")
    words = str(refused.value)
    assert "its internal secret cannot be read" in words, words
    assert "sandbox" not in words


# closest: test_on_the_host_a_secret_not_written_yet_is_named_and_is_no_sandbox; not extended because that one has no secret, and this one an empty internal secret beside a local one that reads  # noqa: E501
def test_on_the_host_an_empty_internal_secret_is_named_with_the_restart_that_writes_it(
    tmp_path, monkeypatch
):
    """On the host, where the local secret reads, an empty internal secret is named as the
    internal one, with the restart that writes it again."""
    home = tmp_path / "home"
    home.mkdir()
    (home / _LOCAL).write_text("a" * 32, encoding="utf-8")
    (home / _INTERNAL).write_text("", encoding="utf-8")
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    gateway = home_gateway.HomeGateway(home=home, port=10000, pid=0)
    with pytest.raises(home_gateway.GatewayError) as refused:
        gateway._secret("X-Internal-Secret")
    words = str(refused.value)
    assert "its internal secret" in words and "is empty" in words, words
    assert "restart it with:" in words, words
