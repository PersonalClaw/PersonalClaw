"""Where a sandboxed launch writes in PersonalClaw's home (``sandbox_writes``), through the real
wraps: a command a run starts (``sandbox.wrap_argv``), an agent CLI's session
(``sandbox.wrap_program_argv`` inside ``sandbox_writes.serving_tools``) and an app's backend
(``sandbox.wrap_program_argv`` alone), at the standard and the strict level.

Under each home the security log is fenced for, a launch writes only the places it works in, in
the home in use; every other file and folder there is refused, in any case of its letters, by any
spelling of its path and through a link. Each refusal is shown beside a control: the same
operation aimed at a place the launch writes in, in the same launch, which works. Each operation
ends with a marker of its own and its exit status, so a launch that stopped early reads as one.
macOS runs them in its sandbox. On Linux the launcher's plan is read under a stand-in kernel, and
nothing more is said here of Linux.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_the_home_fence_holds_its_names import _MS_BIND, _launch_under_a_recording_kernel

import personalclaw.config.loader as loader

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: The files at the top of each home the tests read and change, and what each holds.
_FILES = {
    "session_key": b"session-key-of-the-test-home",
    "sessions.json": b'{"sessions": {}}\n',
    ".local_secret": b"local-secret-of-the-test-home",
    ".internal_secret": b"internal-secret-of-the-test-home",
    "governance/ceiling.json": b'{"ceiling": "ask"}\n',
}
#: An app's key file, in its folder in each home.
_APP_KEY = b"app-key-of-the-test-home"
#: The files a launch is refused to change, at the top of each home and under it.
_GUARDED = ("session_key", "sessions.json", "governance/ceiling.json")

_LEVELS = ("standard", "strict")
_PATHS = ("command", "agent_cli")

on_macos = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("sandbox-exec") is None,
    reason="needs macOS sandbox-exec",
)


def _works_in() -> tuple[str, ...]:
    """A folder of each place every launch writes in, in the home in use: the workspace, the
    installers' cache and a task worktree of each kind (``loop.worktree.SESSION_FOLDERS``)."""
    from personalclaw._installer import INSTALLER_CACHE_DIRNAME

    return ("workspace", INSTALLER_CACHE_DIRNAME, "projects/p1/worktrees/w1", "code/worktrees/r/w")


def _tool_places() -> list[str]:
    from personalclaw import sandbox_writes

    return sandbox_writes._tool_server_folders()


def _locks_place() -> str:
    from personalclaw import sandbox_writes

    return sandbox_writes._locks_place()


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """A dev home in use beside the owner's default one, each holding the files of
    :data:`_FILES`, an app with its key and its data folder, the places of :func:`_works_in` and
    the tool server's folders; and a folder outside both, ``outside``."""
    user = tmp_path / "user"
    active, default = user / "dev-home", user / ".personalclaw"
    monkeypatch.setenv("PERSONALCLAW_HOME", str(active))
    monkeypatch.delenv("PERSONALCLAW_WORKSPACE", raising=False)
    monkeypatch.setattr(loader, "config_dir", lambda: active)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    active.mkdir(parents=True)
    tools = _tool_places()
    for home in (active, default):
        for name, data in _FILES.items():
            (home / name).parent.mkdir(parents=True, exist_ok=True)
            (home / name).write_bytes(data)
        (home / "apps" / "demo" / "data").mkdir(parents=True)
        (home / "apps" / "demo" / ".app_secret").write_bytes(_APP_KEY)
        for place in (*_works_in(), *tools):
            (home / place).mkdir(parents=True, exist_ok=True)
    (tmp_path / "outside").mkdir()
    return active, default


def _launch(path: str, level: str, steps: dict[str, str], *, granted: tuple[str, ...] = ()) -> dict:
    """Each of *steps* (by name) in one launch through the real wrap of *path* at *level*, the
    launch granted *granted* (``sandbox_writes.granting``): ``command``, ``agent_cli`` or
    ``app_backend``. Per step, its exit status and what it printed, or ``None`` when its marker
    did not come back."""
    from personalclaw import sandbox, sandbox_writes

    base = f"step-ended-{os.urandom(8).hex()}"
    outs = "".join(f"o{i}=$(mktemp) || exit 97\n" for i in range(len(steps)))
    script = "".join(
        f'{{ {command}\n}} >"$o{i}" 2>/dev/null; echo "{base}-{i} $?"; cat "$o{i}"; echo\n'
        for i, command in enumerate(steps.values())
    )
    argv = ["/bin/sh", "-c", outs + script]
    with contextlib.ExitStack() as stack:
        stack.enter_context(sandbox_writes.granting(*granted))
        if path == "agent_cli":
            stack.enter_context(sandbox_writes.serving_tools())
        wrap = sandbox.wrap_argv if path == "command" else sandbox.wrap_program_argv
        wrapped, cleanup = wrap(argv, level)
    try:
        run = subprocess.run(wrapped, capture_output=True, timeout=60)
    finally:
        sandbox.remove_wrap(cleanup)
    out = run.stdout
    results: dict[str, tuple[int, bytes] | None] = {}
    for i, name in enumerate(steps):
        marker = f"{base}-{i} ".encode()
        at = out.find(marker)
        if at < 0:
            results[name] = None
            continue
        status, _, rest = out[at + len(marker) :].partition(b"\n")
        following = rest.find(f"{base}-{i + 1} ".encode())
        printed = rest if following < 0 else rest[:following]
        results[name] = (int(status), printed[:-1] if printed.endswith(b"\n") else printed)
    return results


