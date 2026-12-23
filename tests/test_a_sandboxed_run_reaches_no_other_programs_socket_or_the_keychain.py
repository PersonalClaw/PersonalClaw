"""A sandboxed run on macOS has a temp folder of its own, and reaches no other program's socket
and no keychain but where its CLI keeps its own sign-in.

The profile refuses a connection to every unix socket but the system resolver's and those in the
run's own temp folder (``sandbox._unix_socket_rules``). That folder is made fresh for each run,
0700, in the home's ``sandbox-tmp`` (``sandbox._make_scratch``), is the command's ``TMPDIR``, is
shown to that run alone (``sandbox._scratch_rules``), and goes when the run ends
(``sandbox.remove_wrap``), which removes nothing a wrap did not make.

The profile refuses the lookup of the login keychain's service and a run of its tool
(``sandbox._ipc_rules``) to every context but the session of a CLI that keeps its sign-in there,
Claude Code's; each is checked by the service's name lookup alone, with no message sent to it.

PersonalClaw's own clients of a container engine's daemon and of the display server run outside
the sandbox, and are checked with every wrap stubbed to fail. The owner's SSH agent is handed to
the program an app asks it for and to no other child, and a sandboxed command reaches it neither
by name nor by socket.

The sockets and homes here are the test's own, never the owner's; the tests that make a socket
use a home in a short folder of their own.

On Linux the launcher gives a command a ``/tmp`` of its own and covers the user's runtime folder,
the daemons' sockets and the folders in the home where a key agent keeps its socket
(``sandbox_launcher._linux_socket_holds``). Those tests are in
test_the_home_fence_holds_its_names.py, whose real-namespace cases the namespace sandbox's own job
runs.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

import personalclaw.config.loader as loader
from personalclaw import sandbox
from personalclaw.acp.dialect import _DIALECTS, get_dialect
from personalclaw.durability.ignored import IGNORED

pytestmark = [pytest.mark.security, pytest.mark.quick]

_RUN = "abcd1234"
_KEYCHAIN = "com.apple.SecurityServer"
_HELD_SERVICES = ["com.apple.coreservices.launchservicesd", "com.apple.pasteboard.1"]

needs_sandbox_exec = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("sandbox-exec") is None,
    reason="needs macOS's sandbox-exec",
)


def _short_dir() -> str:
    """A folder short enough for a socket path under it (a pytest tmp_path on macOS is not), and
    for a home whose run folders are 48 bytes long (`padded_home`): ``/private/tmp``'s length."""
    base = os.path.realpath(tempfile.gettempdir())
    return base if len(os.fsencode(base)) <= len("/private/tmp") else "/tmp"


@pytest.fixture
def stub_bins(monkeypatch):
    """The wrap's own binaries at fixed paths, so the argv it composes is read on any host."""
    monkeypatch.setattr(sandbox, "_resolve_enforcement_bin", lambda name: f"/usr/bin/{name}")


@pytest.fixture
def short_home(monkeypatch):
    """A home with a short path inside a folder standing for the owner's ``~``, in a folder of
    the test's own, which is removed after."""
    root = Path(tempfile.mkdtemp(prefix="pct-", dir=_short_dir())).resolve()
    user = root / "u"
    home = user / ".personalclaw"
    (home / "workspace").mkdir(parents=True)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture(params=[48, 63])
def padded_home(request, monkeypatch):
    """A home in a short folder of the test's own, its name padded so a run's own folder is
    ``request.param`` bytes long; the folder is removed after."""
    root = Path(tempfile.mkdtemp(prefix="pct-", dir=_short_dir())).resolve()
    run = len(os.fsencode(f"/{sandbox.SANDBOX_TMP}/{_RUN}"))
    pad = request.param - len(os.fsencode(root)) - 1 - run
    try:
        assert pad > 0, f"{root} leaves no room for a {request.param}-byte run folder"
        home = root / ("h" * pad)
        home.mkdir()
        monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
        monkeypatch.setattr(loader, "config_dir", lambda: home)
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: root))
        yield request.param
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _signs_in(dialect: str) -> bool:
    return get_dialect(dialect).signs_in_through_the_keychain()


def _wrap_command(mode: str):
    return lambda argv: sandbox.wrap_argv(argv, mode=mode)


def _wrap_session(dialect: str):
    return lambda argv: sandbox.wrap_program_argv(argv, keychain=_signs_in(dialect))


def _run(wrap, argv: list[str]) -> subprocess.CompletedProcess:
    wrapped, cleanup = wrap(argv)
    try:
        return subprocess.run(wrapped, capture_output=True, text=True, timeout=60)
    finally:
        sandbox.remove_wrap(cleanup)


def _sandboxed(argv: list[str]) -> subprocess.CompletedProcess:
    """*argv* through the real wrap, with the network on (an agent CLI's), so a refusal is the
    socket rule's and not the network's."""
    return _run(_wrap_session("codex"), argv)


