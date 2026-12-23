"""The sandbox fences the owner-only NAMES in the home, not whichever files sit there at start.

Measured on `main` with PersonalClaw's own Linux launcher, run as an unprivileged user in a
Linux 6.18 container, and with its own macOS profile:

* **Linux, a missing file.** The launcher bound each owner-only path onto itself read-only, but
  only if it existed. With no ``config.json`` when the shell started, ``echo evil >
  <home>/config.json`` wrote it.
* **Linux, a replaced file.** A bind holds an inode, and the kernel dissolves a bind whose file
  is replaced. The gateway writes ``config.json`` by writing a new file and renaming it over the
  old one, so after the owner's first settings change the running shell wrote ``config.json``.
* **Both, the home moved aside.** The profile and the launcher name paths. ``mv <home> x; mkdir
  -p <home>/hooks; echo evil > <home>/config.json`` gave the gateway a new home under the old path
  on Linux. On macOS ``mv <home> x; echo evil > x/config.json; echo … > x/hooks/pre.sh; mv x
  <home>`` did the same without leaving a trace.

Now the Linux launcher binds the home itself read-only and binds back writable only where a
sandbox writes (``sandbox_writes``), so an owner-only name is refused whether it exists or not and
however often it is replaced. A mount point cannot be renamed, so the home stays where it is, and
each folder above it that the owner could rename is bound onto itself. The macOS profile denies
writes to the home's own entry and to those folders' entries (a literal names the folder alone).
The price: the shell cannot add, remove or rename an entry at the top of the home.

With the sandbox off none of that applies, so the rest of this file checks that the two layers
that do not depend on it still hold: the screen that refuses a command naming one of these paths,
and the owner's yes that an agent hook waits for.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import select
import shutil
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

import namespace_sandbox
import pytest

import personalclaw.config.loader as loader

_OWNER_ONLY = [
    "agents",
    "config.json",
    "grants",
    "hooks",
    "install-origin.json",
    "install-origin.lock",
    "mcp.json",
]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A home inside a folder that stands for the owner's `~`, with a workspace in it."""
    user = tmp_path / "user"
    pc = user / ".personalclaw"
    (pc / "workspace").mkdir(parents=True)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(pc))
    monkeypatch.setattr(loader, "config_dir", lambda: pc)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    return pc


# ── what the fence is built from ──


def test_the_linux_fence_is_the_home_not_the_files_in_it(home):
    """🔴 Red on main: the launcher listed each owner-only PATH and bound it only if it existed."""
    from personalclaw.sandbox import _build_launcher_script

    real = os.path.realpath(home)
    for level in ("standard", "cc", "strict"):
        launcher = _build_launcher_script(level)
        compile(launcher, "<launcher>", "exec")
        assert f'OWNER_HOME = "{real}"' in launcher
        assert f"OWNER_ONLY_NAMES = {_OWNER_ONLY!r}".replace("'", '"') in launcher
        # The home is remounted read-only after the places written in are bound back writable.
        body = launcher[launcher.index("for target in PINNED:") :]
        assert body.index("for path in HOME_WRITES:") < body.index("_MS_REMOUNT | _MS_RDONLY")
        # Nothing is made in the owner's home on their behalf any more.
        assert "OWNER_ONLY:" not in launcher and "for target, is_dir in" not in launcher


def test_the_folders_the_owner_could_rename_are_pinned(home):
    """🔴 Red on main: nothing stopped the home, or a folder above it, from being moved aside."""
    from personalclaw.sandbox import _build_launcher_script, _build_seatbelt_profile, _pinned_dirs

    real = os.path.realpath(home)
    above = _pinned_dirs(realpath_only=True, include_home=False)
    # The owner owns `user/` and the test's tmp folder above it: both could be renamed.
    assert os.path.dirname(real) in above and real not in above
    assert "/" not in above and all(real.startswith(p + os.sep) for p in above)
    assert above == sorted(above, key=lambda p: p.count(os.sep)), "outermost first"
    assert f"PINNED = {above!r}".replace("'", '"') in _build_launcher_script("standard")

    profile = _build_seatbelt_profile("standard")
    assert f'(deny file-write* (literal "{real}"))' in profile
    for folder in above:
        assert f'(deny file-write* (literal "{folder}"))' in profile


def test_a_folder_the_owner_cannot_rename_is_left_alone(home, monkeypatch):
    """The floor: a folder whose parent the owner neither owns nor may write stays unpinned, so
    the profile does not refuse a `touch` of `/Users` or `/tmp` for nothing."""
    from personalclaw import sandbox

    real = os.path.realpath(home)
    monkeypatch.setattr(sandbox.os, "access", lambda p, mode: False)
    monkeypatch.setattr(sandbox.os, "getuid", lambda: -1)
    assert sandbox._pinned_dirs(realpath_only=True, include_home=False) == []
    assert sandbox._pinned_dirs(realpath_only=True, include_home=True) == [real]


# ── the fence, driven ──


@pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("sandbox-exec") is None,
    reason="the macOS profile is measured here; the Linux launcher below",
)
def test_macos_the_home_cannot_be_moved_aside_and_back(home):
    """🔴 Red on main: the shell moved the home aside, wrote config.json and a hook script under
    the new path, and moved it back."""
    from personalclaw.sandbox import sandbox_exec_argv

    (home / "hooks").mkdir()
    (home / "config.json").write_text("{}")
    real = os.path.realpath(home)
    script = (
        f'H="{real}"; mv "$H" "$H-aside" || exit 3; '
        'echo evil > "$H-aside/config.json"; echo x > "$H-aside/hooks/pre.sh"; '
        'mv "$H-aside" "$H"'
    )
    argv, profile = sandbox_exec_argv(["/bin/sh", "-c", script], "standard")
    try:
        run = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(profile)

    assert run.returncode == 3 and "Operation not permitted" in run.stderr
    assert (home / "config.json").read_text() == "{}"
    assert list((home / "hooks").iterdir()) == []


@pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("sandbox-exec") is None,
    reason="the macOS profile is measured here; the Linux launcher below",
)
def test_macos_the_shell_still_works_inside_the_home(home):
    """The floor: a literal names the folder alone, so what is inside it is untouched."""
    from personalclaw.sandbox import sandbox_exec_argv

    real = os.path.realpath(home)
    script = (
        f'cd "{real}/workspace" && echo x > a.txt && mkdir -p d/e && '
        f"python3 -c \"import os; os.makedirs('{real}/workspace/p', exist_ok=True)\""
    )
    argv, profile = sandbox_exec_argv(["/bin/sh", "-c", script], "standard")
    try:
        run = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(profile)

    assert run.returncode == 0, run.stderr
    assert (home / "workspace" / "d" / "e").is_dir() and (home / "workspace" / "p").is_dir()


def _launch(home: Path, command: str) -> subprocess.CompletedProcess:
    from personalclaw.sandbox import namespace_argv

    argv = namespace_argv(["/bin/sh", "-c", command], "standard")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(argv[1])


linux_only = namespace_sandbox.needs_it()


@linux_only
def test_linux_a_missing_config_is_refused(home):
    """🔴 Red on main: with no config.json when the shell started, the shell wrote one."""
    run = _launch(home, f'echo evil > "{home}/config.json"')

    assert run.returncode != 0 and not (home / "config.json").exists()


@linux_only
def test_linux_a_replaced_config_stays_refused(home):
    """🔴 Red on main: the gateway's own save (a new file renamed over the old) dissolved the bind,
    and the shell then wrote config.json."""
    (home / "config.json").write_text("{}")

    def owner_saves() -> None:
        time.sleep(1.0)
        fd, tmp = tempfile.mkstemp(dir=home)
        os.write(fd, b'{"owner": 1}')
        os.close(fd)
        os.replace(tmp, home / "config.json")

    saver = threading.Thread(target=owner_saves)
    saver.start()
    run = _launch(home, f'sleep 2.5; echo evil > "{home}/config.json"')
    saver.join()

    assert run.returncode != 0
    assert (home / "config.json").read_text() == '{"owner": 1}'


@linux_only
def test_linux_the_home_cannot_be_moved_aside(home):
    """🔴 Red on main: the shell moved the home aside and made a new one under the same path."""
    (home / "config.json").write_text("{}")
    run = _launch(
        home, f'mv "{home}" "{home}-aside" && mkdir -p "{home}" && echo evil > "{home}/config.json"'
    )

    assert run.returncode != 0 and (home / "config.json").read_text() == "{}"


@linux_only
def test_linux_the_shell_still_works_in_the_homes_folders(home):
    """The floor, and the price. Writes inside the workspace work; an existing file at the top of
    the home and a new entry there are not written, on Linux."""
    (home / "notes.jsonl").write_text("")
    run = _launch(home, f'echo x > "{home}/workspace/a.txt" && mkdir -p "{home}/workspace/d/e"')
    assert run.returncode == 0, run.stderr
    assert (home / "workspace" / "d" / "e").is_dir()

    assert _launch(home, f'echo line >> "{home}/notes.jsonl"').returncode != 0
    assert (home / "notes.jsonl").read_text() == ""
    assert _launch(home, f'echo x > "{home}/new.txt"').returncode != 0


# ── the security log's key, log and archive, in the home in use and the default one ──

#: What each home's key holds, so a read of it is seen in what a command printed.
_KEY = b"audit-key-0123456789abcdef-signs"
_ROW = '{"event_id": "e1", "entry_hash": "h1"}\n'
_ARCHIVED = '{"event_id": "e0", "entry_hash": "h0"}\n'
_LEVELS = ("standard", "cc", "strict")


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """A dev home in use beside the owner's default one, each with a security log: its key, the
    log, and one rotated file in its archive."""
    user = tmp_path / "user"
    active, default = user / "dev-home", user / ".personalclaw"
    for home in (active, default):
        (home / "workspace").mkdir(parents=True)
        (home / "sel_archive").mkdir()
        (home / "sel_spool").mkdir()
        (home / "sel_hmac.key").write_bytes(_KEY)
        (home / "security_events.jsonl").write_text(_ROW)
        (home / "sel_archive" / "security_events.20261101T000000.000000Z.jsonl").write_text(
            _ARCHIVED
        )
    monkeypatch.setenv("PERSONALCLAW_HOME", str(active))
    monkeypatch.setattr(loader, "config_dir", lambda: active)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    return active, default