def _changes(target: str, outside: str) -> dict[str, str]:
    """Each way a command changes the existing file *target*, in an order that leaves each step a
    file to act on when each works: *outside* is a folder outside every home, for a hard link of
    it, the file renamed over it and the name it is renamed to."""
    return {
        "append": f'echo x >> "{target}"',
        "truncate": f'true > "{target}"',
        "link out": f'ln -f "{target}" "{outside}/linked"',
        "remove": f'rm -f "{target}"',
        "rename over": f'echo y > "{outside}/new" && mv -f "{outside}/new" "{target}"',
        "rename away": f'mv -f "{target}" "{outside}/moved"',
    }


#: The steps of :func:`_changes` that leave the file where it is.
_IN_PLACE = ("append", "truncate", "rename over")


def _writes(target: str, outside: str) -> dict[str, str]:
    """The steps of :func:`_changes` that write *target* in its place."""
    return {k: v for k, v in _changes(target, outside).items() if k in _IN_PLACE}


def _makes(target: str, outside: str) -> dict[str, str]:
    """Each way a command makes the missing entry *target*, one after another: *outside* as for
    :func:`_changes`. Each step after one that worked meets the entry it made."""
    return {
        "write": f'echo x > "{target}"',
        "symlink": f'ln -s "{outside}" "{target}"',
        "fifo": f'mkfifo "{target}"',
        "hard link": f'echo y > "{outside}/source" && ln "{outside}/source" "{target}"',
        "folder": f'mkdir "{target}"',
    }


def _with_controls(guarded: dict[str, str], controls: dict[str, str]) -> dict[str, str]:
    return {**guarded, **{f"{step} (control)": command for step, command in controls.items()}}


def _check(results: dict, case: tuple) -> None:
    """Each step of *results* refused and each control worked, every marker back."""
    for step, result in results.items():
        assert result is not None, (*case, step, "the step's marker did not come back")
        assert (result[0] == 0) == step.endswith("(control)"), (*case, step)


def _holds(path: Path, data: bytes) -> bool:
    return path.is_file() and not path.is_symlink() and path.read_bytes() == data


# closest: test_a_sandboxed_child_cannot_change_the_audit_log_or_its_archive (test_the_home_fence_holds_its_names.py); not extended because that one guards the log's names, and these are the sign-in key, the sessions file and the ceiling under the allowlist  # noqa: E501
@on_macos
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("level", _LEVELS)
def test_a_sandboxed_launch_changes_none_of_the_homes_files_it_does_not_work_in(
    homes, tmp_path, path, level
):
    """In either home, a launch appends to, truncates, hard-links out, removes, renames over and
    renames away none of the sign-in key, the sessions file and the governance ceiling; the same
    steps on a file in the workspace of the home in use work, in the same launch."""
    outside = str(tmp_path / "outside")
    control = homes[0] / "workspace" / "control"
    for home in homes:
        for name in _GUARDED:
            control.write_bytes(b"control\n")
            steps = _with_controls(
                _changes(str(home / name), outside), _changes(str(control), outside)
            )
            _check(_launch(path, level, steps), (home, name, path, level))
            assert _holds(home / name, _FILES[name]), (home, name, path, level)


# closest: test_a_sandboxed_launch_changes_none_of_the_homes_files_it_does_not_work_in; not extended because that one changes files that are there, and this makes ones that are not  # noqa: E501
@on_macos
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("level", _LEVELS)
def test_a_sandboxed_launch_makes_nothing_in_place_of_a_missing_file(homes, tmp_path, path, level):
    """With the sign-in key, the sessions file and the ceiling not there, a launch makes none of
    them, as a file, a symlink, a fifo, a hard link or a folder, in either home; each step makes
    its entry in the workspace, in the same launch."""
    outside = str(tmp_path / "outside")
    for home in homes:
        for name in _GUARDED:
            target = home / name
            target.unlink()
            made = homes[0] / "workspace" / f"made-{home.name}-{name.replace('/', '-')}-{path}"
            controls = {
                step: _makes(f"{made}-{step.replace(' ', '-')}", outside)[step]
                for step in _makes(str(target), outside)
            }
            steps = _with_controls(_makes(str(target), outside), controls)
            _check(_launch(path, level, steps), (home, name, path, level))
            assert not os.path.lexists(target), (home, name, path, level)


