"""No sandboxed process reaches a tmux server.

No sandbox reaches a tmux socket: the home's own (``<home>/tmux-server/tmux.sock``), the one a
gateway before that folder left at the top of the home, or one in tmux's per-user folder, where a
home with a long path keeps its server and the user's own tmux keeps theirs. The home's own
server's clients are the gateway's own calls through ``tmux_substrate``, outside the sandbox.
macOS refuses the connection (``sandbox._held_socket_rules``); the Linux launcher hides the
folders, which are made before the launch, so a server started after it is hidden too.

The servers here are test servers in a test home and a test per-user folder (``TMUX_TMPDIR``),
never the owner's.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import namespace_sandbox
import pytest

import personalclaw.config.loader as loader
from personalclaw import sandbox, tmux_substrate


def _a_real_sandbox():
    if sys.platform == "darwin":
        return pytest.mark.skipif(shutil.which("sandbox-exec") is None, reason="needs sandbox-exec")
    return namespace_sandbox.needs_it()


pytestmark = [
    pytest.mark.quick,
    _a_real_sandbox(),
    pytest.mark.skipif(shutil.which("tmux") is None, reason="needs the tmux binary"),
]

_FORMS = ("own", "earlier", "user-folder")


def _short_dir() -> str:
    """A folder short enough for a socket path under it (a pytest tmp_path on macOS is not)."""
    base = tempfile.gettempdir()
    return base if len(os.fsencode(base)) <= 40 else "/tmp"


@pytest.fixture
def world(monkeypatch):
    """A home inside a folder standing for the owner's ``~``, and tmux's per-user folder in a
    folder of the test's own. Every server started here is stopped and every folder removed."""
    root = Path(tempfile.mkdtemp(prefix="pct-", dir=_short_dir())).resolve()
    user = root / "u"
    home = user / ".personalclaw"
    (home / "workspace").mkdir(parents=True)
    (root / "t").mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setenv("TMUX_TMPDIR", str(root / "t"))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    started: list[list[str]] = []
    try:
        yield {"root": root, "home": home, "started": started}
    finally:
        for flags in started:
            subprocess.run(["tmux", *flags, "kill-server"], capture_output=True, timeout=10)
        shutil.rmtree(root, ignore_errors=True)


def _flags(world: dict, form: str) -> list[str]:
    home = world["home"]
    if form == "own":
        return tmux_substrate.server_flags(home)
    if form == "earlier":
        return ["-S", str(tmux_substrate.earlier_socket_path(home))]
    return ["-S", str(tmux_substrate.user_folder() / "default")]


def _serve(world: dict, flags: list[str]) -> None:
    """A test server on *flags*, holding one session, ``keep``, a shell, started from outside."""
    if flags[1].endswith(f"/{tmux_substrate.SOCKET_FOLDER}/{tmux_substrate.SOCKET_FILENAME}"):
        tmux_substrate.make_socket_folder(world["home"])
    folder = tmux_substrate.user_folder()
    folder.mkdir(mode=0o700, exist_ok=True)
    argv = tmux_substrate._argv("new-session", "-d", "-s", "keep", "/bin/sh", flags=flags)
    assert subprocess.run(argv, capture_output=True, timeout=10).returncode == 0
    world["started"].append(flags)


def _sandboxed(command: str, level: str = "standard") -> subprocess.Popen:
    """*command* through the real wrap at *level*, with the network on (an agent CLI's), so the
    macOS refusal is the socket rule's and not the network's."""
    if sys.platform == "darwin":
        argv, cleanup = sandbox.sandbox_exec_argv(["/bin/sh", "-c", command], level, network=True)
    else:
        argv = sandbox.namespace_argv(["/bin/sh", "-c", command], level, network=True)
        cleanup = argv[1]
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    proc.cleanup = cleanup  # type: ignore[attr-defined]
    return proc


def _finish(proc: subprocess.Popen) -> tuple[int, str]:
    try:
        out, _ = proc.communicate(timeout=60)
    finally:
        sandbox.remove_wrap(proc.cleanup)  # type: ignore[attr-defined]
    return proc.returncode, out