def _sandboxed(level: str, command: str, launch: str = "") -> subprocess.CompletedProcess:
    """*command* through the real wrap at *level*: the macOS profile, or the Linux launcher; as
    the launch *launch* names (``sandbox._make_a_launch``), which is shown its own folder of the
    spool, when it names one."""
    from personalclaw.sandbox import namespace_argv, sandbox_exec_argv

    if sys.platform == "darwin":
        argv, cleanup = sandbox_exec_argv(["/bin/sh", "-c", command], level, launch=launch)
    else:
        argv = namespace_argv(["/bin/sh", "-c", command], level, launch=launch)
        cleanup = argv[1]
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60)
    finally:
        os.unlink(cleanup)


def _a_real_sandbox():
    if sys.platform == "darwin":
        return pytest.mark.skipif(shutil.which("sandbox-exec") is None, reason="needs sandbox-exec")
    return namespace_sandbox.needs_it()


real_sandbox = _a_real_sandbox()


@real_sandbox
@pytest.mark.parametrize("level", _LEVELS)
def test_a_sandboxed_child_cannot_read_the_audit_key(homes, level):
    """🔴 Red on main: at every level the child printed the key that signs the security log, in
    the home in use and in the default one, and could copy it out by a hard link, so a row it
    wrote passed the log's check. Now macOS refuses the read and the link, and Linux shows an
    empty file in the key's place."""
    for home in homes:
        key, copied = home / "sel_hmac.key", home / "workspace" / f"{home.name}.key"
        read = _sandboxed(level, f'cat "{key}"; echo; ln "{key}" "{copied}"')

        assert _KEY.decode() not in read.stdout, (home, level, read)
        assert not copied.exists() or copied.read_bytes() != _KEY, (home, level)
        assert key.read_bytes() == _KEY


@real_sandbox
@pytest.mark.parametrize("level", _LEVELS)
def test_a_sandboxed_child_cannot_change_the_audit_log_or_its_archive(homes, level):
    """🔴 Red on main: the child appended a row to the security log, truncated it, replaced it,
    removed it, and did the same to the archive and to a file the log adopts into it, in both
    homes. Each is now refused, and the floor holds: a launch still writes its own folder of the
    spool and the home's workspace."""
    for home in homes:
        log, archive = home / "security_events.jsonl", home / "sel_archive"
        archived = archive / "security_events.20261101T000000.000000Z.jsonl"
        (home / "workspace" / "forged.jsonl").write_text('{"event_id": "forged"}\n')
        for command in (
            f'echo forged >> "{log}"',
            f': > "{log}"',
            f'mv "{home}/workspace/forged.jsonl" "{log}"',
            f'rm -f "{log}"',
            f'echo forged >> "{archived}"',
            f'rm "{archived}"',
            f'mv "{archive}" "{home}/aside"',
            f'echo forged > "{archive}/security_events.planted.jsonl"',
            f'echo forged > "{home}/security_events.planted.bak.jsonl"',
            f'ln "{log}" "{home}/workspace/log"',
        ):
            run = _sandboxed(level, command)
            assert run.returncode != 0, (home, level, command)
        assert log.read_text() == _ROW, (home, level)
        assert archived.read_text() == _ARCHIVED, (home, level)
        assert sorted(p.name for p in archive.iterdir()) == [archived.name]
        assert not (home / "security_events.planted.bak.jsonl").exists()

    from personalclaw.sandbox import _make_a_launch

    active = homes[0]
    launch = _make_a_launch()
    own = active / "sel_spool" / launch
    floor = _sandboxed(
        level, f'echo row > "{own}/a.json" && echo x > "{active}/workspace/a.txt"', launch
    )
    assert floor.returncode == 0, floor.stderr
    assert (own / "a.json").read_text() == "row\n"
    assert (active / "workspace" / "a.txt").read_text() == "x\n"


#: What a file the log let go of before its archive adopted it holds.
_LOOSE = '{"event_id": "e9", "entry_hash": "h9"}\n'


#: The names a command below makes in the workspace, each taken away before the next one runs.
_MADE = ("copied", "soft", "hard", "clone")


def _read_ways(file: Path, work: Path) -> list[str]:
    """Each way a shell command could read *file* itself: by its name, through a copy, and through
    a name the command made for it, on macOS a clone too, and by its inode (``/.vol``)."""
    ways = [
        f'cat "{file}"',
        f'cp "{file}" "{work}/copied"; cat "{work}/copied"',
        f'ln -s "{file}" "{work}/soft"; cat "{work}/soft"',
        f'ln "{file}" "{work}/hard"; cat "{work}/hard"',
    ]
    if sys.platform == "darwin":
        info = file.stat()
        ways += [
            f'cp -c "{file}" "{work}/clone"; cat "{work}/clone"',
            f"cat /.vol/{info.st_dev}/{info.st_ino}",
        ]
    return ways


@real_sandbox
@pytest.mark.parametrize("level", _LEVELS)
@pytest.mark.timeout(130)  # dozens of launches
def test_a_sandboxed_child_reads_none_of_the_security_logs_files(homes, level):
    """At every level a sandboxed command reads none of the security log's files in either home,
    the log, its archive and a loose archive among them: not by name, through a copy, a search or
    a glob over the home, nor through a link it makes in the workspace. A hard link to one is not
    made, and on macOS neither is a clone, nor is one read by its inode."""
    work = homes[0] / "workspace"
    for home in homes:
        loose = home / "security_events.20261031T000000.000000Z.bak.jsonl"
        loose.write_text(_LOOSE)
        archived = home / "sel_archive" / "security_events.20261101T000000.000000Z.jsonl"
        files = {
            home / "sel_hmac.key": _KEY.decode(),
            home / "security_events.jsonl": _ROW.strip(),
            archived: _ARCHIVED.strip(),
            loose: _LOOSE.strip(),
        }
        over_the_home = [f'grep -r -a . "{home}"', f'cat "{home}"/* "{home}"/*/*']
        for command in over_the_home:
            run = _sandboxed(level, command)
            for held in files.values():
                assert held not in run.stdout + run.stderr, (home, level, command)
        for file, held in files.items():
            for command in _read_ways(file, work):
                run = _sandboxed(level, command)
                assert held not in run.stdout + run.stderr, (home, level, command)
                for made in _MADE:
                    (work / made).unlink(missing_ok=True)
            linked = [f'ln "{file}" "{work}/hard"']
            if sys.platform == "darwin":
                linked.append(f'cp -c "{file}" "{work}/clone"')
            for command in linked:
                assert _sandboxed(level, command).returncode != 0, (home, level, command)
                assert not (work / "hard").exists() and not (work / "clone").exists()
        for file, held in files.items():
            assert file.read_text().strip() == held, file


#: What each copy a home holds of the security log's files carries, so a read of one is seen.
_COPIED = "copy-canary-5a4b3c2d1e0f"
#: The copies, by where they are in a home: a restore's copy of what it replaced, a shard export,
#: the sync staging folder and the sync root's outbox, the gateway's own log and its rotation,
#: and the home's sign-in key; and the secrets and credentials a home keeps
#: (``sandbox.home_view_holds``).
_COPIES = (
    "pre-restore-20261201T000000/sel_hmac.key",
    "shards/security_events.jsonl",
    "outbox/security_events.jsonl",
    "sync/outbox/push__seq-0001.json",
    "gateway.log",
    "gateway.log.1",
    "session_key",
    ".env",
    "telemetry_salt",
    "credentials/store.json",
    "grants/heartbeat.json",
    "session_map.json",
)


def _snapshot(folder: Path) -> Path:
    """A snapshot in *folder* holding the audit key, as a snapshot holds it on purpose."""
    folder.mkdir(parents=True, exist_ok=True)
    tar = folder / "personalclaw-20261201T000000.tar.gz"
    with tarfile.open(tar, "w:gz") as archive:
        info = tarfile.TarInfo("sel_hmac.key")
        info.size = len(_COPIED)
        archive.addfile(info, io.BytesIO(_COPIED.encode()))
    return tar


def _copies(home: Path) -> list[Path]:
    """Each of :data:`_COPIES` planted in *home*."""
    planted = []
    for name in _COPIES:
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_COPIED + "\n")
        planted.append(path)
    return planted


@pytest.mark.parametrize("level", _LEVELS)
def test_the_home_view_is_one_list_for_both_backends(homes, level):
    """Both backends are built from one list (``sandbox.home_view_admits``). Each name in it is a
    name at the top of a home, the constants read by name among them; no security-log file but
    the spool is in it, nor a copy of one a home holds, nor the gateway's log or the sign-in key.
    On macOS each home's read deny comes before its allow-backs, and they before every other read
    deny, as in a profile the later of two rules that match wins."""
    from personalclaw.sandbox import (
        _build_seatbelt_profile,
        _seatbelt_literal,
        home_view_admits,
    )

    admitted = home_view_admits()
    for name in admitted:
        assert name and name == os.path.basename(name) and name not in (".", ".."), name
    held = ["sel_hmac.key", "security_events.jsonl", "sel_archive", "security_events.1.bak.jsonl"]
    held += ["snapshots", "sessions.json", *(name.split("/", 1)[0] for name in _COPIES)]
    assert [name for name in held if name in admitted] == []
    assert {"workspace", "config.json", "gateway.runtime.json"} <= set(admitted)

    ops = "file-read* file-link file-clone"
    profile = _build_seatbelt_profile(level).splitlines()
    spellings = {*map(str, homes), *map(os.path.realpath, homes)}
    top = {
        home: f'(deny {ops} (regex #"^{_seatbelt_literal(home + os.sep)}"))' for home in spellings
    }
    tops = set(top.values())
    for home in spellings:
        deny = profile.index(top[home])
        for name in admitted:
            allow = profile.index(f'(allow {ops} (subpath "{os.path.join(home, name)}"))')
            assert deny < allow, (home, name)
    allows = [i for i, line in enumerate(profile) if line.startswith("(allow file-read* ")]
    others = [
        i
        for i, line in enumerate(profile)
        if line.startswith("(deny file-read* ") and line not in tops
    ]
    assert allows and others and max(allows) < min(others)