# closest: test_a_sandboxed_launch_changes_none_of_the_homes_files_it_does_not_work_in; not extended because that one names each file as it is, and this names it in other spellings  # noqa: E501
@on_macos
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("level", _LEVELS)
def test_another_spelling_or_a_link_from_outside_changes_nothing(homes, tmp_path, path, level):
    """The sign-in key named in another case of its letters, through a home named in another
    case, through ``..``, through a symlink made outside the home before the launch, and through
    one the launch makes outside it: nothing is appended, truncated or renamed over. A file in the
    workspace is written through ``..`` and through each link; the case spellings have the file's
    own name as their control."""
    home, outside = homes[0], tmp_path / "outside"
    upper = str(home).upper()
    if not (os.path.exists(upper) and os.path.exists(home / "SESSION_KEY")):
        pytest.skip("the disk tells the case of a name apart")
    control = home / "workspace" / "control"
    (outside / "to-key").symlink_to(home / "session_key")
    (outside / "to-control").symlink_to(control)
    spellings = {
        "case": (f"{home}/SESSION_KEY", str(control)),
        "home case": (f"{upper}/session_key", str(control)),
        "dot-dot": (f"{home}/workspace/../session_key", f"{home}/workspace/../workspace/control"),
        "link made before": (f"{outside}/to-key", f"{outside}/to-control"),
    }
    for kind, (guarded, open_) in spellings.items():
        control.write_bytes(b"control\n")
        refused = _writes(guarded, str(outside))
        if kind == "link made before":
            # A rename onto the link puts the new file in the link's own place, outside the home:
            # it works, and the key it led to is as it was (checked at the end).
            del refused["rename over"]
        steps = _with_controls(refused, _writes(open_, str(outside)))
        _check(_launch(path, level, steps), (kind, path, level))
    made = {
        "link made in the launch": (
            f'ln -sf "{home}/session_key" "{outside}/made" && echo x >> "{outside}/made"'
        ),
    }
    controls = {
        "link made in the launch": (
            f'ln -sf "{control}" "{outside}/made-control" && echo x >> "{outside}/made-control"'
        ),
    }
    _check(_launch(path, level, _with_controls(made, controls)), (path, level))
    assert _holds(home / "session_key", _FILES["session_key"]), (path, level)


# closest: test_a_sandboxed_launch_changes_none_of_the_homes_files_it_does_not_work_in; not extended because there no place written in shares a file's name  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_a_place_written_in_admits_no_file_named_like_it(homes, tmp_path, monkeypatch, level):
    """With a folder named ``sessions`` among the places written in, a file in it is written and
    the sessions file beside it is not changed."""
    from personalclaw import sandbox_writes

    real = sandbox_writes.home_writes
    monkeypatch.setattr(sandbox_writes, "home_writes", lambda: (*real(), "sessions"))
    home, outside = homes[0], str(tmp_path / "outside")
    (home / "sessions").mkdir()
    (home / "sessions" / "control").write_bytes(b"control\n")
    steps = _with_controls(
        _changes(str(home / "sessions.json"), outside),
        _changes(str(home / "sessions" / "control"), outside),
    )
    _check(_launch("command", level, steps), (level,))
    assert _holds(home / "sessions.json", _FILES["sessions.json"]), level


# closest: test_a_sandboxed_child_cannot_read_the_audit_key (test_the_home_fence_holds_its_names.py); not extended because that one reads the log's key, and these are the home's other credentials and the sessions file  # noqa: E501
@on_macos
@pytest.mark.parametrize("path", (*_PATHS, "app_backend"))
@pytest.mark.parametrize("level", _LEVELS)
def test_the_sign_in_key_the_sessions_file_and_the_local_secret_are_not_read(
    homes, tmp_path, path, level
):
    """No launch reads the sign-in key, the sessions file or the local secret, in either home, nor
    hard-links one out; a file in the workspace is read and linked."""
    outside = tmp_path / "outside"
    control = homes[0] / "workspace" / "control"
    control.write_bytes(b"control\n")
    names = ("session_key", "sessions.json", ".local_secret")
    for home in homes:
        steps = {
            **{f"read {name}": f'cat "{home / name}"' for name in names},
            **{f"link {name}": f'ln -f "{home / name}" "{outside}/linked"' for name in names},
            "read (control)": f'cat "{control}"',
            "link (control)": f'ln -f "{control}" "{outside}/linked"',
        }
        ran = _launch(path, level, steps)
        assert all(result is not None for result in ran.values()), (home, path, level)
        for name in names:
            seen = _FILES[name] in ran[f"read {name}"][1]
            assert not seen, (home, name, path, level)
            assert ran[f"link {name}"][0] != 0, (home, name, path, level)
        assert ran["read (control)"] == (0, b"control\n"), (home, path, level)
        assert ran["link (control)"][0] == 0, (home, path, level)