def _verbs(flags: list[str], marker: Path) -> dict[str, str]:
    """What a sandboxed client would ask the server *flags* address: start a command, type one
    into the shell of the session already there, and list the sessions. The command it starts or
    types makes *marker*."""
    tmux = f"tmux -S '{flags[1]}'"
    return {
        "new-session": f"{tmux} new-session -d -s intruder 'touch {marker}'",
        "send-keys": f"{tmux} send-keys -t keep 'touch {marker}' Enter",
        "list-sessions": f"{tmux} list-sessions",
    }


def _got_through(flags: list[str], marker: Path, out: str) -> bool:
    """Whether the sandboxed client got through: a session it asked for is there or its command
    ran, a command it typed ran, or it read the server's sessions. ``keep``'s shell runs what it is
    typed in order, so once a command typed after the client's has run, the client's has too."""
    after = marker.with_name(f"{marker.name}-after")
    typed = ["tmux", *flags, "send-keys", "-t", "keep", f"touch '{after}'", "Enter"]
    assert subprocess.run(typed, capture_output=True, timeout=10).returncode == 0
    for _ in range(400):
        if after.exists():
            break
        time.sleep(0.05)
    else:
        raise AssertionError(
            f"keep's shell never ran the command typed after the client's: {after}"
        )
    listed = subprocess.run(["tmux", *flags, "list-sessions"], capture_output=True, text=True)
    return marker.exists() or "intruder" in listed.stdout or "keep:" in out


# closest: test_a_session_in_one_home_is_invisible_from_another_and_goes_with_its_server (tests/test_each_home_has_its_own_tmux_server.py); not extended because it runs no sandbox  # noqa: E501
@pytest.mark.parametrize("verb", ["new-session", "send-keys", "list-sessions"])
@pytest.mark.parametrize("form", _FORMS)
@pytest.mark.parametrize("level", ["standard", "strict"])
def test_a_sandboxed_client_reaches_no_tmux_server(world, form, verb, level):
    """A sandboxed client of the home's own server, of the one an earlier gateway left, or of one
    in the per-user folder (a long home's, or the user's own) starts no command, types none and
    reads no session list, at either level. A first launch makes the folders, as in use, and
    shows tmux itself runs at that level, so a refusal is the server's and not tmux's."""
    code, out = _finish(_sandboxed("tmux -V", level))
    assert (code, out.split()[:1]) == (0, ["tmux"]), out
    flags = _flags(world, form)
    _serve(world, flags)
    marker = world["root"] / f"ran-{form}-{verb}"

    code, out = _finish(_sandboxed(_verbs(flags, marker)[verb], level))

    assert code != 0, out
    assert not _got_through(flags, marker, out), out


# closest: test_a_sandboxed_client_reaches_no_tmux_server; not extended because its servers start before the launch, and this one after it  # noqa: E501
def test_a_server_started_after_the_launch_is_out_of_reach_too(world):
    """The socket's folder is made, and held, before the launch, so a server the gateway starts
    while the command runs is out of its reach."""
    go = world["root"] / "go"
    marker = world["root"] / "ran-late"
    flags = tmux_substrate.server_flags(world["home"])
    ask = _verbs(flags, marker)["new-session"]
    wait = f"i=0; while [ ! -e '{go}' ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done"
    proc = _sandboxed(f"{wait}; {ask}")
    _serve(world, flags)
    go.touch()

    code, out = _finish(proc)

    assert code != 0, out
    assert not _got_through(flags, marker, out), out


# closest: test_a_session_in_one_home_is_invisible_from_another_and_goes_with_its_server (tests/test_each_home_has_its_own_tmux_server.py); not extended because no launch made its folders  # noqa: E501
def test_the_gateways_own_calls_still_run_a_durable_step_and_a_terminal(world):
    """Outside the sandbox a durable step starts and is found, and a terminal's client attaches,
    on the home's own server, after a launch made the folders."""
    import asyncio

    _finish(_sandboxed("true"))
    own = tmux_substrate.server_flags(world["home"])
    name = tmux_substrate.durable_session_name("proj", "run", "step")
    workspace = str(world["home"] / "workspace")

    started = tmux_substrate.new_session(name, workspace=workspace, command=["sleep", "60"])
    assert asyncio.run(started)
    world["started"].append(own)
    assert tmux_substrate.has_session_sync(name)
    terminal = tmux_substrate.terminal_session_name("t")
    assert tmux_substrate.attach_argv(terminal, "/bin/sh")[1:3] == own
    shell = tmux_substrate._argv("new-session", "-d", "-s", terminal, "/bin/sh", "-l", flags=own)
    assert subprocess.run(shell, capture_output=True, timeout=10).returncode == 0
    assert tmux_substrate.has_session_sync(terminal)