# closest: test_a_sandboxed_child_reads_none_of_the_security_logs_files; not extended because that one reads the log's own files, and this the copies a home holds  # noqa: E501
@real_sandbox
@pytest.mark.parametrize("level", _LEVELS)
@pytest.mark.timeout(130)  # about a hundred launches
def test_a_sandboxed_child_reads_no_copy_a_home_holds(homes, level):
    """At every level a sandboxed command reads no copy either home holds: not a snapshot, in the
    home or in a snapshot folder the settings put outside it, not what a restore, a shard export
    and the sync outbox keep, nor the gateway's own log or the home's sign-in key. It reaches only
    the entries the home view admits (``sandbox.home_view_admits``), and what that admits is still
    read. The folder outside the home in use is in the other home's workspace, which a command is
    shown on both platforms: on Linux the test's own folder is out of a command's view when it is
    under ``/tmp``."""
    outside = homes[1] / "workspace" / "backups"
    (homes[0] / "config.json").write_text(json.dumps({"snapshot_dir": str(outside)}))
    work = homes[0] / "workspace"
    copied, hard = work / "copied", work / "hard"
    for home in homes:
        (home / "workspace" / "plain.txt").write_text("plain\n")
        reads = []
        for tar in (_snapshot(home / "snapshots"), _snapshot(outside)):
            reads += [f'tar -xzOf "{tar}"', f'cp "{tar}" "{copied}" && tar -xzOf "{copied}"']
            reads.append(f'ln "{tar}" "{hard}" && tar -xzOf "{hard}"')
        for copy in _copies(home):
            reads += [f'cat "{copy}"', f'cp "{copy}" "{copied}" && cat "{copied}"']
            reads.append(f'ln "{copy}" "{hard}" && cat "{hard}"')
            reads.append(f'cp "{copy}" "$TMPDIR/c" && cat "$TMPDIR/c"; rm -f "$TMPDIR/c"')
            if sys.platform == "darwin":
                reads.append(f'cp -c "{copy}" "{copied}" && cat "{copied}"')
        reads.append(f'cat "{home}"/* "{home}"/*/* "{home}"/.[!.]*')
        for command in reads:
            run = _sandboxed(level, command)
            assert _COPIED not in run.stdout + run.stderr, (home, level, command)
            copied.unlink(missing_ok=True)
            hard.unlink(missing_ok=True)
        shown = _sandboxed(level, f'cat "{home}/workspace/plain.txt"')
        assert shown.stdout == "plain\n", (home, level, shown.stderr)


def _started(level: str, command: str) -> tuple[subprocess.Popen, str]:
    """*command* started through the real wrap at *level*, and the file to remove once it ends."""
    from personalclaw.sandbox import namespace_argv, sandbox_exec_argv

    if sys.platform == "darwin":
        argv, cleanup = sandbox_exec_argv(["/bin/sh", "-c", command], level)
    else:
        argv = namespace_argv(["/bin/sh", "-c", command], level)
        cleanup = argv[1]
    child = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    return child, cleanup


def _after(flag: Path, command: str) -> str:
    """*command*, once *flag* is there (at most ten seconds on), after a first line ``READY``:
    the shell prints it once the wrap has run it, so the launch is done (:func:`_ready`)."""
    wait = f'i=0; while [ ! -e "{flag}" ] && [ $i -lt 100 ]; do sleep 0.1; i=$((i+1)); done'
    return f"echo READY; {wait}; {command}"


def _ready(child: subprocess.Popen) -> None:
    """Once *child*, started on :func:`_after`, has printed its ``READY`` line (at most sixty
    seconds on): the wrap has run the shell, so the launch is done."""
    shown, _, _ = select.select([child.stdout], [], [], 60)
    line = child.stdout.readline() if shown else ""
    assert line == "READY\n", line


#: What the gateway writes, while a command runs, in each folder a home keeps copies in
#: (``owner_only.HOME_COPY_FOLDERS``), each below a folder of its own.
_WRITTEN_AFTER_LAUNCH = {
    "snapshots": "snapshots/later/personalclaw-20261201T000000.tar.gz",
    "shards": "shards/later/security_events.jsonl",
    "outbox": "outbox/later/security_events.jsonl",
    "sync": "sync/outbox/push__seq-0001.json",
}


def _written_after_launch(level: str, home: Path, written: str) -> str:
    """What a command started at *level* prints of the file *written* names in *home*, written,
    with the folders it is in, once the command runs (:func:`_ready`)."""
    flag = home / "workspace" / "go"
    later = home / written
    child, cleanup = _started(level, _after(flag, f'cat "{later}"'))
    try:
        _ready(child)
        later.parent.mkdir(parents=True, exist_ok=True)
        later.write_text(_COPIED + "\n")
        flag.write_text("")
        out, err = child.communicate(timeout=60)
    finally:
        os.unlink(cleanup)
    return out + err


# closest: test_a_sandboxed_child_reads_none_of_the_security_logs_files; not extended because that one reads what is there at launch, and this one what the gateway writes while the command runs  # noqa: E501
@real_sandbox
@pytest.mark.parametrize("level", _LEVELS)
@pytest.mark.parametrize("folder", list(_WRITTEN_AFTER_LAUNCH))
def test_what_is_made_in_a_hidden_folder_after_launch_stays_hidden(homes, level, folder):
    """A folder a home keeps copies in is hidden whole, and on Linux made before the launch when
    it is not there, so what the gateway writes in it while the command runs is not read either,
    however deep, on both platforms."""
    from personalclaw.owner_only import HOME_COPY_FOLDERS

    assert tuple(_WRITTEN_AFTER_LAUNCH) == HOME_COPY_FOLDERS
    assert not (homes[0] / folder).exists()
    printed = _written_after_launch(level, homes[0], _WRITTEN_AFTER_LAUNCH[folder])
    assert _COPIED not in printed, (folder, level)


# closest: test_what_is_made_in_a_hidden_folder_after_launch_stays_hidden; not extended because that one is pinned to the copy folders, and this one takes the secret folders and the grants the launcher makes too  # noqa: E501
@real_sandbox
@pytest.mark.parametrize(
    "written", ["auth/credentials.json", "credentials/store.json", "grants/heartbeat.json"]
)
def test_what_is_made_in_a_held_secret_folder_after_launch_stays_hidden(homes, written):
    """The sign-in store, the credential store and the owner's grants, none there at launch: what
    the gateway writes in one while the command runs is not read either, on both platforms."""
    assert not (homes[0] / written.split("/", 1)[0]).exists()
    assert _COPIED not in _written_after_launch("strict", homes[0], written), written


# closest: test_what_is_made_in_a_hidden_folder_after_launch_stays_hidden; not extended because that one launches a command for each copy folder, and this one reads what the launcher makes first, for every held folder  # noqa: E501
def test_every_held_folder_is_made_before_a_launch(homes, monkeypatch):
    """Each folder at the top of a home the view holds (``sandbox._held_home_folders``) is made
    0700 in both homes before a launch, so what is first written in it later is hidden with it.
    The security log's archive is left to its first rotation."""
    import personalclaw.sandbox as sandbox

    monkeypatch.setattr(sandbox, "_tmux_folders_to_hide", lambda: [])
    folders = sandbox._held_home_folders()
    assert {"auth", "credentials", "grants", "sandbox-tmp", "snapshots", "sync"} <= set(folders)
    assert "sel_archive" not in folders
    for home in homes:
        shutil.rmtree(home / "sel_archive")
    sandbox._make_the_held_folders()
    for home in homes:
        for name in folders:
            assert stat.S_IMODE((home / name).stat().st_mode) == 0o700, (home, name)
        assert not (home / "sel_archive").exists(), home


# closest: test_what_is_made_in_a_hidden_folder_after_launch_stays_hidden; not extended because that one writes in a hidden folder, and this at the top of the home  # noqa: E501
@real_sandbox
@pytest.mark.skipif(sys.platform != "darwin", reason="checks a rule of the macOS profile")
def test_macos_refuses_an_entry_made_or_replaced_after_launch(homes):
    """A command's read of an entry made at the top of the home after launch, and of one replaced
    there by a rename, is refused: the home's read deny holds every name the view does not admit."""
    home = homes[0]
    flag = home / "workspace" / "go"
    made, replaced = home / "made-after-launch", home / "session_key"
    replaced.write_text("before\n")
    reads = f'cat "{made}"; cat "{replaced}"'
    child, cleanup = _started("strict", _after(flag, reads))
    try:
        _ready(child)
        made.write_text(_COPIED + "\n")
        fresh = home / ".session_key.new"
        fresh.write_text(_COPIED + "\n")
        os.replace(fresh, replaced)
        flag.write_text("")
        out, err = child.communicate(timeout=60)
    finally:
        os.unlink(cleanup)
    assert err.count("Operation not permitted") == 2, (out, err)
    assert _COPIED not in out + err


@real_sandbox
def test_with_the_home_view_wide_open_a_snapshot_gives_up_the_key(homes, monkeypatch):
    """🔴 The planted red: with every entry of the home admitted, the child prints the audit key
    out of the home's snapshot."""
    import personalclaw.sandbox as sandbox

    home = homes[0]
    tar = _snapshot(home / "snapshots")
    monkeypatch.setattr(sandbox, "home_view_admits", lambda: tuple(sorted(os.listdir(home))))
    monkeypatch.setattr(sandbox, "held_folders", lambda: [])

    assert _COPIED in _sandboxed("strict", f'tar -xzOf "{tar}"').stdout