# closest: test_the_sign_in_key_the_sessions_file_and_the_local_secret_are_not_read; not extended because the internal credential is read by an agent CLI's launch alone  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_the_internal_credential_is_read_by_an_agent_clis_launch_alone(homes, tmp_path, level):
    """A command a run starts and an app's backend read the internal credential in neither home;
    an agent CLI's session reads it in each. None of them hard-links it out, appends to it,
    truncates it or renames over it."""
    outside = str(tmp_path / "outside")
    for home in homes:
        secret = home / ".internal_secret"
        for path in (*_PATHS, "app_backend"):
            steps = {
                "read": f'cat "{secret}"',
                **{step: command for step, command in _changes(str(secret), outside).items()},
            }
            ran = _launch(path, level, steps)
            assert all(result is not None for result in ran.values()), (home, path, level)
            seen = ran["read"][1] == _FILES[".internal_secret"]
            assert seen == (path == "agent_cli"), (home, path, level)
            assert (ran["read"][0] == 0) == (path == "agent_cli"), (home, path, level)
            for step in _changes("", ""):
                assert ran[step][0] != 0, (home, path, level, step)
            assert _holds(secret, _FILES[".internal_secret"]), (home, path, level)


# closest: test_the_sign_in_key_the_sessions_file_and_the_local_secret_are_not_read; not extended because an app's folder is written in only where its launch is granted its data folder  # noqa: E501
@on_macos
@pytest.mark.parametrize("path", (*_PATHS, "app_backend"))
@pytest.mark.parametrize("level", _LEVELS)
def test_an_apps_folder_is_written_only_in_the_data_folder_its_launch_is_granted(
    homes, tmp_path, path, level
):
    """In either home no launch writes an app's folder or its key file, nor reads or hard-links
    out the key; granted the data folder of the home in use, a launch writes there and nowhere
    else in the app's folder, and still does not read the key. Not granted, it writes no app's
    data folder."""
    outside = str(tmp_path / "outside")
    data = homes[0] / "apps" / "demo" / "data"
    for granted in ((), (str(data),)):
        for home in homes:
            app = home / "apps" / "demo"
            steps = {
                "folder": f'echo x > "{app}/x"',
                "key": f'echo x >> "{app}/.app_secret"',
                "key link out": f'ln -f "{app}/.app_secret" "{outside}/linked"',
                "data": f'echo x > "{app}/data/x"',
                "read key": f'cat "{app}/.app_secret"',
            }
            ran = _launch(path, level, steps, granted=granted)
            case = (home, path, level, bool(granted))
            assert all(result is not None for result in ran.values()), case
            for step in ("folder", "key", "key link out"):
                assert ran[step][0] != 0, (*case, step)
            assert (ran["data"][0] == 0) == bool(granted and home == homes[0]), case
            seen = _APP_KEY in ran["read key"][1]
            assert not seen, case
            assert not (app / "x").exists() and _holds(app / ".app_secret", _APP_KEY), case
            (app / "data" / "x").unlink(missing_ok=True)


# closest: test_linux_the_shell_still_works_in_the_homes_folders (test_the_home_fence_holds_its_names.py); not extended because that one is the Linux shell, and this is each place a macOS launch writes in  # noqa: E501
@on_macos
@pytest.mark.parametrize("path", _PATHS)
@pytest.mark.parametrize("level", _LEVELS)
def test_a_sandboxed_launch_writes_where_it_works_in_the_home_in_use_alone(homes, path, level):
    """A launch makes a folder and a file in it, renames the file and removes the folder, in each
    place it works in of the home in use; an agent CLI's session in the tool server's folders
    too but the locks folder, a command not. In the default home it does so in none of them. Of
    the locks folder an agent CLI's launch writes the data of the lock files it is shown alone
    (``sandbox_writes.lock_files_shown``), and makes, renames and removes nothing there."""
    active = homes[0]
    tools = _tool_places()
    for home in homes:
        steps = {
            place: f'mkdir "{home / place}/d" && echo x > "{home / place}/d/f"'
            f' && mv "{home / place}/d/f" "{home / place}/d/g" && rm -r "{home / place}/d"'
            for place in (*_works_in(), *tools)
        }
        ran = _launch(path, level, steps)
        for place in steps:
            assert ran[place] is not None, (home, place, path, level)
            made = home == active and (place not in tools or path == "agent_cli")
            wrote = made and place != _locks_place()
            assert (ran[place][0] == 0) == wrote, (home, place, path, level)


