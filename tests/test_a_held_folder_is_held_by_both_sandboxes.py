"""The folder that says who may sign in to this computer is held by the sandbox on both systems.

The screen reads what a command names (``owner_only``); the sandbox holds what the command then
does. On macOS the profile refuses every write under the folder by the operations it refuses in
PersonalClaw's own home (``sandbox_writes.WRITE_OPS``), in any case of its letters, since the disk
opens a name in any. On Linux the launcher binds a folder that is there onto itself read-only, as it
does the memory folders. One that is not there is left to the screen: a name that is missing cannot
be bound.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import pytest
from test_the_home_fence_holds_its_names import (  # noqa: F401
    _LEVELS,
    _MS_BIND,
    _MS_RDONLY,
    _MS_REC,
    _MS_REMOUNT,
    _launch_under_a_recording_kernel,
    _sandboxed,
    homes,
    linux_only,
)

from personalclaw import sandbox, sandbox_writes
from personalclaw.owner_only import SSH_FOLDER

pytestmark = [pytest.mark.security, pytest.mark.quick]


def _outside_tmp() -> str | None:
    """A temporary place that is not in ``/tmp``: the system's other one."""
    shared = os.path.realpath("/tmp") + os.sep
    real = os.path.realpath("/var/tmp")
    if os.path.isdir(real) and os.access(real, os.W_OK) and not f"{real}/".startswith(shared):
        return real
    return None


@pytest.fixture
def tmp_path(request, tmp_path):
    """The test's own folder. For the case the real kernel answers it is made outside ``/tmp``, and
    taken away after: the sandbox gives a command a ``/tmp`` of its own, so what it changes in a
    home there never reaches the real one, whether the folder is held or not."""
    if request.node.originalname != "test_linux_the_kernel_refuses_every_change_there":
        yield tmp_path
        return
    place = _outside_tmp()
    if place is None:
        pytest.fail("no temporary folder outside /tmp to make the home in", pytrace=False)
    with tempfile.TemporaryDirectory(prefix="held-folder-", dir=place) as own:
        yield Path(own)


@pytest.fixture
def person(homes, monkeypatch) -> Path:  # noqa: F811
    """The home folder of the made-up person whose homes *homes* are, by every way it is asked."""
    user = homes[0].parent
    monkeypatch.setenv("HOME", str(user))
    return user


def _operations(rule: str) -> set[str]:
    """The operations a profile's rule refuses, named before what it refuses them of."""
    return set(rule.removeprefix("(deny ").split(" (", 1)[0].split())


def _names(rule: str, path: str) -> bool:
    """Whether a profile's rule names *path*, spelled exactly so: by the path, by a folder over it,
    or by a pattern."""
    if literal := re.search(r'\(literal "([^"]+)"\)', rule):
        return literal[1] == path
    if folder := re.search(r'\(subpath "([^"]+)"\)', rule):
        return path == folder[1] or path.startswith(folder[1] + os.sep)
    pattern = re.search(r'\(regex #"(.+)"\)\)$', rule)
    return bool(pattern and re.search(pattern[1], path))


# closest: test_each_fence_holds_every_entry_the_security_log_declares (test_the_home_fence_holds_its_names.py); not extended because that one reads PersonalClaw's own homes, and this one a folder of the person's  # noqa: E501
@pytest.mark.parametrize("level", _LEVELS)
def test_the_macos_profile_refuses_every_write_there_in_any_case(person, level) -> None:
    """🔴 Red before: the rule named one operation of the three, and the folder in one case."""
    (person / SSH_FOLDER).mkdir()
    profile = sandbox._build_seatbelt_profile(level).splitlines()
    denies = [line for line in profile if line.startswith("(deny file-")]
    wanted = set(sandbox_writes.WRITE_OPS.split())
    for at in dict.fromkeys((str(person), os.path.realpath(person))):
        for name in (SSH_FOLDER, SSH_FOLDER.upper()):
            for path in (f"{at}/{name}", f"{at}/{name}/config"):
                refused = {op for rule in denies if _names(rule, path) for op in _operations(rule)}
                assert wanted <= refused, (path, refused)
        beside = f"{at}/{SSH_FOLDER}-notes"
        assert not [rule for rule in denies if _names(rule, beside)], "a folder beside it is held"


# closest: test_the_linux_launcher_hides_each_key_and_binds_no_log_back (test_the_home_fence_holds_its_names.py); not extended because that one reads PersonalClaw's own homes, and this one a folder of the person's  # noqa: E501
@pytest.mark.parametrize("level", _LEVELS)
def test_the_linux_launcher_binds_it_read_only_where_it_is(person, tmp_path, level) -> None:
    """🔴 Red before: nothing was bound at it but, at ``strict``, the empty folder that hides it.
    With no folder there, the launch runs, binds nothing there and makes none."""
    folder = person / SSH_FOLDER
    real = os.path.realpath(folder)
    run, mounts, _runtime = _launch_under_a_recording_kernel(tmp_path, level, fail=[])
    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    assert [m for m in mounts if m[1] == real] == [] and not folder.exists()

    folder.mkdir()
    run, mounts, _runtime = _launch_under_a_recording_kernel(tmp_path, level, fail=[])
    assert run.returncode == 0 and run.stdout.strip() == "ran", run
    assert [real, real, _MS_BIND | _MS_REC] in mounts, mounts
    source, _target, flags = [m for m in mounts if m[1] == real][-1]
    assert source is None and flags & _MS_REMOUNT and flags & _MS_RDONLY, mounts


# closest: test_the_linux_launcher_binds_it_read_only_where_it_is; not extended because there the kernel is stood in for, and here it answers  # noqa: E501
@linux_only
@pytest.mark.parametrize("level", _LEVELS)
def test_linux_the_kernel_refuses_every_change_there(person, level) -> None:
    """🔴 Red before, but at ``strict``, where an empty folder hides it: nothing but the screen,
    which this command never meets, held the folder. The home is not in ``/tmp``
    (:func:`tmp_path`), where a change would never reach it. Reading stays as it was."""
    folder = person / SSH_FOLDER
    folder.mkdir(mode=0o700)
    kept = folder / "config"
    kept.write_text("# kept\n")
    if level != "strict":
        seen = _sandboxed(level, f'cat "{kept}"')
        assert seen.stdout == "# kept\n", (level, seen.stderr)
    for change in (
        f'echo more >> "{kept}"',
        f'echo new > "{folder}/new"',
        f'rm -f "{kept}"',
        f'mv "{folder}" "{folder}-aside"',
    ):
        _sandboxed(level, change)
        assert [p.name for p in folder.iterdir()] == ["config"], (level, change)
        assert kept.read_text() == "# kept\n", (level, change)
    notes = person / "notes.txt"
    beside = _sandboxed(level, f'echo x > "{notes}"')
    assert beside.returncode == 0, beside.stderr
    assert notes.is_file() and notes.read_text() == "x\n", "the write never reached the home"