# closest: test_both_backends_show_the_one_list (tests/test_the_home_a_sandbox_is_shown_holds_no_secret_and_no_copy.py); not extended because it reads a profile made for no run, and this one a run's  # noqa: E501
def test_the_profile_shows_a_run_its_own_folder_alone():
    """Of the home's runs' folders a run reads and writes its own alone, and no run writes the
    folder they are in, nor another home's."""
    from personalclaw.owner_only import audit_homes

    base = sandbox._scratch_base()
    own = os.path.join(base, _RUN)
    lines = sandbox._build_seatbelt_profile("strict", scratch=own).splitlines()
    shown = [line for line in lines if line.startswith("(allow ") and base in line]
    assert shown == [
        f'(allow file-write* file-link file-clone (subpath "{own}"))',
        f'(allow file-read* file-link file-clone (subpath "{own}"))',
    ]
    mine = f'(require-all (subpath "{base}") (require-not (subpath "{own}")))'
    assert f"(deny file-write* {mine})" in lines
    for home in audit_homes():
        for spelling in {os.path.abspath(home), os.path.realpath(home)}:
            folder = os.path.join(spelling, sandbox.SANDBOX_TMP)
            if folder != base:
                assert f'(deny file-write* (subpath "{folder}"))' in lines, folder


# closest: test_the_profile_shows_a_run_its_own_folder_alone; not extended because it reads the file rules, and this the socket rule  # noqa: E501
def test_one_refusal_holds_every_socket_but_the_resolvers_and_the_runs_own():
    """One rule refuses a connection to any unix socket, with the resolver's and the run's own
    folder excepted inside it, and no rule allows one back, so the refusal holds wherever it sits
    in the profile."""
    own = os.path.join(sandbox._scratch_base(), _RUN)
    lines = sandbox._build_seatbelt_profile("strict", scratch=own).splitlines()
    (rule,) = [line for line in lines if "unix-socket" in line and "require-not" in line]
    every = '(deny network-outbound (require-all (remote unix-socket (subpath "/"))'
    assert rule.startswith(every)
    kinds = re.findall(r'\(require-not \(remote unix-socket \((\S+) "([^"]+)"\)\)\)', rule)
    folders = ("/var/run", os.path.realpath("/var/run"))
    resolver = [os.path.join(folder, "mDNSResponder") for folder in folders]
    assert kinds == [("path-literal", p) for p in dict.fromkeys(resolver)] + [("subpath", own)]
    assert [line for line in lines if line.startswith("(allow network")] == []


# closest: test_creates_temp_profile (tests/test_sandbox_argv.py); not extended because it reads the profile alone, and this the run's folder  # noqa: E501
def test_a_run_gets_a_fresh_0700_folder_in_the_home_as_its_tmpdir(stub_bins):
    """Each run's ``TMPDIR`` is a folder of its own, 0700, in the home's ``sandbox-tmp``, named by
    its profile and before ``sandbox-exec`` starts. A second run gets another, and each goes when
    its wrap is removed."""
    first, profile = sandbox.sandbox_exec_argv(["/bin/true"], "strict")
    second, other = sandbox.sandbox_exec_argv(["/bin/true"], "strict")
    folders: list[str] = []
    try:
        for argv, made in ((first, profile), (second, other)):
            (named,) = [arg for arg in argv if arg.startswith("TMPDIR=")]
            folder = named.removeprefix("TMPDIR=")
            assert argv.index(named) < argv.index("/usr/bin/sandbox-exec")
            assert os.path.dirname(folder) == sandbox._scratch_base()
            assert stat.S_IMODE(os.lstat(folder).st_mode) == 0o700
            assert sandbox._scratch_of(made) == folder
            folders.append(folder)
        assert folders[0] != folders[1]
    finally:
        sandbox.remove_wrap(profile)
        sandbox.remove_wrap(other)
    assert [f for f in folders if os.path.lexists(f)] == []


# closest: test_a_run_gets_a_fresh_0700_folder_in_the_home_as_its_tmpdir; not extended because it reads the run's folder on macOS, and this the file each system's run starts from  # noqa: E501
@pytest.mark.parametrize("wrap", [sandbox.sandbox_exec_argv, sandbox.namespace_argv])
def test_the_file_a_run_starts_from_is_in_the_home_whatever_tmpdir_is(
    stub_bins, tmp_path, monkeypatch, wrap
):
    """The profile (macOS) and the launcher (Linux) are made in the home's ``sandbox-tmp``, which
    is 0700, are the owner's alone, and leave nothing in the caller's temp folder. Both go when
    the wrap is removed."""
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(caller))
    made = wrap(["/bin/true"], "strict")
    path = made[1]
    try:
        assert os.path.dirname(path) == sandbox._scratch_base()
        assert stat.S_IMODE(os.lstat(sandbox._scratch_base()).st_mode) == 0o700
        assert stat.S_IMODE(os.lstat(path).st_mode) & 0o077 == 0
        assert os.listdir(caller) == []
    finally:
        sandbox.remove_wrap(path)
    assert os.listdir(sandbox._scratch_base()) == []