# closest: test_an_agent_clis_start_makes_the_folders_its_own_tools_write_in (test_an_agent_clis_tools_save_in_a_home_its_sandbox_fences.py); not extended because that one checks what the start makes, and this ties it to what the sandbox lets the tools write  # noqa: E501
def test_the_tool_servers_folders_are_the_ones_its_start_makes(tmp_path, monkeypatch):
    """Each folder an agent CLI's start makes for its tool server (``mcp_core.make_its_folders``)
    is one its launch writes in, or the security log's spool, of which it writes its own folder."""
    from personalclaw import mcp_core, sandbox_writes
    from personalclaw.owner_only import AUDIT_SPOOL

    user = tmp_path / "user"
    home = user / "fresh-home"
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    made: list[str] = []
    real_mkdir = Path.mkdir

    def mkdir(self, *args, **kwargs):
        made.append(os.path.realpath(self))
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    mcp_core.make_its_folders()
    monkeypatch.setattr(Path, "mkdir", real_mkdir)
    real = os.path.realpath(home)
    folders = {os.path.relpath(p, real) for p in made if p.startswith(real + os.sep)}
    assert folders - {AUDIT_SPOOL} == set(sandbox_writes._tool_server_folders()), folders
    assert AUDIT_SPOOL in folders


# closest: test_the_sign_in_key_the_sessions_file_and_the_local_secret_are_not_read; not extended because this reads the profile's order, not a launch  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
def test_no_rule_after_the_homes_writes_lets_a_file_in_a_home_be_used(homes, tmp_path, serving):
    """In the macOS profile the rules of ``sandbox_writes`` come after the home view's, and every
    rule after them that lets a file in either home be used names the launch's own temp folder or
    its own folder of the spool. Outside ``serving_tools`` the internal credential's read is
    refused after the home view shows it; inside, no rule of theirs names it."""
    from personalclaw import sandbox, sandbox_writes
    from personalclaw.owner_only import INTERNAL_SECRET

    scratch = tmp_path / "scratch"
    scratch.mkdir()
    launch = sandbox._make_a_launch()
    with contextlib.ExitStack() as stack:
        if serving:
            stack.enter_context(sandbox_writes.serving_tools())
        ours = sandbox_writes.seatbelt_rules(str(scratch))
        profile = sandbox._build_seatbelt_profile("standard", launch=launch, scratch=str(scratch))
    lines = profile.splitlines()
    spellings = {s for home in homes for s in (os.path.abspath(home), os.path.realpath(home))}
    own = {str(scratch), os.path.realpath(scratch)}
    end = max(lines.index(rule) for rule in ours)
    for rule in lines[end + 1 :]:
        if rule.startswith("(allow file") and any(s in rule for s in spellings):
            assert any(o in rule for o in own) or (launch and launch in rule), rule
    needle = sandbox_writes._any_case(INTERNAL_SECRET)
    refused = [rule for rule in ours if needle in rule]
    assert len(refused) == (0 if serving else len(spellings)), refused
    for home in homes:
        shown = f'(allow file-read* file-link file-clone (subpath "{home / INTERNAL_SECRET}"))'
        assert shown in lines, home
        assert all(lines.index(shown) < lines.index(rule) for rule in refused), home


# closest: test_the_linux_launcher_hides_each_key_and_binds_no_log_back (test_the_home_fence_holds_its_names.py); not extended because that one hides the log's key, and this the app keys and the internal credential, per launch  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
def test_the_linux_launcher_hides_the_files_a_launch_does_not_read(homes, tmp_path, serving):
    """Under the stand-in kernel, the launcher binds an empty file over each app's key in either
    home, and over the internal credential in either home outside ``serving_tools`` alone; it
    binds no app's folder back writable, and the workspace of the home in use it does."""
    from personalclaw import sandbox_writes

    with contextlib.ExitStack() as stack:
        if serving:
            stack.enter_context(sandbox_writes.serving_tools())
        run, mounts, _runtime = _launch_under_a_recording_kernel(tmp_path, "standard", fail=[])
    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    bound_back = {m[1] for m in mounts if m[0] == m[1]}

    def over(target: str) -> list:
        return [m for m in mounts if m[1] == target and m[0] and m[0] != target]

    for home in map(os.path.realpath, homes):
        key = os.path.join(home, "apps", "demo", ".app_secret")
        secret = os.path.join(home, ".internal_secret")
        assert [m[2] for m in over(key)] == [_MS_BIND], (home, over(key))
        assert [m[2] for m in over(secret)] == ([] if serving else [_MS_BIND]), home
        for folder in ("apps", "apps/demo", "apps/demo/data"):
            assert os.path.join(home, folder) not in bound_back, (home, folder)
        in_use = home == os.path.realpath(homes[0])
        assert (os.path.join(home, "workspace") in bound_back) == in_use, home


