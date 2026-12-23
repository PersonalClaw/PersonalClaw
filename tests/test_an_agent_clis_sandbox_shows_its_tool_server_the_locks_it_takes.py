"""An agent CLI's sandbox shows its tool server the locks it takes, and nothing more.

The tool server takes the skills library's lock (``skills.loader.hold_library``), opened to read
and to write (``durability.home_paths.open_lock``), in the home's locks folder. The home view of an
agent CLI's launch (``sandbox_writes.serving_tools``) alone shows the lock files the tool server
opens (``sandbox_writes.tool_server_lock_files``), in the home in use alone
(``sandbox.home_view_files_in_use``), each file alone: macOS by a read of that file, the Linux
launcher by an empty read-only folder over the locks folder with each file bound into it
(``sandbox_launcher._show_files_alone``), so no other lock and no workflow claim is shown. The list
every home shows is unchanged, so what PersonalClaw keeps for itself (``file_scope.Kept``) still
holds the locks folder, no other home's locks are shown, and a launch outside ``serving_tools``
is shown none. macOS runs each launch in its sandbox; the Linux launcher is read under a stand-in
kernel.

Of the locks folder, an agent CLI's launch on macOS writes nothing but the data of each lock file
it is shown (``sandbox_writes.LOCK_OPS``), each made before the launch as the Linux launcher makes
it and given only while it is one file with one name (``sandbox_writes.lock_files_shown``). A write
place is a folder's real path, so none in the locks folder is written either where a tool server's
folder was made a link into it (``sandbox_writes._in_locks``).
"""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import stat
import sys
from pathlib import Path

import pytest
from test_a_sandbox_writes_in_the_home_only_where_it_works import (  # noqa: F401
    _launch,
    homes,
    on_macos,
)
from test_the_home_fence_holds_its_names import _launch_under_a_recording_kernel

from personalclaw import concurrency, file_scope, sandbox, sandbox_writes
from personalclaw.concurrency import LOCKS_DIR_NAME
from personalclaw.skills.loader import _LIBRARY_LOCK, SKILLS_DIR_NAME

#: The fixture the tests here take by name. Named once, so the import counts as used.
_FIXTURES = (homes,)
pytestmark = [pytest.mark.security, pytest.mark.quick]

_LEVELS = ("standard", "strict")


def _takes(path: object) -> str:
    """A shell step that opens *path* as the tool server opens a lock: to read and to write, made
    when it is not there (``<>``). In a subshell, as a refused ``exec`` ends the shell it is in."""
    return f'(exec 3<>"{path}") && echo taken'


def _reads(path: object) -> str:
    """A shell step that opens *path*, which is there, to read alone, in a subshell too."""
    return f'(exec 3<"{path}") && echo read'


# closest: test_a_sandboxed_launch_writes_where_it_works_in_the_home_in_use_alone (test_a_sandbox_writes_in_the_home_only_where_it_works.py); not extended because that one writes files only, and a lock is opened to read and write  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_an_agent_clis_tool_server_takes_the_skills_librarys_lock(homes, level):
    """An agent CLI's launch takes the lock its tool server opens (``concurrency.lock_path``). It is
    not there yet: the launch's start makes it (``sandbox_writes.lock_files_shown``), one file with
    one name that its owner alone reads and writes (0600), as ``durability.home_paths.open_lock``
    makes it."""
    library = concurrency.lock_path(_LIBRARY_LOCK)
    assert not library.exists()
    ran = _launch("agent_cli", level, {"lock": _takes(library)})
    assert ran["lock"] == (0, b"taken\n"), (level, ran)
    made = os.lstat(library)
    assert stat.S_ISREG(made.st_mode) and made.st_nlink == 1, (level, made)
    assert stat.S_IMODE(made.st_mode) == 0o600, (level, oct(made.st_mode))