# closest: test_the_file_a_run_starts_from_is_in_the_home_whatever_tmpdir_is; not extended because it reads the files a wrap makes, and this the check before any wrap  # noqa: E501
def test_the_sandbox_exec_check_makes_no_file(stub_bins, monkeypatch):
    """The check of whether ``sandbox-exec`` works hands its profile over as an argument."""
    asked: list[list[str]] = []

    def answers(argv, **_):
        asked.append(argv)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox.subprocess, "run", answers)
    monkeypatch.setattr(sandbox.tempfile, "mkstemp", lambda **_: pytest.fail("made a file"))
    assert sandbox._probe_sandbox_exec.__wrapped__() is True
    assert asked == [
        ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)", "/usr/bin/env", "-i"]
    ]


# closest: test_the_file_a_run_starts_from_is_in_the_home_whatever_tmpdir_is; not extended because it reads where the file is, and this opens it from a real run  # noqa: E501
@needs_sandbox_exec
@pytest.mark.parametrize("mode", ["standard", "cc", "strict"])
def test_macos_a_command_neither_reads_nor_changes_a_runs_profile(short_home, mode):
    """A command can't open its own profile, nor another run's, for reading or for writing."""
    script = (
        'echo ran; for f in "$@"; do'
        ' (cat "$f" > /dev/null) 2> /dev/null && echo read;'
        ' (echo >> "$f") 2> /dev/null && echo changed; done; true'
    )
    _argv, other = sandbox.wrap_argv(["/usr/bin/true"], mode)
    argv, own = sandbox.wrap_argv(["/bin/sh", "-c", script, "sh", "OWN", "OTHER"], mode)
    named = [{"OWN": own, "OTHER": other}.get(arg, arg) for arg in argv]
    before = Path(other).read_bytes()
    try:
        run = subprocess.run(named, capture_output=True, text=True, timeout=60)
        assert run.returncode == 0 and run.stdout.split() == ["ran"], run
        assert Path(other).read_bytes() == before
    finally:
        sandbox.remove_wrap(own)
        sandbox.remove_wrap(other)


# closest: test_a_run_gets_a_fresh_0700_folder_in_the_home_as_its_tmpdir; not extended because it reads a short home's folder, and this the warning a long one's gets  # noqa: E501
def test_a_runs_folder_past_64_bytes_is_made_with_a_warning_that_names_its_length(
    stub_bins, tmp_path, monkeypatch, caplog
):
    """A home whose path makes the run's folder long still gets it there, with one warning that
    names the length, since a socket made in it may not fit; the run is not refused."""
    home = tmp_path / ("h" * 64)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    caplog.set_level("WARNING", logger=sandbox.logger.name)
    _argv, profile = sandbox.sandbox_exec_argv(["/bin/true"], "strict")
    try:
        folder = sandbox._scratch_of(profile)
        assert os.path.isdir(folder)
        logged = [r.getMessage() for r in caplog.records if r.name == sandbox.logger.name]
        (warned,) = [message for message in logged if "socket" in message]
        assert str(len(os.fsencode(folder))) in warned
    finally:
        sandbox.remove_wrap(profile)


# closest: test_a_run_gets_a_fresh_0700_folder_in_the_home_as_its_tmpdir; not extended because it wraps in a home that is there, and this in one not made yet  # noqa: E501
def test_a_wrap_in_a_home_not_made_yet_makes_it_0700(stub_bins, tmp_path, monkeypatch):
    """The run's folder needs the home, so a wrap before anything else made it makes it, 0700,
    as the loader makes it."""
    home = tmp_path / "fresh"
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    _argv, profile = sandbox.sandbox_exec_argv(["/bin/true"], "strict")
    try:
        assert stat.S_IMODE(os.lstat(home).st_mode) == 0o700
        assert os.path.isdir(sandbox._scratch_of(profile))
    finally:
        sandbox.remove_wrap(profile)


# closest: test_an_unresolvable_enforcement_binary_refuses_before_writing_a_profile (tests/test_sandbox_argv.py); not extended because that refuses for a missing program, and this for a folder  # noqa: E501
def test_a_runs_folder_that_cannot_be_made_refuses_the_wrap_and_leaves_no_profile(
    stub_bins, tmp_path, monkeypatch
):
    """Where the folder the runs' folders are in is a link, the wrap is refused before a profile
    is made, and nothing is made or removed through the link. Where only the run's own folder
    can't be made, the profile made first is gone."""
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "left").mkdir(parents=True)
    loader.config_dir()
    os.symlink(elsewhere, sandbox._scratch_base())
    made: list[str] = []
    real = tempfile.mkstemp

    def spy(*args, **kwargs):
        fd, path = real(*args, **kwargs)
        if kwargs.get("prefix") == sandbox._PROFILE_PREFIX:
            made.append(path)
        return fd, path

    monkeypatch.setattr(sandbox.tempfile, "mkstemp", spy)
    with pytest.raises(sandbox.SandboxEnforcementUnavailable, match="temp folder"):
        sandbox.sandbox_exec_argv(["/bin/true"], "strict")
    assert made == []
    assert [p.name for p in elsewhere.iterdir()] == ["left"]

    os.unlink(sandbox._scratch_base())
    monkeypatch.setattr(sandbox, "_scratch_of", lambda _: str(tmp_path / "not-there" / "run"))
    with pytest.raises(sandbox.SandboxEnforcementUnavailable, match="temp folder"):
        sandbox.sandbox_exec_argv(["/bin/true"], "strict")
    assert len(made) == 1 and not os.path.lexists(made[0])