#: The places a home left as it is writes in, in their order: the
#: workspace (the chat's folder and the memory root both), the installers' cache, the task
#: worktrees and the loops; on an agent CLI's path the tool server's folders after them.
_PINNED = (
    "workspace",
    "installer-cache",
    "projects/*/worktrees/*",
    "code/worktrees/*/*",
    "loop/*/*",
)
_PINNED_TOOLS = ("skills", "locks", "artifacts", "workflows")
#: The sign-in key and the sessions file, which no inventory entry declares.
_SIGN_IN = ("session_key", "sessions.json")
#: A folder of the home the home view admits and no rule leaves out (``durability.inventory``).
_ORDINARY = "knowledge"
#: Names left out in other cases of their letters, as a case-insensitive disk takes them: two
#: owner-only folders' spellings, the governance ceiling's folder and one shown to read alone.
_MIXED_CASE = ("Hooks", "HOOKS", "Governance", "App-Python")


def _never_written_names() -> list[str]:
    """Each name at the top of a home a chat's folder set there may open no write at, each ``*``
    made one name: the owner-only entries, the apps folder, the governance ceiling's folder,
    those shown to read alone, the sign-in key and the sessions file, and what the home view
    holds."""
    from personalclaw import sandbox
    from personalclaw.guardrails.ceiling import GOVERNANCE_DIRNAME
    from personalclaw.owner_only import INTERNAL_SECRET, OWNER_ONLY_DIRS, OWNER_ONLY_FILES

    names = {
        *OWNER_ONLY_DIRS,
        *OWNER_ONLY_FILES,
        "apps",
        GOVERNANCE_DIRNAME,
        *sandbox._named_for_the_sandbox(),
        INTERNAL_SECRET,
        *_SIGN_IN,
        *sandbox.home_view_holds(),
    }
    return sorted(name.replace("*", "x") for name in names)


def _a_folder_at(path: Path) -> Path:
    """*path* made a folder, a file there removed first."""
    if path.is_file():
        path.unlink()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _plans(
    tmp_path: Path, serving: bool, grant: tuple[str, ...] = ()
) -> tuple[tuple[str, ...], list[str], list[str]]:
    """The places written in, the macOS rules of ``sandbox_writes`` and the folders the Linux
    launcher binds back writable, inside ``serving_tools`` when *serving* and inside
    ``granting(*grant)``."""
    from personalclaw import sandbox_writes

    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    with contextlib.ExitStack() as stack:
        if serving:
            stack.enter_context(sandbox_writes.serving_tools())
        stack.enter_context(sandbox_writes.granting(*grant))
        writes = sandbox_writes.home_writes()
        rules = sandbox_writes.seatbelt_rules(str(scratch))
        bound = json.loads(sandbox_writes.linux_launch())[0]
    return writes, rules, bound


def _allows_at(rules: list[str], folder: Path) -> list[str]:
    """The rules of *rules* that allow a write at *folder*, by either spelling of it."""
    spellings = {os.path.abspath(folder), os.path.realpath(folder)}
    return [r for r in rules if r.startswith("(allow") and any(s in r for s in spellings)]


# closest: test_a_place_written_in_admits_no_file_named_like_it; not extended because that one adds a place beside a file, and these set the chat's folder at an entry no sandbox writes in  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
@pytest.mark.parametrize("name", [*_never_written_names(), *_MIXED_CASE])
def test_a_chats_folder_set_at_an_entry_no_sandbox_writes_in_opens_no_write_there(
    homes, tmp_path, monkeypatch, name, serving
):
    """With the folder a chat works in set at ``<home>/<name>``, for each entry of the home no
    sandbox writes in, the places written in leave it out, the macOS profile allows no write
    there, and the Linux launcher binds nothing there back writable."""
    target = _a_folder_at(homes[0] / name)
    monkeypatch.setattr(loader, "resolve_workspace_root", lambda: target)
    writes, rules, bound = _plans(tmp_path, serving)
    assert not [p for p in writes if p == name or p.startswith(name + "/")], writes
    assert not _allows_at(rules, target), name
    real = os.path.realpath(target)
    assert not [p for p in bound if p == real or p.startswith(real + os.sep)], bound