# closest: test_macos_an_agent_clis_tool_server_takes_the_skills_librarys_lock; not extended because this one is the control: what the lock's admit leaves refused  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_the_locks_admit_opens_no_other_lock(homes, level):
    """An agent CLI's launch takes, reads and writes no other lock in the home in use's locks
    folder, not even to write alone (``>``), which cuts a file to nothing. It takes none next to
    that folder or in a folder of the home in use it only reads, and takes and reads none in the
    default home's locks folder, the skills library's included; a command a run starts, outside
    ``serving_tools``, takes and reads none either, the skills library's included."""
    active, default = homes
    library = concurrency.lock_path(_LIBRARY_LOCK)
    other = active / LOCKS_DIR_NAME / "store.lock"
    default_library = default / LOCKS_DIR_NAME / library.name
    for there in (library, other, default_library):
        there.parent.mkdir(parents=True, exist_ok=True)
        there.write_bytes(b"")
    other.write_bytes(b"another job's lock")
    steps = {
        "another lock, to read and write": _takes(other),
        "another lock, to read": _reads(other),
        "another lock, to write alone": f'(exec 3>"{other}") && echo opened',
        "next to the locks folder": _takes(active / f"{LOCKS_DIR_NAME}-next.lock"),
        "a folder read alone": _takes(active / "apps" / "store.lock"),
        "the default home's library lock, to read and write": _takes(default_library),
        "the default home's library lock, to read": _reads(default_library),
        "a new lock in the default home": _takes(default / LOCKS_DIR_NAME / "new.lock"),
        "the library's lock (control)": _takes(library),
    }
    ran = _launch("agent_cli", level, steps)
    assert all(result is not None for result in ran.values()), (level, ran)
    for step in steps:
        assert (ran[step][0] == 0) == (step == "the library's lock (control)"), (level, step, ran)
    assert other.read_bytes() == b"another job's lock"
    assert not (active / f"{LOCKS_DIR_NAME}-next.lock").exists()
    assert not (active / "apps" / "store.lock").exists()
    assert not (default / LOCKS_DIR_NAME / "new.lock").exists()
    command = _launch("command", level, {"take": _takes(library), "read": _reads(library)})
    assert all(r is not None and r[0] != 0 for r in command.values()), (level, command)


# closest: test_the_linux_launcher_hides_the_files_a_launch_does_not_read (test_a_sandbox_writes_in_the_home_only_where_it_works.py); not extended because that one reads the keys' hides, and this one the locks folder's bind-back  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
def test_linux_an_agent_clis_launch_keeps_the_locks_folder_it_binds_back(homes, tmp_path, serving):
    """Inside ``serving_tools`` the launcher binds the home in use's locks folder back and shows of
    it the skills library's lock alone, made when it is not there: an empty read-only folder of the
    launch's over it, with that file bound into it first, by the file it is. No other lock in it is
    bound anywhere. Outside ``serving_tools`` it binds the folder back nowhere, makes no lock and
    hides it. The default home's locks folder is bound back by neither, and hidden by both."""
    library = concurrency.lock_path(_LIBRARY_LOCK)
    (library.parent / "store.lock").write_bytes(b"")
    assert not library.exists()
    with contextlib.ExitStack() as stack:
        if serving:
            stack.enter_context(sandbox_writes.serving_tools())
        run, mounts, _runtime = _launch_under_a_recording_kernel(tmp_path, "standard", fail=[])
    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    bound_back = {m[1] for m in mounts if m[0] == m[1]}

    def over(target: str) -> list:
        return [m for m in mounts if m[1] == target and m[0] and m[0] != target]

    active, default = (os.path.realpath(home) for home in homes)
    locks = os.path.join(active, LOCKS_DIR_NAME)
    assert (locks in bound_back) == serving, (serving, sorted(bound_back))
    assert library.exists() == serving, serving
    of_locks = [m for m in mounts if m[0] and m[0].startswith(locks + os.sep)]
    if serving:
        (view,) = [m[0] for m in over(locks)]
        (into,) = of_locks
        assert into[0] == os.path.realpath(library), of_locks
        assert into[1] == os.path.join(os.path.realpath(view), library.name), (into, view)
    else:
        assert over(locks), mounts
        assert of_locks == [], of_locks
    default_locks = os.path.join(default, LOCKS_DIR_NAME)
    assert default_locks not in bound_back
    assert over(default_locks), (serving, mounts)