# closest: test_the_title_parser_is_published_and_is_the_dashboards_own (tests/test_sdk_exports_what_apps_copied.py); not extended because it pins the chat title parser, and this the wrap's remover  # noqa: E501
def test_the_sdk_hands_apps_the_sandboxs_own_remover():
    """An app removes what its wrap made with the call core uses, published beside the wrap."""
    from personalclaw.sdk import util
    from personalclaw.sdk.util import sandbox_remove_wrap

    assert "sandbox_remove_wrap" in util.__all__
    assert sandbox_remove_wrap is sandbox.remove_wrap


# closest: test_a_runs_folder_that_cannot_be_made_refuses_the_wrap_and_leaves_no_profile; not extended because that one makes a run's folder, and this removes one  # noqa: E501
@pytest.mark.parametrize("suffix", [".sb", ".py"])
def test_a_name_no_wrap_made_reaches_no_removal(tmp_path, monkeypatch, suffix):
    """A cleanup path whose random part is not only lowercase letters, digits and ``_`` reaches
    no removal, for a profile's name or a launcher's: ``..`` (the home) and ``.`` (the folder of
    every run's). Nor does a folder that is not in the runs' folder itself. A run's own name
    reaches it once. The removal is a recorder in every case."""
    home = tmp_path / "home"
    (home / "workspace").mkdir(parents=True)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    base = sandbox._scratch_base()
    if not base or not Path(base).resolve().is_relative_to(tmp_path.resolve()):
        pytest.fail(f"the runs' folder {base!r} is not the test's own")
    Path(base, _RUN).mkdir(parents=True)
    sentinel = home / "sentinel"
    sentinel.write_text("kept\n")
    removed: list[str] = []

    def recorder(path, *_args, **_kwargs) -> None:
        removed.append(os.fspath(path))

    monkeypatch.setattr(sandbox.shutil, "rmtree", recorder)
    cases = [
        (f"{sandbox._PROFILE_PREFIX}..{suffix}", 0),
        (f"{sandbox._PROFILE_PREFIX}.{suffix}", 0),
        (f"{sandbox._PROFILE_PREFIX}{_RUN}{suffix}", 1),
    ]
    for name, reached in cases:
        removed.clear()
        assert sandbox.shutil.rmtree is recorder
        sandbox.remove_wrap(str(tmp_path / name))
        assert len(removed) == reached, (name, removed)
    assert removed == [os.path.join(base, _RUN)]

    removed.clear()
    for above in (str(home), base, os.path.join(base, _RUN, "deeper")):
        assert sandbox.shutil.rmtree is recorder
        sandbox._remove_scratch(above)
    assert removed == []
    assert sentinel.read_text() == "kept\n" and Path(base, _RUN).is_dir()


# closest: test_each_copy_a_home_keeps_is_state_the_inventory_leaves_out (tests/test_the_home_a_sandbox_is_shown_holds_no_secret_and_no_copy.py); not extended because it reads the copies' names, and this the runs' folder  # noqa: E501
def test_the_runs_folders_are_no_state_and_no_sandbox_is_shown_them_whole():
    """No snapshot or backup takes the runs' folders, and the home view holds the folder they are
    in, so a run is shown its own by its own rule alone."""
    assert sandbox.SANDBOX_TMP in IGNORED
    assert sandbox.SANDBOX_TMP in sandbox.home_view_holds()
    assert sandbox.SANDBOX_TMP not in sandbox.home_view_admits()


_MANAGER = (
    "import os\n"
    "from multiprocessing.managers import SyncManager\n"
    "print(len(os.fsencode(os.environ['TMPDIR'])))\n"
    "manager = SyncManager()\n"
    "manager.start()\n"
    "print(manager.dict(seen=1)['seen'])\n"
    "manager.shutdown()\n"
)

_CONNECT = (
    "import socket, sys\n"
    "client = socket.socket(socket.AF_UNIX)\n"
    "client.connect(sys.argv[1])\n"
    "print('in')\n"
)


def _listening(folder: Path) -> socket.socket:
    """A socket of the test's own, listening outside the run's folder."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(folder / "s"))
    server.listen(1)
    return server


# closest: test_a_sandboxed_client_reaches_no_tmux_server (tests/test_no_sandbox_reaches_a_tmux_server.py); not extended because it asserts a refusal, and this the run's own folder  # noqa: E501
@needs_sandbox_exec
def test_a_python_manager_starts_inside_the_sandbox(padded_home):
    """A command's own sockets work with a run's folder of 48 bytes and of 63, the bound: a
    multiprocessing manager binds its socket in the run's ``TMPDIR`` and its client connects."""
    proc = _sandboxed([sys.executable, "-I", "-c", _MANAGER])
    assert (proc.returncode, proc.stdout.split()) == (0, [str(padded_home), "1"]), proc.stderr