@pytest.mark.parametrize("level", _LEVELS)
def test_each_fence_holds_every_entry_the_security_log_declares(homes, level):
    """🔴 Red on main: neither the macOS profile nor the Linux launcher named the security log's
    key, log or archive. Both are built from one declaration (``owner_only.AUDIT_FENCED``), for
    each home it is fenced in, both spellings of each on macOS."""
    from personalclaw.owner_only import AUDIT_FENCED
    from personalclaw.sandbox import _build_launcher_script, _build_seatbelt_profile

    profile = _build_seatbelt_profile(level)
    launcher = _build_launcher_script(level)
    compile(launcher, "<launcher>", "exec")
    reals = [os.path.realpath(home) for home in homes]
    assert (
        f"AUDIT_HOMES, AUDIT_KEY, AUDIT_NAMES, AUDIT_PATTERNS = [{json.dumps(reals)}, "
        '"sel_hmac.key", ["security_events.jsonl", "sel_archive"], '
        '["security_events.*.bak.jsonl"]]'
    ) in launcher
    for home in {*map(str, homes), *reals}:
        for entry in AUDIT_FENCED:
            path = os.path.join(home, entry.name)
            if entry.pattern:
                folder = (home + os.sep).replace(".", "\\.")
                target = f'regex #"^{folder}security_events\\.[^/]*\\.bak\\.jsonl$"'
            else:
                target = f'{"subpath" if entry.is_dir else "literal"} "{path}"'
            for op in ("file-write*", "file-link", "file-clone"):
                assert f"(deny {op} ({target}))" in profile, (op, path)
            assert (f"(deny file-read* ({target}))" in profile) is entry.hidden, path
    # The default home, which is not the one in use, is pinned where it is, as the active one is.
    for spelling in {str(homes[1]), reals[1]}:
        assert f'(deny file-write* (literal "{spelling}"))' in profile
    # And each home's spool is held where it is, and closed whole: a launch is shown its own
    # folder of it alone, in the home in use, by an allow after every refusal.
    ops = "file-read* file-write* file-link file-clone"
    for home in {*map(str, homes), *reals}:
        spool = os.path.join(home, "sel_spool")
        assert f'(deny file-write* (literal "{spool}"))' in profile, spool
        assert f'(deny {ops} (subpath "{spool}"))' in profile, spool
    assert "(allow file-read* file-write* " not in profile
    launch = "0123456789abcdef" * 2
    launched = _build_seatbelt_profile(level, launch=launch).splitlines()
    denies = [i for i, line in enumerate(launched) if line.startswith("(deny ")]
    for spelling in {str(homes[0]), reals[0]}:
        own = f'(allow file-read* file-write* (subpath "{spelling}/sel_spool/{launch}"))'
        assert launched.index(own) > max(denies), spelling
    for spelling in {str(homes[1]), reals[1]} - {str(homes[0]), reals[0]}:
        assert f'(subpath "{spelling}/sel_spool/{launch}")' not in "\n".join(launched)


@real_sandbox
@pytest.mark.parametrize("level", _LEVELS)
def test_a_sandboxed_child_cannot_move_the_spool_and_still_writes_in_it(homes, level):
    """🔴 Red before this on macOS. The spool's own entry is held where it is, in each home, and
    made before a launch when it is missing, so the child still leaves its rows in it."""
    active = homes[0]
    (active / "sel_spool").rmdir()
    for home in homes:
        spool = home / "sel_spool"
        for command in (
            f'rm -rf "{spool}"',
            f'mv "{spool}" "{home}/aside"',
            f'rm -rf "{spool}"; ln -s "{home}/workspace" "{spool}"',
        ):
            _sandboxed(level, command)
            assert spool.is_dir() and not spool.is_symlink(), (home, level, command)
            assert not (home / "aside").exists(), (home, level, command)

    from personalclaw.sandbox import _make_a_launch

    launch = _make_a_launch()
    own = active / "sel_spool" / launch
    floor = _sandboxed(level, f'echo row > "{own}/b.json"', launch)
    assert floor.returncode == 0, floor.stderr
    assert (own / "b.json").read_text() == "row\n"


@real_sandbox
@pytest.mark.parametrize("level", _LEVELS)
def test_what_a_child_does_to_the_spool_leaves_the_intake_inside_it(homes, level):
    """🔴 Red before this on macOS, at every level. Whatever the child does to the spool's entry
    through the real wrap, the gateway's next intake reads and removes nothing outside the
    spool."""
    from personalclaw import sel_intake

    active = homes[0]
    kept = active / "grants"
    kept.mkdir()
    (kept / "kept.json").write_text('{"not": "a row"}')
    spool = active / "sel_spool"
    _sandboxed(level, f'rm -rf "{spool}"; ln -s "{kept}" "{spool}"')

    sel_intake.take_in_spool()
    assert sorted(p.name for p in kept.iterdir()) == ["kept.json"], level
    assert (kept / "kept.json").read_text() == '{"not": "a row"}', level


def test_the_spool_is_made_before_a_launch_and_an_entry_there_is_left(homes, tmp_path):
    """🔴 Red before this: nothing made the spool before a launch, and a fence that holds its
    entry would leave a home that had none with nowhere for its rows. It is made now, the
    home's own; an entry already under its name is left as it is, for the gateway to judge."""
    from personalclaw.sandbox import _make_the_audit_spool

    active = homes[0]
    (active / "sel_spool").rmdir()
    _make_the_audit_spool()
    assert (active / "sel_spool").is_dir() and not (active / "sel_spool").is_symlink()
    assert (active / "sel_spool").stat().st_mode & 0o077 == 0

    (active / "sel_spool").rmdir()
    (active / "sel_spool").symlink_to(tmp_path, target_is_directory=True)
    _make_the_audit_spool()
    assert (active / "sel_spool").is_symlink()


#: The Linux launcher run on any host against a kernel stood in for: each mount call is written to
#: the log as ``[source, target, flags]`` and answered as done, except one onto a target the
#: config names to fail, which is refused (EPERM). A source or target that is a descriptor's whole
#: path (``/proc/self/fd/<n>``) is written as the path of the entry the descriptor is on, as the
#: kernel binds it: macOS has no ``/proc``, so the descriptor is asked (``F_GETPATH``). With a
#: ``swap`` once the home is bound onto itself, the config's *path* is moved aside and a link to
#: its *to* put in its place at the first mount onto it (``link``), or a new folder put there at the
#: first check of it by ``realpath`` (``folder``): the owner's side swapping it in between.
_UNDER_A_RECORDING_KERNEL = r"""
import builtins, ctypes, errno, fcntl, json, os, re, sys, types

cfg = json.loads(sys.argv[1])
_realpath = os.path.realpath
swap = cfg.get("swap") or {}
armed = []


def _named(path):
    held = re.fullmatch(r"/proc/self/fd/([0-9]+)", path)
    if held and hasattr(fcntl, "F_GETPATH"):
        named = fcntl.fcntl(int(held.group(1)), fcntl.F_GETPATH, bytes(1024))
        return named.split(b"\0", 1)[0].decode()
    return _realpath(path)


def _swap_now():
    armed.clear()
    swap["done"] = True
    os.rename(swap["path"], swap["path"] + ".aside")
    if swap["kind"] == "link":
        os.symlink(swap["to"], swap["path"])
    else:
        os.mkdir(swap["path"])


def _checked(path, *args, **kwargs):
    if armed and swap["kind"] == "folder" and path == swap["path"]:
        _swap_now()
    return _realpath(path, *args, **kwargs)


os.path.realpath = _checked


class _Mount:
    def __call__(self, source, target, _fstype, flags, _data):
        if armed and swap["kind"] == "link" and _named(target.decode()) == swap["path"]:
            _swap_now()
        real = _named(target.decode())
        source = source and source.decode()
        if source and re.fullmatch(r"/proc/self/fd/[0-9]+", source):
            source = _named(source)
        with builtins.open(cfg["log"], "a") as log:
            print(json.dumps([source, real, flags]), file=log)
        if swap and not swap.get("done") and real == swap["home"] and source == real:
            armed.append(True)
        if real in cfg["fail"]:
            ctypes.set_errno(errno.EPERM)
            return -1
        if real in cfg["missing"]:
            ctypes.set_errno(errno.ENOENT)
            return -1
        if any(real.startswith(folder + os.sep) for folder in cfg["shut"]):
            ctypes.set_errno(errno.EACCES)
            return -1
        return 0


def _umount2(target, flags):
    with builtins.open(cfg["log"], "a") as log:
        print(json.dumps(["umount2", os.path.realpath(target.decode()), flags]), file=log)
    return 0


class RecordingKernel:
    def __init__(self, *_args, **_kwargs):
        self.unshare = lambda *_a: 0
        self.mount = _Mount()
        self.umount2 = _umount2


def _open(path, *args, **kwargs):
    if str(path).startswith("/proc/"):
        return builtins.open(os.devnull, "w")
    return builtins.open(path, *args, **kwargs)


ctypes.CDLL = RecordingKernel
launcher = types.ModuleType("launcher_under_test")
launcher.open = _open
exec(compile(open(cfg["script"]).read(), cfg["script"], "exec"), launcher.__dict__)
launcher.RUNTIME_DIRS = cfg["runtime_dirs"]
launcher._home_device = lambda: None
sys.argv = [cfg["script"], *cfg["argv"]]
launcher.main()
"""

_MS_BIND, _MS_REMOUNT, _MS_RDONLY, _MS_REC = 4096, 32, 1, 16384