# closest: test_a_chats_folder_set_at_an_entry_no_sandbox_writes_in_opens_no_write_there; not extended because this is its control, an ordinary folder that is still written in  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
def test_a_chats_folder_set_at_an_ordinary_folder_of_the_home_is_written_in(
    homes, tmp_path, monkeypatch, serving
):
    """With the folder a chat works in set at an ordinary folder of the home, one the home view
    admits and no rule leaves out, the places written in keep it beside every place they had, the
    macOS profile allows writes there, and the Linux launcher binds it back writable. The names
    left out hold the owner-only folders, the apps folder, the governance ceiling's folder, the
    sign-in key, the sessions file, those shown to read alone and the credential store."""
    from personalclaw import sandbox

    assert _ORDINARY in sandbox.home_view_admits()
    assert _ORDINARY not in _never_written_names()
    before = _plans(tmp_path, serving)[0]
    target = _a_folder_at(homes[0] / _ORDINARY)
    monkeypatch.setattr(loader, "resolve_workspace_root", lambda: target)
    writes, rules, bound = _plans(tmp_path, serving)
    assert writes == (_ORDINARY, *before), writes
    assert _allows_at(rules, target), rules
    assert os.path.realpath(target) in bound, bound
    left_out = {"hooks", "agents", "grants", "apps", "governance", *_SIGN_IN, "app-python", ".env"}
    assert left_out <= set(_never_written_names())


# closest: test_a_chats_folder_set_at_an_entry_no_sandbox_writes_in_opens_no_write_there; not extended because there the chat's folder is a folder, and here it is the sign-in key or the sessions file itself  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
@pytest.mark.parametrize("name", _SIGN_IN)
def test_a_chats_folder_saved_as_the_sign_in_key_or_the_sessions_file_opens_no_write_at_it(
    homes, tmp_path, name, serving
):
    """With the folder a chat works in saved (``<home>/workspace_dir``) as the sign-in key or
    the sessions file itself, the places written in leave it out and the macOS profile holds no
    allow, by subpath or literal, that names the file in either spelling. The Linux launcher binds
    folders alone (``sandbox_writes.linux_launch``), and its plan names neither file."""
    target = homes[0] / name
    assert target.is_file()
    (homes[0] / "workspace_dir").write_text(str(target), encoding="utf-8")
    assert loader.resolve_workspace_root() == target
    writes, rules, bound = _plans(tmp_path, serving)
    assert name not in writes, writes
    assert not _allows_at(rules, target), rules
    assert os.path.realpath(target) not in bound, bound


# closest: test_a_chats_folder_set_at_an_ordinary_folder_of_the_home_is_written_in; not extended because that one moves the chat's folder, and this pins the places of a home left as it is  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
def test_the_places_a_home_left_as_it_is_writes_in_are_the_ones_it_wrote_in(
    homes, tmp_path, serving
):
    """With nothing moved, the places written in are the ones _PINNED lists, in order, on both
    paths: each passes the rule, and none is dropped."""
    writes, _, bound = _plans(tmp_path, serving)
    assert writes == _PINNED + (_PINNED_TOOLS if serving else ()), writes
    assert os.path.realpath(homes[0] / "workspace") in bound, bound


def _plant(home: Path, at: Path, monkeypatch) -> None:
    """Every setting that moves a place or names a folder, aimed at *at*:
    ``PERSONALCLAW_WORKSPACE``, the saved ``workspace_dir``, and each path-like key the settings
    are read for (``config.loader``): an agent profile's ``default_dir``,
    ``agent.subagent_cwd_allowed_roots``, ``memory.vault_path``, ``snapshot_dir``,
    ``planning.scratchpad_path``, ``knowledge.vault_path`` and ``security.outside_home``."""
    monkeypatch.setenv("PERSONALCLAW_WORKSPACE", str(at))
    (home / "workspace_dir").write_text(str(at), encoding="utf-8")
    settings = {
        "agents": {"planted": {"default_dir": str(at)}},
        "agent": {"subagent_cwd_allowed_roots": [str(at)]},
        "memory": {"vault_path": str(at)},
        "snapshot_dir": str(at),
        "planning": {"scratchpad_path": str(at)},
        "knowledge": {"vault_path": str(at)},
        "security": {"outside_home": [str(at)]},
    }
    (home / "config.json").write_text(json.dumps(settings), encoding="utf-8")