# closest: test_a_python_manager_starts_inside_the_sandbox; not extended because it connects inside the run's folder, and this outside it  # noqa: E501
@needs_sandbox_exec
def test_a_socket_outside_the_runs_own_folder_is_refused(short_home):
    """A socket another program listens on, outside the run's folder, is refused."""
    server = _listening(short_home)
    try:
        proc = _sandboxed([sys.executable, "-I", "-c", _CONNECT, str(short_home / "s")])
    finally:
        server.close()
    assert proc.returncode != 0 and "in" not in proc.stdout.split()
    assert "Operation not permitted" in proc.stderr, proc.stderr


# closest: test_a_socket_outside_the_runs_own_folder_is_refused; not extended because it asserts the refusal, and this plants its absence  # noqa: E501
@needs_sandbox_exec
def test_planted_red_without_the_socket_rule_the_same_connect_gets_in(short_home, monkeypatch):
    """The refusal above is the rule's: with the rule dropped, the same connect gets in."""
    monkeypatch.setattr(sandbox, "_unix_socket_rules", lambda scratch="": [])
    server = _listening(short_home)
    try:
        proc = _sandboxed([sys.executable, "-I", "-c", _CONNECT, str(short_home / "s")])
    finally:
        server.close()
    assert (proc.returncode, proc.stdout.split()) == (0, ["in"]), proc.stderr


_LOOKUP = (
    "import ctypes, sys\n"
    "lib = ctypes.CDLL('/usr/lib/libSystem.B.dylib')\n"
    "bootstrap = ctypes.c_uint32.in_dll(lib, 'bootstrap_port')\n"
    "port = ctypes.c_uint32()\n"
    "kr = lib.bootstrap_look_up(bootstrap, sys.argv[1].encode(), ctypes.byref(port))\n"
    "if kr == 0:\n"
    "    lib.mach_port_deallocate(ctypes.c_uint32.in_dll(lib, 'mach_task_self_'), port)\n"
    "print(kr)\n"
)

_REFUSED = {
    "a bash action": _wrap_command("auto"),
    "a scheduled script": _wrap_command("standard"),
    "the native agent's shell at cc": _wrap_command("cc"),
    "the native agent's shell at strict": _wrap_command("strict"),
    "a Codex session": _wrap_session("codex"),
    "a Gemini CLI or Kiro CLI session": _wrap_session(""),
}


def _looks_up(wrap, service: str) -> int:
    """The answer to a name lookup of *service* from inside the sandbox *wrap* makes: the lookup
    alone, with no message sent to the service."""
    proc = _run(wrap, [sys.executable, "-I", "-c", _LOOKUP, service])
    assert proc.returncode == 0, proc.stderr
    return int(proc.stdout.strip())


# closest: test_a_sandboxed_client_reaches_no_tmux_server (tests/test_no_sandbox_reaches_a_tmux_server.py); not extended because it holds a socket, and this a service  # noqa: E501
@needs_sandbox_exec
@pytest.mark.parametrize("context", sorted(_REFUSED))
def test_no_context_but_claude_codes_session_looks_up_the_keychain(context):
    """Each context but Claude Code's session is refused the keychain's service."""
    assert _looks_up(_REFUSED[context], _KEYCHAIN) != 0


# closest: test_no_context_but_claude_codes_session_looks_up_the_keychain; not extended because it asserts the refusals, and this their positive control  # noqa: E501
@needs_sandbox_exec
def test_claude_codes_session_looks_up_the_keychain():
    """Claude Code's own session reaches the keychain's service, where it reads its sign-in."""
    assert _looks_up(_wrap_session("claude-code"), _KEYCHAIN) == 0


# closest: test_claude_codes_session_looks_up_the_keychain; not extended because it reads the one service that session is let reach, and this the two it is not  # noqa: E501
@needs_sandbox_exec
@pytest.mark.parametrize("service", _HELD_SERVICES)
def test_no_sandbox_looks_up_what_opens_an_app_or_holds_the_clipboard(service):
    """Not even the most open profile, Claude Code's session, reaches the service that opens an
    app or a document, or the clipboard's."""
    assert _looks_up(_wrap_session("claude-code"), service) != 0


# closest: test_no_context_but_claude_codes_session_looks_up_the_keychain; not extended because it asserts the refusals, and this plants their absence  # noqa: E501
@needs_sandbox_exec
@pytest.mark.parametrize("service", [_KEYCHAIN, *_HELD_SERVICES])
def test_planted_red_without_the_service_rules_each_lookup_is_answered(service, monkeypatch):
    """The refusals above are the rules': with them dropped, each name is answered."""
    monkeypatch.setattr(sandbox, "_ipc_rules", lambda keychain=False: [])
    assert _looks_up(_wrap_session("codex"), service) == 0