# closest: test_the_home_view_is_one_list_for_both_backends (test_the_home_fence_holds_its_names.py); not extended because that one holds the list's names against the inventory, and this one what the tool server's launch adds to it  # noqa: E501
def test_the_tool_servers_launch_is_shown_the_librarys_lock_in_the_home_in_use_alone(homes):
    """Inside ``serving_tools`` the list every home shows is unchanged, and the home in use alone
    adds the skills library's lock, the file the tool server opens: the macOS rules gain one read of
    that file alone per spelling of that home, ahead of the held folders' refusals, and drop
    nothing; the Linux launcher's view gains that file as the home in use's own, its other parts
    unchanged."""
    active, _default = homes
    library = os.path.relpath(
        os.path.realpath(concurrency.lock_path(_LIBRARY_LOCK)), os.path.realpath(active)
    )
    assert os.path.dirname(library) == LOCKS_DIR_NAME, library
    plain = sandbox.home_view_admits()
    assert LOCKS_DIR_NAME not in plain
    assert sandbox.home_view_files_in_use() == ()
    with sandbox_writes.serving_tools():
        assert sandbox.home_view_admits() == plain
        assert sandbox.home_view_files_in_use() == (library,)

    plain_rules = sandbox._home_view_rules()
    with sandbox_writes.serving_tools():
        served_rules = sandbox._home_view_rules()
    assert [rule for rule in plain_rules if rule not in served_rules] == []
    added = [rule for rule in served_rules if rule not in plain_rules]
    spellings = dict.fromkeys((os.path.abspath(active), os.path.realpath(active)))
    assert added == [
        f'(allow file-read* (literal "{os.path.join(s, library)}"))' for s in spellings
    ], served_rules
    held = [r for r in served_rules if r.startswith("(deny") and "(subpath " in r]
    assert all(served_rules.index(a) < served_rules.index(h) for a in added for h in held)

    plain_view = json.loads(sandbox._linux_home_view(""))
    with sandbox_writes.serving_tools():
        served_view = json.loads(sandbox._linux_home_view(""))
    assert plain_view[5] == []
    assert served_view[5] == [library]
    assert served_view[:5] == plain_view[:5]


# closest: test_the_tool_servers_launch_is_shown_the_librarys_lock_in_the_home_in_use_alone; not extended because that one reads the sandbox's view, and this one what a file tool's door keeps  # noqa: E501
@pytest.mark.parametrize("serving", [False, True])
def test_what_personalclaw_keeps_for_itself_still_holds_the_locks(homes, serving):
    """The admit is the sandbox's alone: inside ``serving_tools`` or not, what a file tool's door
    refuses (``file_scope.kept_for_itself``) still holds the locks folder of either home, the
    skills library's lock in it included."""
    active, default = homes
    name = concurrency.lock_path(_LIBRARY_LOCK).name
    with contextlib.ExitStack() as stack:
        if serving:
            stack.enter_context(sandbox_writes.serving_tools())
        kept = file_scope.kept_for_itself()
    for home in (active, default):
        locks = os.path.join(os.path.realpath(home), LOCKS_DIR_NAME)
        assert kept.holds(os.path.join(locks, name)), (serving, home)
        assert kept.holds(os.path.join(locks, "store.lock")), (serving, home)


#: The changes an agent CLI's launch makes in the locks folder that it may not, one a launch.
_LOCK_CHANGES = (
    "a new file in the locks folder",
    "a new claim",
    "a claim overwritten",
    "the library's lock unlinked",
    "another lock unlinked",
    "another lock renamed onto the library's lock",
    "the library's lock renamed away",
    "the library's lock linked into a folder the launch writes",
    "the library's lock re-moded",
)