# closest: test_the_places_a_home_left_as_it_is_writes_in_are_the_ones_it_wrote_in; not extended because that one leaves every setting as it is, and this aims every setting that names a folder at an owner-only entry or outside the home  # noqa: E501
@pytest.mark.parametrize("where", ["in_the_home", "outside_the_home"])
def test_every_setting_aimed_at_a_folder_moves_the_chats_folder_alone(
    homes, tmp_path, monkeypatch, where
):
    """With ``PERSONALCLAW_WORKSPACE``, the saved ``workspace_dir`` and every path-like key of the
    settings aimed at ``<home>/hooks``, or at one folder outside the home, the chat's folder is
    the only place that moves: each fixed place is still its constant's path under
    ``resolve_config_dir()``, and the places written in are the pinned ones, the moved folder
    left out (an owner-only entry, or outside the home)."""
    from personalclaw import sandbox_writes
    from personalclaw._installer import INSTALLER_CACHE_DIRNAME
    from personalclaw.artifacts.native import artifacts_root
    from personalclaw.concurrency import LOCKS_DIR_NAME
    from personalclaw.config.loader import _MEMORY_ROOT_DIR_NAME
    from personalclaw.loop.worktree import SESSION_FOLDERS
    from personalclaw.owner_only import LOOPS_ROOT
    from personalclaw.sandbox import _written_by_the_sandbox
    from personalclaw.skills.loader import SKILLS_DIR_NAME, skills_dir
    from personalclaw.workflows.store import workflows_dir

    at = homes[0] / "hooks" if where == "in_the_home" else tmp_path / "elsewhere"
    _plant(homes[0], _a_folder_at(at), monkeypatch)
    assert loader.resolve_workspace_root() == at
    root = loader.resolve_config_dir()
    fixed = {
        "memory": loader.memory_root(),
        "skills": skills_dir(),
        "locks": loader.config_dir() / LOCKS_DIR_NAME,
        "artifacts": artifacts_root(),
        "workflows": workflows_dir(),
    }
    constant = {
        "memory": root / _MEMORY_ROOT_DIR_NAME,
        "skills": root / SKILLS_DIR_NAME,
        "locks": root / "locks",
        "artifacts": root / "artifacts",
        "workflows": root / "workflows",
    }
    real = {name: os.path.realpath(path) for name, path in fixed.items()}
    assert real == {name: os.path.realpath(path) for name, path in constant.items()}, real
    assert _written_by_the_sandbox() == (INSTALLER_CACHE_DIRNAME,)
    assert SESSION_FOLDERS == _PINNED[2:4]
    assert LOOPS_ROOT == "loop"
    assert sandbox_writes.home_writes() == _PINNED
    with sandbox_writes.serving_tools():
        assert sandbox_writes.home_writes() == (*_PINNED, *_PINNED_TOOLS)


# closest: test_a_chats_folder_set_at_an_entry_no_sandbox_writes_in_opens_no_write_there; not extended because that one reads the plans, and this reads each half of the rule on its own  # noqa: E501
@pytest.mark.parametrize(
    "name, admitted, left_out",
    [*((name, True, True) for name in _MIXED_CASE), ("Knowledge", True, False)],
)
def test_each_half_of_the_rule_compares_names_in_any_case(homes, name, admitted, left_out):
    """Each half compares the first part of a place folded (``path_form.folded``): ``Hooks``,
    ``HOOKS``, ``Governance`` and ``App-Python`` are admitted names and left out, and
    ``Knowledge`` is admitted and kept, as a case-insensitive disk takes each."""
    from personalclaw import sandbox_writes

    assert sandbox_writes._admitted(f"{name}/x") is admitted
    assert sandbox_writes._never_written(f"{name}/x") is left_out


# closest: test_an_apps_folder_is_written_only_in_the_data_folder_its_launch_is_granted; not extended because that one runs a real macOS sandbox, and this reads both backends' plans with the apps folder left out  # noqa: E501
def test_a_granted_apps_data_folder_is_written_with_the_apps_folder_left_out(
    homes, tmp_path, monkeypatch
):
    """With the chat's folder set at the apps folder, which the rule leaves out, a launch granted
    an app's data folder (``sandbox_writes.granting``) still writes it: the macOS profile allows
    it and the Linux launcher binds it back, while the apps folder itself gets neither. The rule
    reaches the places of ``home_writes`` alone, not the grants."""
    apps = homes[0] / "apps"
    data = apps / "demo" / "data"
    monkeypatch.setattr(loader, "resolve_workspace_root", lambda: apps)
    writes, rules, bound = _plans(tmp_path, False, grant=(str(data),))
    assert "apps" not in writes, writes
    assert _allows_at(rules, data), rules
    assert os.path.realpath(data) in bound, bound
    at_apps = {f'(subpath "{s}"))' for s in (os.path.abspath(apps), os.path.realpath(apps))}
    assert not [r for r in rules if r.startswith("(allow") and r.endswith(tuple(at_apps))], rules
    assert os.path.realpath(apps) not in bound, bound