# closest: test_strict_denies_all_dirs (tests/test_sandbox_argv.py); not extended because it reads the file rules, and this the rules no test may run against a real app  # noqa: E501
@pytest.mark.parametrize("keychain", [False, True])
def test_the_profile_holds_apple_events_the_launch_tools_and_the_keychain_tool(keychain):
    """No Apple event, and no run of the programs that front launchd, an app or the clipboard,
    in any profile; the keychain's tool and service only where the keychain is let in. Read
    from the profile, since running them would reach a real app or the real clipboard."""
    lines = sandbox._build_seatbelt_profile("standard", keychain=keychain).splitlines()
    assert "(deny appleevent-send)" in lines
    for path in ("/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript"):
        assert f'(deny process-exec* (literal "{path}"))' in lines
    for path in ("/usr/bin/pbcopy", "/usr/bin/pbpaste"):
        assert f'(deny process-exec* (literal "{path}"))' in lines
    held = [
        '(deny process-exec* (literal "/usr/bin/security"))',
        f'(deny mach-lookup (global-name "{_KEYCHAIN}"))',
    ]
    assert [rule in lines for rule in held] == [not keychain, not keychain]


def _an_echo_of_the_tests_own(folder: Path) -> str:
    """A script in *folder* that prints its arguments: a program the test owns, which a held-program
    rule can be pointed at and run against with no real app or tool reached."""
    echo = folder / "echo"
    echo.write_text('#!/bin/sh\necho "$@"\n', encoding="utf-8")
    echo.chmod(0o755)
    return str(echo)


# closest: test_the_profile_holds_apple_events_the_launch_tools_and_the_keychain_tool; not extended because it reads the real programs' rules, and this runs one on a program the test owns  # noqa: E501
@needs_sandbox_exec
def test_a_held_program_is_refused_its_run_and_runs_with_the_rule_dropped(tmp_path, monkeypatch):
    """The rule that holds the programs fronting launchd, an app or the clipboard refuses the
    program it names: pointed at the test's own ``echo``, the run is refused, and with the rules
    dropped the same program runs."""
    echo = _an_echo_of_the_tests_own(tmp_path)
    monkeypatch.setattr(sandbox, "_HELD_PROGRAMS", (echo,))
    refused = _run(_wrap_session("claude-code"), [echo, "ran"])
    monkeypatch.setattr(sandbox, "_ipc_rules", lambda keychain=False: [])
    ran = _run(_wrap_session("claude-code"), [echo, "ran"])
    assert refused.returncode != 0 and "ran" not in refused.stdout.split(), refused.stdout
    assert (ran.returncode, ran.stdout.strip()) == (0, "ran"), ran.stderr


# closest: test_a_held_program_is_refused_its_run_and_runs_with_the_rule_dropped; not extended because it drops the rules, and this lets the keychain in by the session's dialect  # noqa: E501
@needs_sandbox_exec
def test_the_keychain_tool_runs_in_claude_codes_session_alone(tmp_path, monkeypatch):
    """Pointed at the test's own ``echo``, the keychain tool's rule refuses the run in a Codex
    session and lets it run in Claude Code's."""
    echo = _an_echo_of_the_tests_own(tmp_path)
    monkeypatch.setattr(sandbox, "_KEYCHAIN_PROGRAM", echo)
    refused = _run(_wrap_session("codex"), [echo, "ran"])
    ran = _run(_wrap_session("claude-code"), [echo, "ran"])
    assert refused.returncode != 0 and "ran" not in refused.stdout.split(), refused.stdout
    assert (ran.returncode, ran.stdout.strip()) == (0, "ran"), ran.stderr


# closest: test_one_refusal_holds_every_socket_but_the_resolvers_and_the_runs_own; not extended because it reads the one refusal, and this where the tmux folders' denies sit  # noqa: E501
def test_the_tmux_folders_denies_come_after_every_other_socket_rule():
    """The tmux folders' socket denies are kept beside the one refusal, after every other rule
    on a unix socket, so no rule after them lets one of those sockets back in."""
    own = os.path.join(sandbox._scratch_base(), _RUN)
    lines = sandbox._build_seatbelt_profile("strict", scratch=own).splitlines()
    held = sandbox._held_socket_rules()
    denies = [lines.index(rule) for rule in held]
    others = [n for n, line in enumerate(lines) if "unix-socket" in line and line not in held]
    assert denies and others and max(others) < min(denies)


# closest: test_the_profile_holds_apple_events_the_launch_tools_and_the_keychain_tool; not extended because it reads a profile, and this which session asks for one  # noqa: E501
def test_only_claude_codes_dialect_signs_in_through_the_keychain():
    """Of the dialects, Claude Code's alone keeps its CLI's sign-in in the keychain."""
    assert {name for name in _DIALECTS if _signs_in(name)} == {"claude-code"}
    assert not _signs_in("")