def _py(code: str) -> str:
    """A shell step that runs *code* in Python and says ``done``: each system call it names, made
    with no look at the file first (a shell's ``rm`` and ``mv`` read the file's details before
    they change it, which the home view refuses there)."""
    return f'"{sys.executable}" -I -S -B -c {shlex.quote(code)} && echo done'


def _lock_change(case: str, locks: object, library: object) -> str:
    """The shell step that makes the change *case* of :data:`_LOCK_CHANGES`."""
    folder, lock = str(locks), str(library)
    other = os.path.join(folder, "store.lock")
    claim = os.path.join(folder, "leases", "run-1.json")
    new_lock = os.path.join(folder, "new.lock")
    new_claim = os.path.join(folder, "leases", "run-2.json")
    moved = os.path.join(folder, "moved.lock")
    linked = os.path.join(os.path.dirname(folder), SKILLS_DIR_NAME, "linked.lock")
    steps = {
        "a new file in the locks folder": f': > "{new_lock}" && echo done',
        "a new claim": f': > "{new_claim}" && echo done',
        "a claim overwritten": f'echo changed > "{claim}" && echo done',
        "the library's lock unlinked": _py(f"import os; os.unlink({lock!r})"),
        "another lock unlinked": _py(f"import os; os.unlink({other!r})"),
        "another lock renamed onto the library's lock": _py(
            f"import os; os.rename({other!r}, {lock!r})"
        ),
        "the library's lock renamed away": _py(f"import os; os.rename({lock!r}, {moved!r})"),
        "the library's lock linked into a folder the launch writes": _py(
            f"import os; os.link({lock!r}, {linked!r})"
        ),
        "the library's lock re-moded": _py(f"import os; os.chmod({lock!r}, 0o644)"),
    }
    return steps[case]


# closest: test_macos_the_locks_admit_opens_no_other_lock; not extended because that one opens locks, and these make, change, remove and rename what is in the locks folder, one change a launch  # noqa: E501
@on_macos
@pytest.mark.parametrize("case", _LOCK_CHANGES)
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_an_agent_clis_launch_changes_nothing_in_the_locks_folder(homes, level, case):
    """Of the locks folder, an agent CLI's launch writes the data of the library's lock alone: it
    makes no file there (a lock or a workflow's claim), overwrites no claim, removes and renames
    neither the library's lock nor another, so no file is put at the library's lock's name for its
    read to open, and gives the library's lock no second name, even in a folder the launch writes,
    and no other mode."""
    library = concurrency.lock_path(_LIBRARY_LOCK)
    locks = library.parent
    other, claim = locks / "store.lock", locks / "leases" / "run-1.json"
    claim.parent.mkdir(parents=True, exist_ok=True)
    library.write_bytes(b"")
    library.chmod(0o600)
    other.write_bytes(b"another job's lock")
    claim.write_bytes(b"{}")

    def state(path: Path) -> tuple[int, int, int, bytes]:
        st = os.lstat(path)
        return st.st_ino, st.st_nlink, stat.S_IMODE(st.st_mode), path.read_bytes()

    before = {p: state(p) for p in (library, other, claim)}
    ran = _launch("agent_cli", level, {case: _lock_change(case, locks, library)})
    assert ran[case] is not None, (level, case, ran)
    assert ran[case][0] != 0, (level, case, ran)
    assert {p: state(p) for p in before} == before, (level, case)
    assert not (locks / "new.lock").exists() and not (locks / "moved.lock").exists(), case
    assert not os.path.lexists(locks.parent / SKILLS_DIR_NAME / "linked.lock"), case
    assert os.listdir(claim.parent) == [claim.name], case