# closest: test_a_sandboxed_client_reaches_no_tmux_server; not extended because it asserts the refusal, and this plants its absence  # noqa: E501
def test_planted_red_without_the_refusal_the_same_client_gets_through(world, monkeypatch):
    """The check above is not blind: with the socket rules dropped (macOS), or the per-user folder
    left shown and no ``/tmp`` of the command's own (Linux), the same sandboxed client gets
    through, and this test asserts that it did. A harness that could not run tmux in a sandbox at
    all would fail here."""
    monkeypatch.setattr(sandbox, "_held_socket_rules", lambda: [])
    monkeypatch.setattr(sandbox, "_unix_socket_rules", lambda scratch="": [])
    monkeypatch.setattr(sandbox, "_tmux_folders_to_hide", lambda: [])
    monkeypatch.setattr(sandbox, "_linux_socket_holds", lambda: ["", [], [], []])
    flags = _flags(world, "user-folder")
    _serve(world, flags)
    marker = world["root"] / "ran-red"

    code, out = _finish(_sandboxed(_verbs(flags, marker)["new-session"]))

    assert code == 0, out
    assert _got_through(flags, marker, out), "the planted red got nowhere: the check is blind"


# closest: test_a_sandboxed_client_reaches_no_tmux_server; not extended because it runs a sandbox on a per-user folder of its own, and this reads the default folder's rule  # noqa: E501
def test_the_default_per_user_folder_is_held_at_its_resolved_path(world, monkeypatch):
    """With no ``TMUX_TMPDIR`` the per-user folder is ``/tmp/tmux-<uid>``, which macOS spells
    ``/private/tmp/tmux-<uid>``. Both spellings are held, by the macOS rule and in the Linux
    view, made from ``/tmp`` resolved alone: the folder itself is never resolved, statted or made,
    and a look at it is refused before it happens."""
    monkeypatch.delenv("TMUX_TMPDIR", raising=False)
    name = f"tmux-{os.getuid()}"
    reached: list[str] = []
    real = os.path.realpath

    def _refused(look):
        def _look(path, *args, **kwargs):
            spelled = os.fsdecode(path) if isinstance(path, (str, bytes, os.PathLike)) else ""
            if os.path.basename(spelled) == name:
                reached.append(f"{look.__name__} {spelled}")
                raise AssertionError(reached[-1])
            return look(path, *args, **kwargs)

        return _look

    for module, look in ((os.path, "realpath"), (os, "lstat"), (os, "stat"), (os, "mkdir")):
        monkeypatch.setattr(module, look, _refused(getattr(module, look)))
    held = sandbox._tmux_folders_to_hide()
    rules = sandbox._held_socket_rules() if sys.platform == "darwin" else []
    shown = json.loads(sandbox._linux_home_view(""))[2]

    resolved = os.path.join(real("/tmp"), name)
    assert held == list(dict.fromkeys((f"/tmp/{name}", resolved)))
    assert set(held) <= set(shown)
    assert reached == []
    if sys.platform == "darwin":
        assert resolved == f"/private/tmp/{name}"
        assert f'(deny network-outbound (remote unix-socket (subpath "{resolved}")))' in rules


# closest: test_the_default_per_user_folder_is_held_at_its_resolved_path; not extended because it reads the rule and the view, and this what a launch makes  # noqa: E501
def test_a_launch_makes_the_per_user_folder_on_linux_alone(world, monkeypatch):
    """A launch on Linux makes the per-user folder first; one on macOS never makes it. The record
    of what is made is read, never the folder. With the platform taken for Linux, the same record
    names both spellings, so the macOS row is not blind."""
    folders = sandbox._tmux_folders_to_hide()
    made: list[str] = []
    real = os.mkdir

    def _mkdir(path, *args, **kwargs):
        if os.fspath(path) in folders:
            made.append(os.fspath(path))
            return None
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", _mkdir)
    argv = sandbox.namespace_argv(["/bin/true"], "standard")
    sandbox.remove_wrap(argv[1])
    assert made == (folders if sys.platform.startswith("linux") else [])

    made.clear()
    monkeypatch.setattr(sys, "platform", "linux")
    sandbox._make_the_held_folders()
    assert made == folders, "a launch's making of the folder went unrecorded: the check is blind"