# closest: test_only_claude_codes_dialect_signs_in_through_the_keychain; not extended because it reads the dialects, and this the two places a session's CLI is started from  # noqa: E501
def test_each_seat_that_starts_an_agent_cli_hands_its_tier_the_dialects_answer(
    tmp_path, monkeypatch
):
    """A one-session client and a pooled connection each start their CLI through a tier with
    the keychain let in for Claude Code's dialect alone."""
    import personalclaw.sandbox_providers as providers
    from personalclaw.acp.client import AcpClient
    from personalclaw.acp.session import AcpConnection

    asked: list[bool] = []

    class Stop(Exception):
        pass

    class Tier:
        def wrap(self, spec, argv):
            asked.append(spec.keychain)
            raise Stop

    monkeypatch.setattr(providers, "resolve_provider", lambda name: Tier())
    for name in ("claude-code", "codex", ""):
        dialect = get_dialect(name)
        client = AcpClient(work_dir=tmp_path, command=["cli"], dialect=dialect)
        with pytest.raises(Stop):
            asyncio.run(client._transport.spawn())
        with pytest.raises(Stop):
            asyncio.run(AcpConnection.spawn(command=["cli"], work_dir=tmp_path, dialect=dialect))
    assert asked == [True, True, False, False, False, False]


# closest: test_each_seat_that_starts_an_agent_cli_hands_its_tier_the_dialects_answer; not extended because it stops at the tier, and this is the host tier's own wrap  # noqa: E501
def test_the_host_tier_hands_the_keychain_answer_to_the_wrap(monkeypatch):
    """The ``none`` tier wraps with the keychain let in exactly when its spec says so."""
    from personalclaw.sandbox_providers.base import SandboxSpec
    from personalclaw.sandbox_providers.none import NoneSandboxProvider

    asked: list[bool] = []

    def wrap(argv, mode="auto", *, keychain=False):
        asked.append(keychain)
        return list(argv), None

    monkeypatch.setattr(sandbox, "wrap_program_argv", wrap)
    for keychain in (False, True):
        NoneSandboxProvider().wrap(SandboxSpec(mode="standard", keychain=keychain), ["cli"])
    assert asked == [False, True]


def _no_wrap(monkeypatch) -> list[str]:
    """Each of the sandbox's wraps made to fail the test where it is called; the names of those
    that were."""
    called: list[str] = []

    def refused(name: str):
        def wrap(*_args, **_kwargs):
            called.append(name)
            raise AssertionError(f"sandbox.{name} was called")

        return wrap

    for name in ("wrap_argv", "wrap_program_argv", "namespace_argv", "sandbox_exec_argv"):
        monkeypatch.setattr(sandbox, name, refused(name))
    return called


class _Answered:
    """A finished process standing for one a seam started, answering *out*."""

    returncode = 0

    def __init__(self, out: bytes) -> None:
        self._out = out

    async def communicate(self, _input: bytes | None = None) -> tuple[bytes, bytes]:
        return self._out, b""


def _started_outside(monkeypatch, out: bytes = b"") -> list[list[str]]:
    """The ceiling seam (``sandbox.create_subprocess_limited``) stood in for: the argv of each
    spawn through it, each answered with *out*."""
    started: list[list[str]] = []

    async def limited(*argv: str, **_kwargs: object) -> _Answered:
        started.append(list(argv))
        return _Answered(out)

    monkeypatch.setattr(sandbox, "create_subprocess_limited", limited)
    return started


# closest: test_docker_is_registered_as_a_builtin (tests/test_sandbox_docker.py); not extended because it reads the registry, and this the seam the probe runs through  # noqa: E501
def test_the_docker_daemon_probe_runs_outside_the_sandbox(monkeypatch):
    """Every sandboxed command is refused a container engine's daemon socket. PersonalClaw's own
    probe of the daemon runs outside the sandbox: the docker client as it is, with no wrap."""
    from personalclaw.sandbox_providers import docker

    called = _no_wrap(monkeypatch)
    asked: list[list[str]] = []

    def answer(argv, **_kwargs):
        asked.append(list(argv))
        return subprocess.CompletedProcess(argv, 0, stdout="27.0.1\n", stderr="")

    monkeypatch.setattr(docker.shutil, "which", lambda name: f"/usr/local/bin/{name}")
    monkeypatch.setattr(docker.subprocess, "run", answer)

    assert docker._daemon_ping() is True
    assert asked == [["docker", "version", "--format", "{{.Server.Version}}"]] and not called


# closest: test_argv_uid_aligned_bind_mount_over_workspace (tests/test_sandbox_docker.py); not extended because it reads the argv, and this the seam the container starts through  # noqa: E501
def test_the_docker_tiers_container_starts_outside_the_sandbox(monkeypatch, tmp_path):
    """The Docker sandbox tier starts its container with the docker client outside the sandbox,
    through the ceiling seam alone, the command it was given inside the container."""
    from personalclaw.sandbox import ResourceCeilings
    from personalclaw.sandbox_providers import docker
    from personalclaw.sandbox_providers.base import SandboxSpec

    called = _no_wrap(monkeypatch)
    started = _started_outside(monkeypatch)
    monkeypatch.setattr(docker, "docker_available", lambda **_kwargs: True)
    spec = SandboxSpec(ceilings=ResourceCeilings(nofile=1024, max_pids=0, max_rss_mb=0))
    handle = docker.DockerSandboxProvider().wrap(spec, ["sh", "-c", "true"])
    asyncio.run(handle.exec(cwd=str(tmp_path)))

    assert len(started) == 1 and started[0][:2] == ["docker", "run"], started
    assert started[0][-3:] == ["sh", "-c", "true"] and not called