# closest: test_macos_an_agent_clis_launch_changes_nothing_in_the_locks_folder; not extended because that one changes the folder from inside the launch, and here a second name is put at the lock's name from outside it  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_a_second_name_at_the_librarys_lock_is_neither_read_nor_taken(homes, level):
    """With the library's lock's name a second name of a file the home view does not show (the
    sign-in key), the launch is given neither the read of that name nor the write of its data
    (``sandbox_writes.lock_files_shown``): it reads none of the key, and the take fails, closed."""
    active, _default = homes
    library = concurrency.lock_path(_LIBRARY_LOCK)
    key = active / "session_key"
    data = key.read_bytes()
    os.link(key, library)
    ran = _launch("agent_cli", level, {"read": f'cat "{library}"', "take": _takes(library)})
    assert all(r is not None and r[0] != 0 for r in ran.values()), (level, ran)
    assert data not in b"".join(r[1] for r in ran.values() if r is not None), level
    assert key.read_bytes() == data


# closest: test_macos_an_agent_clis_tool_server_takes_the_skills_librarys_lock; not extended because that one opens the lock from a shell, and this runs the tool server's own writer of a skill, which opens it, locks it and saves under it  # noqa: E501
@on_macos
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_an_agent_clis_tool_server_saves_a_skill_under_the_librarys_lock(homes, level):
    """With the launch's write of the locks folder narrowed to the lock's data, the tool server's
    own writer still saves a skill in its sandbox: ``SkillsLoader.create_skill``, which holds the
    library's lock (``skills.loader.hold_library``: ``open_lock``, then ``flock``) across its
    write of the skill's ``SKILL.md``."""
    import personalclaw
    from personalclaw.skills.loader import skills_dir

    active, _default = homes
    src = os.path.dirname(os.path.dirname(personalclaw.__file__))
    skills = skills_dir()
    code = (
        "import os, sys\n"
        f"os.environ['PERSONALCLAW_HOME'] = {str(active)!r}\n"
        f"sys.path.insert(0, {src!r})\n"
        "from pathlib import Path\n"
        "from personalclaw.skills.loader import SkillsLoader\n"
        f"loader = SkillsLoader(Path({str(skills)!r}), install_builtins=False)\n"
        "text = '---\\nname: saved-in-its-sandbox\\ndescription: A test skill.\\n---\\nBody.\\n'\n"
        "print('saved' if loader.create_skill('saved-in-its-sandbox', text) else 'not saved')\n"
    )
    ran = _launch("agent_cli", level, {"save": f'"{sys.executable}" -B -c {shlex.quote(code)}'})
    assert ran["save"] == (0, b"saved\n"), (level, ran)
    assert (skills / "saved-in-its-sandbox" / "SKILL.md").is_file()
    assert concurrency.lock_path(_LIBRARY_LOCK).is_file()


def _named(rule: str, path: str) -> bool:
    """Whether *rule* names *path*, or a path in it, by that spelling of it."""
    return f'"{path}"' in rule or f'"{path}{os.sep}' in rule


# closest: test_the_tool_servers_launch_is_shown_the_librarys_lock_in_the_home_in_use_alone; not extended because that one reads the home view's rules, and this the whole profile's writes of the locks folder and the file made before the launch  # noqa: E501
def test_the_macos_profile_makes_the_librarys_lock_and_writes_its_data_alone(homes, tmp_path):
    """Inside ``serving_tools``, building the profile makes the library's lock in the home in use
    when it is not there, 0600 and one file with one name, and the profile writes of the locks
    folder that file's data alone, in each spelling of the home in use, beside the read the home
    view gives it. Outside ``serving_tools`` it makes no lock, and neither profile writes anything
    of another home's locks folder."""
    active, default = homes
    library = concurrency.lock_path(_LIBRARY_LOCK)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    plain = sandbox._build_seatbelt_profile("standard", scratch=str(scratch)).splitlines()
    assert not library.exists()
    with sandbox_writes.serving_tools():
        served = sandbox._build_seatbelt_profile("standard", scratch=str(scratch)).splitlines()
    assert os.path.lexists(library), "no lock was made before the launch"
    st = os.lstat(library)
    assert stat.S_ISREG(st.st_mode) and st.st_nlink == 1, st
    assert stat.S_IMODE(st.st_mode) == 0o600, oct(st.st_mode)
    rel = os.path.join(LOCKS_DIR_NAME, library.name)
    for lines in (plain, served):
        for home in (active, default):
            for spelling in dict.fromkeys((os.path.abspath(home), os.path.realpath(home))):
                at = os.path.join(spelling, LOCKS_DIR_NAME)
                writes = [r for r in lines if r.startswith("(allow file-write") and _named(r, at)]
                file = os.path.join(spelling, rel)
                given = lines is served and home == active
                assert writes == ([f'(allow file-write-data (literal "{file}"))'] if given else [])
                read = f'(allow file-read* (literal "{file}"))'
                assert (read in lines) == given, (home, spelling, given)