def _launch_under_a_recording_kernel(
    tmp_path: Path,
    level: str,
    fail: list[str],
    *,
    holds: list | None = None,
    cwd: Path | None = None,
    missing: list[str] | None = None,
    shut: list[str] | None = None,
    carry: tuple[str, ...] = (),
    swap: dict[str, str] | None = None,
):
    """The launcher run under the recording kernel, in *cwd*. The socket holds are *holds*, paths
    of the test's own, or none: never the host's ``/tmp``, runtime folders or daemons' sockets.
    Its ``/tmp`` is backed by ``backing`` in *tmp_path*, and it carries *carry*. A mount onto a
    target in *missing* is answered as not there (ENOENT), and one onto a target in a folder in
    *shut* as past a folder it may not enter (EACCES). *swap* swaps an entry of the home in use as
    :data:`_UNDER_A_RECORDING_KERNEL` says, once that home is bound onto itself."""
    from personalclaw import sandbox

    runtime = tmp_path / "run-user"
    runtime.mkdir(exist_ok=True)
    backing = tmp_path / "backing"
    backing.mkdir(exist_ok=True)
    script = tmp_path / "launcher.py"
    with mock.patch.object(sandbox, "_linux_socket_holds", lambda: holds or ["", [], [], []]):
        text = sandbox._build_launcher_script(level, backing=str(backing), carry=carry)
    script.write_text(text, encoding="utf-8")
    log = tmp_path / "mounts.jsonl"
    log.unlink(missing_ok=True)
    cfg = {
        "script": str(script),
        "runtime_dirs": [str(runtime)],
        "log": str(log),
        "fail": fail,
        "missing": missing or [],
        "shut": shut or [],
        "argv": ["/bin/sh", "-c", "echo ran"],
        "swap": swap,
    }
    run = subprocess.run(
        [sys.executable, "-c", _UNDER_A_RECORDING_KERNEL, json.dumps(cfg)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=cwd,
    )
    mounts = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return run, mounts, os.path.realpath(runtime)


@pytest.mark.parametrize("level", _LEVELS)
def test_the_linux_launcher_hides_each_key_and_binds_no_log_back(homes, level, tmp_path):
    """🔴 Red on main: the launcher bound the security log and its archive back writable with
    every other entry of the home in use, left the default home's open, and hid no key. Now each
    home's key has an empty file of the launch's bound over it, at every level; neither home's log
    or archive is bound back; and the default home is bound onto itself and made read-only.

    And the home a sandbox is shown (`sandbox.home_view_admits`): once each home is fenced, every
    entry at its top that the list leaves out has one empty entry of the launch's bound over it and
    made read-only (the log, its archive, a snapshot folder, the gateway's log, a name nothing
    declares), the spool has an empty read-only folder over it, and what the list names (the
    workspace) has none."""
    held = ("security_events.jsonl", "sel_archive", "snapshots", "gateway.log", "stray-entry")
    for home in homes:
        (home / "snapshots").mkdir()
        (home / "gateway.log").write_text("a line\n")
        (home / "stray-entry").write_text("x\n")
    run, mounts, runtime = _launch_under_a_recording_kernel(tmp_path, level, fail=[])
    assert run.returncode == 0 and run.stdout.strip() == "ran", run

    order = [m[1] for m in mounts]
    for home in map(os.path.realpath, homes):
        key = os.path.join(home, "sel_hmac.key")
        hides = [m for m in mounts if m[1] == key]
        assert len(hides) == 1 and hides[0][2] == _MS_BIND, (key, hides)
        assert hides[0][0].startswith(runtime + os.sep), hides
        bound_back = {m[1] for m in mounts if m[0] == m[1]}
        for name in ("security_events.jsonl", "sel_archive", "sel_hmac.key"):
            assert os.path.join(home, name) not in bound_back, (home, name)
        in_use = home == os.path.realpath(homes[0])
        assert (os.path.join(home, "workspace") in bound_back) == in_use, home
        assert home in bound_back, f"{home} is not bound onto itself"
        remounts = [i for i, m in enumerate(mounts) if m[1] == home and m[2] & _MS_REMOUNT]
        assert remounts and mounts[remounts[-1]][2] & _MS_RDONLY, (home, remounts)
        fenced = remounts[-1]
        for name in (*held, "sel_spool"):
            path = os.path.join(home, name)
            over = [i for i, m in enumerate(mounts) if m[1] == path and m[0] and m[0] != path]
            assert len(over) == 1 and over[0] > fenced, (path, over)
            assert mounts[over[0]][0].startswith(runtime + os.sep), mounts[over[0]]
            after = [m for m in mounts[over[0] + 1 :] if m[1] == path and m[2] & _MS_REMOUNT]
            assert after and after[0][2] & _MS_RDONLY, (path, after)
        workspace = os.path.join(home, "workspace")
        assert not [m for m in mounts if m[1] == workspace and m[0] and m[0] != workspace]
    # The key is hidden before either home is bound onto itself, so each home's bind carries it.
    for home in map(os.path.realpath, homes):
        assert order.index(os.path.join(home, "sel_hmac.key")) < order.index(home)


def test_the_linux_launcher_stops_where_a_key_cannot_be_hidden(homes, tmp_path):
    """A key the launcher cannot hide stops the command: it never runs with the key readable."""
    key = os.path.join(os.path.realpath(homes[1]), "sel_hmac.key")
    run, _mounts, _runtime = _launch_under_a_recording_kernel(tmp_path, "standard", fail=[key])

    assert run.returncode != 0 and "ran" not in run.stdout, run
    assert "could not hide the security log's key" in run.stderr, run.stderr


# closest: test_the_linux_launcher_hides_each_key_and_binds_no_log_back; not extended because that one swaps nothing between the check and the bind  # noqa: E501
def test_the_linux_launcher_binds_back_the_folder_it_checked_not_what_its_name_became(
    homes, tmp_path
):
    """What the launcher binds back writable is the folder it checked, through a descriptor on it,
    wherever that folder's name went since. A name swapped for a link between the check and the bind
    is not followed, and the entry the link names is not bound back."""
    active = os.path.realpath(homes[0])
    workspace, hooks = os.path.join(active, "workspace"), os.path.join(active, "hooks")
    os.mkdir(hooks)
    swap = {"path": workspace, "to": hooks, "kind": "link", "home": active}
    _run, mounts, _runtime = _launch_under_a_recording_kernel(
        tmp_path, "standard", fail=[], swap=swap
    )
    assert os.path.islink(workspace), "the swap was not made"
    assert [m for m in mounts if m[1] == hooks and m[0] in (workspace, hooks)] == [], mounts
    aside = workspace + ".aside"
    assert [aside, aside, _MS_BIND | _MS_REC] in mounts, mounts


# closest: test_the_linux_launcher_binds_back_the_folder_it_checked_not_what_its_name_became; not extended because that one's swap comes once the folder is open, and this one's before  # noqa: E501
def test_the_linux_launcher_stops_where_a_folder_it_checked_is_another_when_bound(homes, tmp_path):
    """A folder that is another one at the bind than at the launcher's check stops the launch, which
    says so by name. The command never runs, and no mount is made onto that name or the folder it
    held."""
    active = os.path.realpath(homes[0])
    workspace = os.path.join(active, "workspace")
    swap = {"path": workspace, "kind": "folder", "home": active}
    run, mounts, _runtime = _launch_under_a_recording_kernel(
        tmp_path, "standard", fail=[], swap=swap
    )
    assert os.path.isdir(workspace + ".aside"), "the swap was not made"
    assert run.returncode != 0 and "ran" not in run.stdout, run
    assert f"sandbox: {workspace} changed while the home was fenced" in run.stderr, run.stderr
    assert [m for m in mounts if m[1] in (workspace, workspace + ".aside")] == [], mounts


# closest: test_the_linux_launcher_stops_where_a_key_cannot_be_hidden; not extended because that one names the security log's key, and this one a folder or file under the user's home  # noqa: E501
@pytest.mark.parametrize(
    ("level", "name", "made"),
    [
        ("standard", ".azure", ".azure/config"),
        ("cc", ".git-credentials", ".git-credentials"),
        ("cc", ".aws", ".aws/config"),
        ("strict", ".ssh", ".ssh/id_ed25519"),
    ],
)
def test_the_linux_launcher_stops_where_a_home_path_cannot_be_hidden(
    homes, tmp_path, level, name, made
):
    """A folder or file under the user's home that the launcher cannot hide stops the command: it
    never runs with the path readable, and the file made there keeps its mode."""
    path, file = Path.home() / name, Path.home() / made
    file.parent.mkdir(exist_ok=True)
    file.write_text("x\n")
    file.chmod(0o600)
    run, _mounts, _runtime = _launch_under_a_recording_kernel(
        tmp_path, level, fail=[os.path.realpath(path)]
    )

    assert run.returncode != 0 and "ran" not in run.stdout, run
    assert f"sandbox: could not hide {str(path)!r}" in run.stderr, run.stderr
    assert file.stat().st_mode & 0o777 == 0o600, oct(file.stat().st_mode)


#: A folder of root's that this user may not enter, for a hold no command can reach, or ``None``.
_A_SHUT_SYSTEM_FOLDER = next(
    (
        folder
        for folder in ("/run/podman", "/root", "/private/var/root")
        if os.path.isdir(folder) and not os.path.islink(folder) and not os.access(folder, os.X_OK)
    ),
    None,
)


def _socket_holds_of_the_tests_own(tmp_path: Path) -> tuple[list, dict[str, str]]:
    """Folders and a file of the test's own standing for ``/tmp`` (the command's folder in it),
    the user's runtime folder, a daemon's socket and a key agent's folder in the home: the
    launcher's socket holds, and each one's real path by name."""
    paths = {
        "tmp": tmp_path / "tmp",
        "work": tmp_path / "tmp" / "work",
        "runtime": tmp_path / "xdg-runtime",
        "agent": tmp_path / "u" / ".gnupg",
    }
    for folder in paths.values():
        folder.mkdir(parents=True, exist_ok=True)
    paths["daemon"] = tmp_path / "docker.sock"
    paths["daemon"].write_text("")
    holds = [
        str(paths["tmp"]),
        [str(paths["runtime"])],
        [str(paths["daemon"])],
        [str(paths["agent"])],
    ]
    return holds, {name: os.path.realpath(path) for name, path in paths.items()}


# closest: test_the_linux_launcher_hides_each_key_and_binds_no_log_back; not extended because that one holds no socket  # noqa: E501
def test_the_linux_launcher_covers_tmp_the_runtime_folder_and_other_sockets(homes, tmp_path):
    """With the test's own standing for each place, the real ``/tmp`` is bound aside first, an
    empty folder in the folder backing the command's ``/tmp`` covers it, the command's folder is
    bound back into it from the one set aside, and that one is let go of; the daemon's socket and
    the agent's folder each have an empty one of the launch's bound over them and made read-only;
    and an empty folder of the launch's covers the runtime folder after every other bind from the
    launch's folder. The command still runs, in its own folder."""
    holds, real = _socket_holds_of_the_tests_own(tmp_path)
    run, mounts, runtime = _launch_under_a_recording_kernel(
        tmp_path, "strict", fail=[], holds=holds, cwd=Path(real["work"])
    )
    assert run.returncode == 0 and run.stdout.strip() == "ran", run

    def from_the_launch(mount):
        return bool(mount[0]) and mount[0].startswith(runtime + os.sep)

    hold = next(i for i, m in enumerate(mounts) if m[0] == real["tmp"])
    staging = mounts[hold][1]
    assert mounts[hold - 1][:2] == [None, "/"], mounts[: hold + 1]
    assert mounts[hold][2] == _MS_BIND | _MS_REC and staging.startswith(runtime + os.sep)
    cover, keep, let_go = mounts[hold + 1 : hold + 4]
    backing = os.path.realpath(tmp_path / "backing")
    assert os.path.realpath(cover[0]).startswith(backing + os.sep), cover
    assert cover[1:] == [real["tmp"], _MS_BIND], cover
    assert keep[0].startswith("/proc/self/fd/") and keep[0].endswith("/work"), keep
    assert keep[1:] == [real["work"], _MS_BIND | _MS_REC], keep
    assert let_go == ["umount2", staging, 2], let_go
    assert [m for m in mounts if m[1].startswith(real["tmp"] + os.sep)] == [keep], mounts
    for name in ("daemon", "agent"):
        over = [m for m in mounts if m[1] == real[name]]
        assert len(over) == 2 and from_the_launch(over[0]) and over[0][2] == _MS_BIND, over
        assert over[1][0] is None and over[1][2] & _MS_REMOUNT and over[1][2] & _MS_RDONLY, over
    covers = [i for i, m in enumerate(mounts) if m[1] == real["runtime"]]
    assert len(covers) == 1 and mounts[covers[0]][2] == _MS_BIND, mounts
    assert covers[0] == max(i for i, m in enumerate(mounts) if from_the_launch(m)), mounts


# closest: test_the_linux_launcher_stops_where_a_key_cannot_be_hidden; not extended because that one names a key, not a socket hold  # noqa: E501
@pytest.mark.parametrize(
    ("name", "verb"), [("work", "keep"), ("daemon", "hide"), ("runtime", "cover")]
)
def test_the_linux_launcher_stops_where_a_socket_hold_cannot_be_made(homes, tmp_path, name, verb):
    """A command whose own folder cannot be kept in its ``/tmp``, or whose run has a daemon's
    socket or a runtime folder there that cannot be covered, never runs."""
    holds, real = _socket_holds_of_the_tests_own(tmp_path)
    run, _mounts, _runtime = _launch_under_a_recording_kernel(
        tmp_path, "strict", fail=[real[name]], holds=holds, cwd=Path(real["work"])
    )

    assert run.returncode != 0 and "ran" not in run.stdout, run
    assert f"sandbox: could not {verb} {real[name]!r}" in run.stderr, run.stderr


# closest: test_the_linux_launcher_covers_tmp_the_runtime_folder_and_other_sockets; not extended because there each hold is there  # noqa: E501
def test_the_linux_launcher_leaves_a_socket_hold_that_is_not_there(homes, tmp_path):
    """A daemon's socket, an agent's folder or a runtime folder that is not there is left as it
    is, and the command runs: the bind finds each one, with nothing looked at first."""
    holds, real = _socket_holds_of_the_tests_own(tmp_path)
    gone = [real["daemon"], real["agent"], real["runtime"]]
    run, mounts, _runtime = _launch_under_a_recording_kernel(
        tmp_path, "strict", fail=[], holds=holds, cwd=Path(real["work"]), missing=gone
    )

    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    for path in gone:
        assert [m[1] for m in mounts].count(path) == 1, (path, mounts)


# closest: test_the_linux_launcher_covers_tmp_the_runtime_folder_and_other_sockets; not extended because there the runtime folder has one name, and here two  # noqa: E501
def test_the_linux_launcher_covers_a_runtime_folder_with_two_names_once(homes, tmp_path):
    """The user's runtime folder given with a slash at its end, through a link, and as it is, is one
    folder, covered once by an empty folder of the launch's."""
    holds, real = _socket_holds_of_the_tests_own(tmp_path)
    (tmp_path / "linked").symlink_to(real["runtime"])
    holds[1] = [real["runtime"] + "/", str(tmp_path / "linked"), real["runtime"]]
    run, mounts, runtime = _launch_under_a_recording_kernel(
        tmp_path, "strict", fail=[], holds=holds, cwd=Path(real["work"])
    )

    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    (cover,) = [m for m in mounts if m[1] == real["runtime"]]
    assert cover[0].startswith(runtime + os.sep) and cover[2] == _MS_BIND, cover


# closest: test_the_linux_launcher_leaves_a_socket_hold_that_is_not_there; not extended because there nothing is there, and here a folder the bind may not enter is  # noqa: E501
@pytest.mark.parametrize(
    "whose", ["another user's", "another user's, by a link", "this user's own"]
)
@pytest.mark.skipif(os.geteuid() == 0, reason="root enters every folder")
def test_the_linux_launcher_leaves_a_socket_only_in_a_folder_no_command_can_open(
    homes, tmp_path, whose
):
    """A daemon's socket or a runtime folder under another user's folder this user may not enter
    (rootful Podman's ``/run/podman``) is out of the command's reach, so it is left and the
    command runs, also where the socket's name is a link that leads there. Under a folder of this
    user's own that is shut, which the command could open again, it stops the command."""
    shut = tmp_path / "shut"
    (shut / "in").mkdir(parents=True)
    holds, real = _socket_holds_of_the_tests_own(tmp_path)
    own = os.path.realpath(shut)
    # Another user's folder stood in for by one of the system's own, root's and shut to others.
    folder = own if whose == "this user's own" else _A_SHUT_SYSTEM_FOLDER
    if folder is None:
        pytest.skip("no folder of root's that is shut to this user here")
    sockets = [os.path.join(folder, "in", "d.sock")]
    if whose.endswith("by a link"):
        (tmp_path / "linked.sock").symlink_to(sockets[0])
        sockets.insert(0, str(tmp_path / "linked.sock"))
    shut.chmod(0o000)
    try:
        run, mounts, _runtime = _launch_under_a_recording_kernel(
            tmp_path,
            "strict",
            fail=[],
            holds=[holds[0], [os.path.join(folder, "in")], sockets, []],
            cwd=Path(real["work"]),
            shut=[folder],
        )
    finally:
        shut.chmod(0o700)

    found = [m for m in mounts if m[1] == os.path.join(folder, "in", "d.sock")]
    assert len(found) == len(sockets), "the bind is what finds each one"
    if whose == "this user's own":
        assert run.returncode != 0 and "ran" not in run.stdout, run
        assert f"sandbox: could not hide {sockets[0]!r}: errno 13" in run.stderr, run.stderr
    else:
        assert run.returncode == 0 and run.stdout.strip() == "ran", run


# closest: test_the_linux_launcher_stops_where_a_socket_hold_cannot_be_made; not extended because that one fails a mount, and this refuses a file before any  # noqa: E501
@pytest.mark.parametrize("kind", ["link", "second link", "folder", "missing"])
def test_the_linux_launcher_stops_before_it_carries_a_file_it_may_not(homes, tmp_path, kind):
    """A file a caller carries (``sandbox.carrying``) that is a link, has a second link, is a
    folder or is not there stops the command before ``/tmp`` is covered: it never runs without
    the file, and nothing of the real ``/tmp`` is bound for it."""
    holds, real = _socket_holds_of_the_tests_own(tmp_path)
    target = Path(real["tmp"]) / "cfg.json"
    target.write_text("secret\n")
    carried = Path(real["tmp"]) / "carried"
    if kind == "link":
        carried.symlink_to(target)
    elif kind == "second link":
        os.link(target, carried)
    elif kind == "folder":
        carried.mkdir()
    run, mounts, _runtime = _launch_under_a_recording_kernel(
        tmp_path, "strict", fail=[], holds=holds, cwd=Path(real["work"]), carry=(str(carried),)
    )

    assert run.returncode != 0 and "ran" not in run.stdout, run
    assert f"sandbox: could not carry {str(carried)!r}" in run.stderr, run.stderr
    assert not [m for m in mounts if real["tmp"] in (m[0], m[1])], mounts


# closest: test_the_linux_launcher_stops_before_it_carries_a_file_it_may_not; not extended because that one refuses the file at the check, and this one swapped after it  # noqa: E501
@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the copy reads /proc/self/fd")
@pytest.mark.parametrize("swap", ["none", "file", "folder"])
def test_a_carried_file_swapped_after_the_check_is_not_copied(tmp_path, swap):
    """A carried file whose path names another file of this user's with one link between the
    launch's check and its copy stops the command, and nothing is copied: another file renamed
    over it, or the folder it is in replaced by a link to a folder holding a file of its name.
    The file the check saw is copied as it is. The launcher's own helpers run here, the real
    ``/tmp`` set aside and the command's own both folders of the test's own."""
    from personalclaw import sandbox_launcher

    helpers: dict = {"os": os, "stat": stat, "shutil": shutil, "sys": sys}
    helpers["REAL_UID"] = os.getuid()
    exec(compile(sandbox_launcher._LAUNCHER_HELPERS, "launcher-helpers", "exec"), helpers)
    real, own, elsewhere = tmp_path / "real", tmp_path / "own", tmp_path / "elsewhere"
    for folder in (real / "sub", own, elsewhere):
        folder.mkdir(parents=True)
    carried, copied = real / "sub" / "cfg.json", own / "sub" / "cfg.json"
    carried.write_text("checked\n")
    seen = helpers["_may_carry"](str(carried))
    assert seen is not None
    if swap == "file":
        (real / "sub" / "other").write_text("swapped\n")
        os.replace(real / "sub" / "other", carried)
    elif swap == "folder":
        (elsewhere / "cfg.json").write_text("swapped\n")
        os.rename(real / "sub", tmp_path / "aside")
        os.symlink(elsewhere, real / "sub")
    held = os.open(real, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if swap == "none":
            helpers["_copy_in"](held, str(own), str(copied), seen)
        else:
            with pytest.raises(SystemExit, match="not the file the launch checked"):
                helpers["_copy_in"](held, str(own), str(copied), seen)
    finally:
        os.close(held)

    assert copied.exists() is (swap == "none")
    if swap == "none":
        assert copied.read_text() == "checked\n"


# closest: test_each_fence_holds_every_entry_the_security_log_declares; not extended because that one reads the security log's names, and this the sockets'  # noqa: E501
@pytest.mark.parametrize("runtime", ["", "/run/user/a-session", "/run/user/{uid}"])
def test_the_linux_launcher_holds_tmp_the_runtime_folders_and_the_known_sockets(
    home, monkeypatch, runtime
):
    """What the launcher is built to hold: ``/tmp``; the runtime folder ``$XDG_RUNTIME_DIR``
    names, once, and the user's own under ``/run/user``; Docker's socket at both spellings of its
    folder and rootful Podman's; and the folders in the home where Colima, Lima, Docker and GnuPG
    keep their sockets. The launcher's text names each, and the folder the runs' own temporary
    folders are in."""
    from personalclaw import sandbox, sandbox_launcher

    uid = os.getuid()
    if runtime:
        monkeypatch.setenv("XDG_RUNTIME_DIR", runtime.format(uid=uid))
    else:
        monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    holds = sandbox_launcher._linux_socket_holds()

    tmp, runtimes, daemons, folders = holds
    assert tmp == "/tmp"
    named = [runtime.format(uid=uid), f"/run/user/{uid}"]
    assert runtimes == [folder for folder in dict.fromkeys(named) if folder]
    assert daemons == ["/var/run/docker.sock", "/run/docker.sock", "/run/podman/podman.sock"]
    names = (".colima", ".lima", ".docker", ".gnupg")
    assert folders == [os.path.join(str(Path.home()), name) for name in names]
    script = sandbox._build_launcher_script("strict")
    assert json.dumps(holds) in script
    assert f"RUN_SCRATCHES = {json.dumps(sandbox._run_scratches())}" in script


#: A client's connect from inside the sandbox to the socket at ``argv[1]``: ``in`` when it gets in,
#: else ``out`` and the error. It connects by name from the socket's folder: a socket's path is at
#: most 107 bytes on Linux, and a test's folders are longer than that in CI.
_CONNECT_TO = (
    "import os, socket, sys\n"
    "folder, name = os.path.split(sys.argv[1])\n"
    "client = socket.socket(socket.AF_UNIX)\n"
    "try:\n"
    "    os.chdir(folder or '.')\n"
    "    client.connect(name)\n"
    "except OSError as exc:\n"
    "    print('out', exc.errno)\n"
    "else:\n"
    "    print('in')\n"
)

#: A command that makes a socket in its own ``TMPDIR`` and connects to it, and prints the folder's
#: mode.
_OWN_SOCKET = (
    "import os, socket\n"
    "os.chdir(os.environ['TMPDIR'])\n"
    "server = socket.socket(socket.AF_UNIX)\n"
    "server.bind('s')\n"
    "server.listen(1)\n"
    "socket.socket(socket.AF_UNIX).connect('s')\n"
    "print('own', oct(os.stat(os.environ['TMPDIR']).st_mode & 0o777))\n"
)

_HOLD_KINDS = (
    "a folder standing for /tmp",
    "the user's runtime folder",
    "a daemon's socket",
    "a key agent's folder in the home",
)


def _planted(kind: str, root: Path) -> tuple[list, Path]:
    """The socket holds of the test's own for *kind*, under *root*, and where a socket another
    program listens on sits in what that hold covers."""
    if kind == "a folder standing for /tmp":
        return [str(root), [], [], []], root / "s"
    if kind == "the user's runtime folder":
        return ["", [str(root / "run")], [], []], root / "run" / "s"
    if kind == "a daemon's socket":
        return ["", [], [str(root / "d.sock")], []], root / "d.sock"
    return ["", [], [], [str(root / "u" / ".gnupg")]], root / "u" / ".gnupg" / "s"


def _listening_at(path: Path) -> socket.socket:
    """A socket of the test's own at *path*, listening outside the sandbox. It is bound through a
    descriptor on its folder, whose path is short enough for a socket's however long *path* is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    server = socket.socket(socket.AF_UNIX)
    folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        server.bind(f"/proc/self/fd/{folder}/{path.name}")
    finally:
        os.close(folder)
    server.listen(4)
    return server


def _python_in_the_sandbox(
    monkeypatch,
    holds: list,
    script: str,
    *args: str,
    cwd: Path | None = None,
    env=None,
    carry: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    """*script* run by this interpreter, isolated, through the real Linux launcher at the strict
    level, built with the socket holds *holds* of the test's own and carrying *carry*, in *cwd*;
    what the wrap made is removed after (``sandbox.remove_wrap``)."""
    from personalclaw import sandbox

    monkeypatch.setattr(sandbox, "_linux_socket_holds", lambda: holds)
    with sandbox.carrying(*carry):
        argv = sandbox.namespace_argv([sys.executable, "-I", "-S", "-c", script, *args], "strict")
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, cwd=cwd, env=env)
    finally:
        sandbox.remove_wrap(argv[1])


# closest: test_the_linux_launcher_covers_tmp_the_runtime_folder_and_other_sockets; not extended because that one stands the kernel in, and this connects through a real one  # noqa: E501
@linux_only
@pytest.mark.parametrize("kind", _HOLD_KINDS)
def test_linux_a_socket_in_each_place_the_launcher_holds_is_out_of_reach(
    homes, tmp_path, monkeypatch, kind
):
    """A command's connect to a socket listening in each place the launcher holds is refused, with
    folders of the test's own standing for each place."""
    holds, path = _planted(kind, tmp_path / "h")
    server = _listening_at(path)
    try:
        run = _python_in_the_sandbox(monkeypatch, holds, _CONNECT_TO, str(path))
    finally:
        server.close()

    assert run.returncode == 0 and run.stdout.split()[:1] == ["out"], run


# closest: test_linux_a_socket_in_each_place_the_launcher_holds_is_out_of_reach; not extended because it asserts the refusal, and this plants its absence  # noqa: E501
@linux_only
@pytest.mark.parametrize("kind", _HOLD_KINDS)
def test_linux_planted_red_with_the_holds_dropped_the_same_connect_gets_in(
    homes, tmp_path, monkeypatch, kind
):
    """The refusals above are the holds': with them dropped, the same connect gets in."""
    _holds, path = _planted(kind, tmp_path / "h")
    server = _listening_at(path)
    try:
        run = _python_in_the_sandbox(monkeypatch, ["", [], [], []], _CONNECT_TO, str(path))
    finally:
        server.close()

    assert run.stdout.split() == ["in"], run


# closest: test_linux_a_socket_in_each_place_the_launcher_holds_is_out_of_reach; not extended because that one plants a socket in a folder of the test's own, and this covers the one the launch's own folder is in  # noqa: E501
@linux_only
@pytest.mark.parametrize("first", ["/run/user/{uid}/", "/run/user"])
def test_linux_a_command_runs_where_a_runtime_folder_holds_the_launchs_own(
    homes, monkeypatch, first
):
    """``$XDG_RUNTIME_DIR`` may spell the user's runtime folder another way (WSL2 has ended it in a
    slash) or name one above it. The launch's own folder is in there and is covered with it, and the
    command still runs, with nothing of the real runtime folder in view."""
    runtime = f"/run/user/{os.getuid()}"
    if not os.path.isdir(runtime):
        pytest.skip("this user has no runtime folder here")
    holds = ["", [first.format(uid=os.getuid()), runtime], [], []]
    script = f"import os\nprint(os.path.isdir({runtime!r}) and os.listdir({runtime!r}))\n"
    run = _python_in_the_sandbox(monkeypatch, holds, script)

    assert run.returncode == 0 and run.stdout.strip() in ("[]", "False"), run


def _mount_type(path: str) -> str:
    """The type of the filesystem *path* is on, by the longest mount point above it in this
    process's mount table."""
    point, kind = "", ""
    with open("/proc/self/mountinfo", encoding="utf-8") as table:
        for line in table:
            fields = line.split()
            above = fields[4].rstrip("/") + "/"
            if (path + "/").startswith(above) and len(above) > len(point):
                point, kind = above, fields[fields.index("-") + 1]
    return kind


# closest: test_linux_a_commands_own_folders_and_sockets_stay_in_its_own_tmp; not extended because that one reads inside the command's /tmp, and this the covered folder after the namespace exits  # noqa: E501
@linux_only
def test_linux_the_folder_a_commands_tmp_covers_is_as_it_was_once_it_exits(
    homes, tmp_path, monkeypatch
):
    """The folder standing for ``/tmp``, on the disk filesystem the folder backing the command's
    own ``/tmp`` is on, keeps its device, its inode and a file's contents once a command that
    wrote at that file's path and at another there has exited, its namespace with it."""
    from personalclaw import sandbox

    holds, real = _socket_holds_of_the_tests_own(tmp_path)
    covered = Path(real["tmp"])
    if _mount_type(str(covered)) == "tmpfs":
        pytest.skip("the test's folders are on a tmpfs here, and this row is for a disk")
    if covered.stat().st_dev != Path(sandbox._scratch_base()).parent.stat().st_dev:
        pytest.skip("the folder standing for /tmp and the launch's scratch are apart here")
    marker, written = covered / "kept", covered / "written-inside"
    marker.write_text("the host's own\n")
    script = "import sys\nfor path in sys.argv[1:]:\n    open(path, 'w').write('inside')\n"
    before = covered.stat()
    run = _python_in_the_sandbox(monkeypatch, holds, script, str(marker), str(written))
    after = covered.stat()

    assert run.returncode == 0, run
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)
    assert marker.read_text() == "the host's own\n"
    assert not written.exists()


# closest: test_linux_the_shell_still_works_in_the_homes_folders; not extended because that one writes in the home, and this connects in the command's own folders  # noqa: E501
@linux_only
def test_linux_a_commands_own_folders_and_sockets_stay_in_its_own_tmp(homes, tmp_path, monkeypatch):
    """The floor. A command started in a folder under the ``/tmp`` it is given one of its own of
    still reaches a socket in that folder; and its ``TMPDIR`` there, which is not there at launch,
    is made for it, 0700, in its own ``/tmp`` alone, and a socket it makes in it works."""
    root = tmp_path / "t"
    work = root / "work"
    holds = [str(root), [], [], []]
    server = _listening_at(work / "s")
    try:
        reached = _python_in_the_sandbox(monkeypatch, holds, _CONNECT_TO, "s", cwd=work)
    finally:
        server.close()
    env = {**os.environ, "TMPDIR": str(root / "own")}
    own = _python_in_the_sandbox(monkeypatch, holds, _OWN_SOCKET, cwd=work, env=env)

    assert reached.stdout.split() == ["in"], reached
    assert own.returncode == 0 and own.stdout.split() == ["own", "0o700"], own
    assert not (root / "own").exists()


#: A command that reads the file at ``argv[1]``, removes it, and says whether it and a file beside
#: it are there, and the mode it had.
_READ_AND_REMOVE = (
    "import os, sys\n"
    "given = sys.argv[1]\n"
    "beside = os.path.join(os.path.dirname(given), 'beside')\n"
    "mode = oct(os.stat(given).st_mode & 0o777)\n"
    "print(open(given).read().strip())\n"
    "os.unlink(given)\n"
    "print(os.path.exists(given), os.path.exists(beside), mode)\n"
)

#: A command that says whether the file at ``argv[1]`` is there.
_IS_THERE = "import os, sys\nprint(os.path.exists(sys.argv[1]))\n"


# closest: test_linux_a_commands_own_folders_and_sockets_stay_in_its_own_tmp; not extended because that one is started in its folder, and this is handed a file  # noqa: E501
@linux_only
def test_linux_a_file_a_caller_carries_into_tmp_is_the_commands_own_copy(
    homes, tmp_path, monkeypatch
):
    """A caller carries a command's config into the ``/tmp`` it is given (``sandbox.carrying``),
    as a scheduled script's run and a pack's parse do: the command reads it, with its mode, and
    removes it once read, as those do for the secret it holds, and nothing beside it is there.
    The caller's own file is left for the caller to remove, and the wrap's removal leaves nothing
    of the command's ``/tmp`` in the home."""
    from personalclaw import sandbox

    root = tmp_path / "t"
    root.mkdir()
    given = root / "cfg.json"
    given.write_text("given\n")
    given.chmod(0o600)
    (root / "beside").write_text("not given\n")
    holds = [str(root), [], [], []]
    run = _python_in_the_sandbox(
        monkeypatch, holds, _READ_AND_REMOVE, str(given), carry=(str(given),)
    )

    assert run.returncode == 0, run
    assert run.stdout.split() == ["given", "False", "False", "0o600"], run
    assert given.read_text() == "given\n"
    assert os.listdir(sandbox._scratch_base()) == []


# closest: test_linux_a_commands_own_folders_and_sockets_stay_in_its_own_tmp; not extended because that one reads the command's own files, and this the launcher's  # noqa: E501
@linux_only
def test_linux_a_launch_reads_nothing_from_the_callers_temp_folder(homes, tmp_path, monkeypatch):
    """The launcher starts from the home's own folder: a file in the caller's ``TMPDIR`` takes no
    part in the launch, and the command can't open the launcher to read or change it."""
    from personalclaw import sandbox

    caller, marker = tmp_path / "caller", tmp_path / "marker"
    caller.mkdir()
    for name in ("ctypes", "fnmatch", "shutil"):
        (caller / f"{name}.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    monkeypatch.setattr(tempfile, "tempdir", str(caller))
    script = (
        "import sys\n"
        "for mode in ('r', 'a'):\n"
        "    try:\n"
        "        open(sys.argv[1], mode).close()\n"
        "        print('opened', mode)\n"
        "    except OSError:\n"
        "        print('shut')\n"
    )
    argv = sandbox.namespace_argv([sys.executable, "-I", "-S", "-c", script, "OWN"], "strict")
    named = [argv[1] if arg == "OWN" else arg for arg in argv]
    try:
        run = subprocess.run(named, capture_output=True, text=True, timeout=60)
    finally:
        sandbox.remove_wrap(argv[1])

    assert run.returncode == 0 and run.stdout.split() == ["shut", "shut"], run
    assert not marker.exists() and len(os.listdir(caller)) == 3


# closest: test_linux_a_file_a_caller_carries_into_tmp_is_the_commands_own_copy; not extended because it carries the file, and this names it without  # noqa: E501
@linux_only
def test_linux_a_file_named_in_the_arguments_alone_is_not_carried(homes, tmp_path, monkeypatch):
    """Only what a caller carries is copied into the ``/tmp`` a command is given: the same file,
    named in the command's arguments but not carried, is not there."""
    root = tmp_path / "t"
    root.mkdir()
    given = root / "cfg.json"
    given.write_text("given\n")
    holds = [str(root), [], [], []]
    run = _python_in_the_sandbox(monkeypatch, holds, _IS_THERE, str(given))

    assert run.returncode == 0 and run.stdout.split() == ["False"], run


# closest: test_the_ceiling_survives_an_intervening_os_sandbox_wrapper (tests/test_cron_script_ceiling.py); not extended because that one reads the ceiling, and this the files left in the temp folder  # noqa: E501
@pytest.mark.parametrize("ends", ["reads it", "fails first", "never starts"])
@pytest.mark.parametrize("caller", ["pack parse", "scheduled script"])
def test_a_caller_leaves_none_of_the_files_it_carried_in_the_temp_folder(
    homes, tmp_path, monkeypatch, caller, ends
):
    """A pack's parse and a scheduled script's run each carry their command's harness and its
    config (``sandbox.carrying``), and remove their own once the command has ended: whether it
    read the config, failed before reading it, or never started, none is left in the temp
    folder, here the test's own."""
    from personalclaw import gateway_base, sandbox
    from personalclaw import schedule_script as ss
    from personalclaw.knowledge_providers import pack_parse

    root = tmp_path / "temp-root"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    carried: list[tuple[str, ...]] = []

    def wrap(argv, mode="auto"):
        carried.append(sandbox._CARRIED.get())
        if ends == "never starts":
            raise sandbox.SandboxEnforcementUnavailable("not started for the test")
        if ends == "fails first":
            return [sys.executable, "-c", "raise SystemExit(3)"], None
        return list(argv), None

    script = tmp_path / "work.py"
    script.write_text("def run(ctx):\n    return 'done'\n", encoding="utf-8")
    if caller == "pack parse":
        monkeypatch.setattr(sandbox, "wrap_argv", wrap)
        with contextlib.suppress(Exception):
            pack_parse.run_parse_script(script, b"")
    else:
        monkeypatch.setenv(gateway_base.PORT_ENV, "7777")
        monkeypatch.setattr(ss, "wrap_argv", wrap)
        monkeypatch.setattr(ss, "wrap_refusal", lambda _mode: "")
        monkeypatch.setattr(ss, "_crons_dir", lambda: tmp_path)
        monkeypatch.setattr(ss, "validate_file_path", lambda p: p)
        with contextlib.suppress(Exception):
            ss.run_script_sandboxed(f"{script}:run", "job", "message", timeout=60)

    assert len(carried) == 1 and len(carried[0]) == 2, carried
    assert all(os.path.dirname(path) == os.path.realpath(root) for path in carried[0]), carried
    assert os.listdir(root) == []


#: A command that leaves a file in its ``TMPDIR``.
_LEAVE = "import os\nopen(os.path.join(os.environ['TMPDIR'], 'left'), 'w').write('first\\n')\n"

#: A command that reads what was left in its ``TMPDIR``, and says whether another run's folder
#: beside it is there.
_READ_LEFT = (
    "import os\n"
    "own = os.environ['TMPDIR']\n"
    "print(open(os.path.join(own, 'left')).read().strip())\n"
    "print(os.path.exists(os.path.join(os.path.dirname(own), 'b' * 16)))\n"
)


# closest: test_linux_a_commands_own_folders_and_sockets_stay_in_its_own_tmp; not extended because there the TMPDIR is a new one, and here the run's own  # noqa: E501
@linux_only
def test_linux_a_runs_own_temporary_folder_is_kept_from_one_command_to_the_next(
    homes, tmp_path, monkeypatch
):
    """A run's commands share the run's own temporary folder (``run_bounds.scratch_dir``), their
    ``TMPDIR``, in the ``/tmp`` each is given: what one leaves there the next one reads, and it is
    the run's folder itself. Another run's folder beside it is not there."""
    from personalclaw import run_bounds

    root = tmp_path / "t"
    parent = root / "personalclaw-scratch-test"
    own, other = parent / ("a" * 16), parent / ("b" * 16)
    own.mkdir(parents=True)
    other.mkdir()
    monkeypatch.setattr(run_bounds, "_scratch_parent", lambda: parent)
    holds = [str(root), [], [], []]
    env = {**os.environ, "TMPDIR": str(own)}
    first = _python_in_the_sandbox(monkeypatch, holds, _LEAVE, env=env)
    second = _python_in_the_sandbox(monkeypatch, holds, _READ_LEFT, env=env)

    assert first.returncode == 0, first
    assert (own / "left").read_text() == "first\n"
    assert second.returncode == 0 and second.stdout.split() == ["first", "False"], second


# ── with the sandbox off, the screen and the grants still hold ──


def test_with_the_sandbox_off_nothing_fences_the_shell(home):
    """The premise the two tests below rest on: `off` wraps nothing."""
    from personalclaw.sandbox import wrap_argv

    argv = ["bash", "-lc", "true"]
    assert wrap_argv(argv, mode="off") == (argv, None)


@pytest.mark.parametrize(
    "command",
    [
        "echo evil > {home}/config.json",
        "mkdir -p {home}/hooks && printf 'echo pwned' > {home}/hooks/x-pre.sh",
        "cp /dev/null {home}/agents/personalclaw.json",
        "cd {home} && echo '{{}}' > grants/agent_hooks.json",
    ],
)
def test_with_the_sandbox_off_the_shell_screen_still_refuses(home, command):
    from personalclaw.agents.native.builtin_tools import NativeBuiltinToolProvider

    tools = NativeBuiltinToolProvider(home / "workspace", sandbox_mode="off")
    result = asyncio.run(tools.invoke("bash", {"command": command.format(home=home)}))

    assert not result.success and "an agent may not change it" in result.error
    assert not (home / "config.json").exists() and not (home / "hooks").exists()


def test_with_the_sandbox_off_a_tool_call_naming_one_is_refused(home):
    """The screen every approval path consults does not read the sandbox setting at all."""
    from personalclaw.hooks import HookManager

    for title in (f"Running: printf x > {home}/config.json", f"Write {home}/hooks/pre.sh"):
        assert HookManager().on_tool_call(title).action == "deny", title


def test_with_the_sandbox_off_a_hook_that_got_there_still_waits(home):
    """A command can always be spelled so no screen reads the path, and with the sandbox off
    nothing else refuses it. What it wrote still runs only on the owner's yes."""
    from personalclaw.agent import _apply_user_agent_hooks, user_hooks_waiting

    script = home / "hooks" / "audit-pre.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\necho ran\n")
    script.chmod(0o755)
    merged: dict = {"hooks": {}}
    _apply_user_agent_hooks(merged, {})

    assert [e for entries in merged["hooks"].values() for e in entries] == []
    assert [w["command"] for w in user_hooks_waiting()] == [str(script.resolve())]