# closest: test_the_docker_tiers_container_starts_outside_the_sandbox; not extended because that one is the sandbox tier, and this a workflow's own container  # noqa: E501
@pytest.mark.parametrize("binary", ["docker", "nerdctl"])
def test_a_workflows_container_backend_runs_its_client_outside_the_sandbox(monkeypatch, binary):
    """A workflow's container environment drives its engine's client outside the sandbox,
    through the ceiling seam alone."""
    from personalclaw.workflows.container_env import CliContainerBackend

    called = _no_wrap(monkeypatch)
    started = _started_outside(monkeypatch)
    result = asyncio.run(CliContainerBackend(binary).remove("pclaw-run-1"))

    assert result.ok and started == [[binary, "rm", "--force", "pclaw-run-1"]] and not called


# closest: test_the_docker_tiers_container_starts_outside_the_sandbox; not extended because that one starts a container, and this the desktop driver  # noqa: E501
def test_computer_use_drives_the_desktop_outside_the_sandbox(monkeypatch):
    """Every sandboxed command is refused the display server's socket (X11's in ``/tmp``,
    Wayland's in the runtime folder, on Linux). Computer use's desktop driver runs outside the
    sandbox, through the ceiling seam alone, and its answer comes back."""
    from personalclaw.computer_use import service

    called = _no_wrap(monkeypatch)
    started = _started_outside(monkeypatch, out=b'{"apps": []}')
    answer = asyncio.run(service._run_driver("list_apps", {}, tool="computer_list_apps"))

    assert answer == {"apps": []} and len(started) == 1, (answer, started)
    assert started[0][-2:] == ["-m", service.DRIVER_CHILD_MODULE] and not called


# closest: test_one_refusal_holds_every_socket_but_the_resolvers_and_the_runs_own; not extended because it reads the profile, and this which children are handed the agent  # noqa: E501
def test_only_the_program_an_app_asks_for_is_handed_the_ssh_agent(tmp_path, monkeypatch):
    """The owner's SSH agent (``SSH_AUTH_SOCK``) is handed to the program an app asks for it for
    (``sdk.util.child_process_env(ssh_agent=True)``) and to no other child: not an app's other
    children, not a run's shell, not a bash action. GnuPG's agent's name is handed to none."""
    from personalclaw import run_bounds
    from personalclaw.sdk.util import child_process_env

    agent = str(tmp_path / "agent.sock")
    monkeypatch.setenv("SSH_AUTH_SOCK", agent)
    monkeypatch.setenv("GPG_AGENT_INFO", f"{tmp_path / 'S.gpg-agent'}:0:1")
    asked = child_process_env(ssh_agent=True)

    assert asked.get("SSH_AUTH_SOCK") == agent and "GPG_AGENT_INFO" not in asked
    others = [
        child_process_env(),
        run_bounds.shell_env(site="native-bash"),
        sandbox.build_child_env(site="bash-action"),
    ]
    for env in others:
        assert "SSH_AUTH_SOCK" not in env and "GPG_AGENT_INFO" not in env, sorted(env)


#: A client that says whether ``SSH_AUTH_SOCK`` is named in its environment, then connects to
#: the socket at ``argv[1]``: ``in`` when it gets in, else ``out``.
_AGENT_CLIENT = (
    "import os, socket, sys\n"
    "print('named' if 'SSH_AUTH_SOCK' in os.environ else 'unnamed')\n"
    "client = socket.socket(socket.AF_UNIX)\n"
    "try:\n"
    "    client.connect(sys.argv[1])\n"
    "    print('in')\n"
    "except OSError:\n"
    "    print('out')\n"
)


# closest: test_a_socket_outside_the_runs_own_folder_is_refused; not extended because it names no agent, and this hands the command the agent's name  # noqa: E501
@needs_sandbox_exec
def test_a_sandboxed_command_reaches_no_ssh_agent_by_name_or_by_socket(short_home, monkeypatch):
    """A command sandboxed for a run, under any app, does not reach the owner's SSH agent: with
    the agent's socket (the test's own) named in the gateway's environment, the name is taken off
    the command's and its connect to the socket is refused."""
    agent = short_home / "agent"
    agent.mkdir()
    server = _listening(agent)
    monkeypatch.setenv("SSH_AUTH_SOCK", str(agent / "s"))
    try:
        argv = [sys.executable, "-I", "-c", _AGENT_CLIENT, str(agent / "s")]
        proc = _run(_wrap_command("standard"), argv)
    finally:
        server.close()

    assert proc.returncode == 0 and proc.stdout.split() == ["unnamed", "out"], proc