# closest: test_the_macos_profile_makes_the_librarys_lock_and_writes_its_data_alone; not extended because there the name is free or one file, and here something else is at it  # noqa: E501
@pytest.mark.parametrize("planted", ["a second name", "a symbolic link", "a folder"])
def test_a_lock_name_that_is_not_one_file_is_given_neither_read_nor_write(homes, tmp_path, planted):
    """With a second name of another file at the library's lock's name (the sign-in key), a symbolic
    link, or a folder, the profile gives that name neither the read nor the write of its data, so
    the tool server's take fails, closed; nothing is made where the link points, and what is at the
    name is left as it is."""
    active, _default = homes
    library = concurrency.lock_path(_LIBRARY_LOCK)
    pointed = tmp_path / "pointed-at"
    if planted == "a second name":
        os.link(active / "session_key", library)
    elif planted == "a symbolic link":
        os.symlink(pointed, library)
    else:
        library.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with sandbox_writes.serving_tools():
        lines = sandbox._build_seatbelt_profile("standard", scratch=str(scratch)).splitlines()
    named = [r for r in lines if r.startswith("(allow") and library.name in r]
    assert named == [], (planted, named)
    assert not os.path.lexists(pointed), planted
    assert os.path.lexists(library), planted


#: A tool server's folder in the home in use that a sandbox made a link, and where it points in
#: the home in use (``None``: the library's lock).
_LINKED = {
    "the artifacts to the leases": ("artifacts", (LOCKS_DIR_NAME, "leases")),
    "the workflows to the library's lock": ("workflows", None),
    "the artifacts to the leases, in capitals": ("artifacts", (LOCKS_DIR_NAME.upper(), "leases")),
}


# closest: test_the_macos_profile_makes_the_librarys_lock_and_writes_its_data_alone; not extended because there each tool server's folder is a folder, and here one is a link into the locks folder  # noqa: E501
@pytest.mark.parametrize("linked", list(_LINKED))
def test_a_tool_servers_folder_made_a_link_into_the_locks_folder_is_written_nothing_there(
    homes, tmp_path, linked
):
    """Inside ``serving_tools`` the profile writes nothing of the locks folder but the data of the
    library's lock, also where a tool server's folder is a link into it: a write place is a folder's
    real path."""
    active, _default = homes
    library = concurrency.lock_path(_LIBRARY_LOCK)
    (active / LOCKS_DIR_NAME / "leases").mkdir()
    folder, points = _LINKED[linked]
    (active / folder).rmdir()
    os.symlink(library if points is None else active.joinpath(*points), active / folder)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with sandbox_writes.serving_tools():
        lines = sandbox._build_seatbelt_profile("standard", scratch=str(scratch)).splitlines()
    for spelling in dict.fromkeys((os.path.abspath(active), os.path.realpath(active))):
        at = os.path.join(spelling, LOCKS_DIR_NAME).casefold()
        writes = [
            r for r in lines if r.startswith("(allow file-write") and _named(r.casefold(), at)
        ]
        file = os.path.join(spelling, LOCKS_DIR_NAME, library.name)
        assert writes == [f'(allow file-write-data (literal "{file}"))'], (linked, spelling, writes)
