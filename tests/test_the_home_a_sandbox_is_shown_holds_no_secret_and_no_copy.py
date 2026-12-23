"""The home a sandbox is shown is one list (``sandbox.home_view_admits``), and it never holds a
secret, a credential, the security log, or a copy of the home's state or its text log.

Both backends show the names of one list and no other: macOS by a read deny over each home with
an allow back for each name, Linux by hiding each other name at launch. These tests hold the list
itself; ``test_the_home_fence_holds_its_names`` holds it in a real sandbox.
"""

from __future__ import annotations

import fnmatch
import os

import pytest

from personalclaw import sandbox
from personalclaw.durability.ignored import IGNORED
from personalclaw.durability.inventory import all_entries
from personalclaw.owner_only import AUDIT_NAMES, HOME_COPIES, INTERNAL_SECRET, LOCAL_SECRET
from personalclaw.path_form import folded
from personalclaw.security import OWN_SECRET_BASENAMES

pytestmark = [pytest.mark.security, pytest.mark.quick]


def _matches(name: str, patterns) -> bool:
    return any(fnmatch.fnmatchcase(folded(name), folded(p)) for p in patterns)


#: Names each held pattern stands for, as a home has them.
_HELD_EXAMPLES = (
    ".local_secret",
    "sel_hmac.key",
    "telemetry_salt",
    "security_events.jsonl",
    "sel_archive",
    "security_events.20261201.bak.jsonl",
    "sel_spool",
    "snapshots",
    "pre-restore-20261201T000000",
    "shards",
    "outbox",
    "sync",
    "gateway.log",
    "gateway.log.1",
    "tmux-server",
    "tmux.sock",
    "sandbox-tmp",
    "installer-cache-host",
)


# closest: test_the_home_view_is_one_list_for_both_backends (test_the_home_fence_holds_its_names.py); not extended because that one holds the list in a real sandbox, and this one the list itself against each held name  # noqa: E501
def test_no_held_name_is_in_the_list_a_sandbox_is_shown():
    """🔴 Fails the build when a secret, a credential, a security-log name or a copy of the
    home's state or its text log lands in the list, whatever declares it."""
    admitted = sandbox.home_view_admits()
    secrets = {e.path.split("/", 1)[0] for e in all_entries() if e.secret or e.credential}
    held = [*(secrets - {INTERNAL_SECRET}), *(OWN_SECRET_BASENAMES - {INTERNAL_SECRET})]
    held += [*AUDIT_NAMES, *HOME_COPIES]
    assert [name for name in admitted if _matches(name, held)] == []
    assert [name for name in _HELD_EXAMPLES if _matches(name, admitted)] == []
    assert [name for name in _HELD_EXAMPLES if not _matches(name, sandbox.home_view_holds())] == []


# closest: test_no_held_name_is_in_the_list_a_sandbox_is_shown; not extended because that one leaves the internal credential out of what it holds, and this one shows it is the one secret admitted  # noqa: E501
def test_the_internal_credential_is_the_one_secret_shown():
    """``owner_only.INTERNAL_SECRET`` is shown, to read alone, and no other secret is: the local
    secret (``owner_only.LOCAL_SECRET``) is held with the rest."""
    admitted = set(sandbox.home_view_admits())
    assert {LOCAL_SECRET, INTERNAL_SECRET} <= OWN_SECRET_BASENAMES
    assert OWN_SECRET_BASENAMES & admitted == {INTERNAL_SECRET}
    shown = {e.path.split("/", 1)[0] for e in all_entries() if e.secret or e.credential}
    assert shown & admitted == {INTERNAL_SECRET}
    assert LOCAL_SECRET not in admitted
    assert _matches(LOCAL_SECRET, sandbox.home_view_holds())


# closest: test_no_held_name_is_in_the_list_a_sandbox_is_shown; not extended because that one matches names at the top of the home, and this one finds a secret declared deeper  # noqa: E501
def test_every_secret_the_inventory_holds_is_at_the_top_of_the_home():
    """A secret or credential entry is held by its name at the top of the home. One declared
    deeper would be shown with the folder it is in: this fails until that is decided."""
    nested = [e.path for e in all_entries() if (e.secret or e.credential) and "/" in e.path]
    assert nested == []


# closest: test_no_held_name_is_in_the_list_a_sandbox_is_shown; not extended because that one holds what the list leaves out, and this one each name it adds outside the inventory  # noqa: E501
def test_each_name_shown_by_name_is_its_owners_constant_and_held_by_nothing():
    """The names the inventory does not declare are each the constant its owner module names it
    by, a name at the top of a home, and none of them is held."""
    from personalclaw._installer import INSTALLER_CACHE_DIRNAME
    from personalclaw.apps.app_python import APP_PYTHON_DIRNAME
    from personalclaw.gateway_base import RUNTIME_FILE

    read_only = sandbox._named_for_the_sandbox()
    written = sandbox._written_by_the_sandbox()
    assert read_only == (RUNTIME_FILE, APP_PYTHON_DIRNAME)
    assert written == (INSTALLER_CACHE_DIRNAME,)
    for name in (*read_only, *written):
        assert name == os.path.basename(name) and name not in ("", ".", ".."), name
        assert not _matches(name, sandbox.home_view_holds()), name
        assert name in sandbox.home_view_admits(), name


# closest: test_no_held_name_is_in_the_list_a_sandbox_is_shown; not extended because that one reads the home view, and this one the inventory's names for the same copies  # noqa: E501
def test_each_copy_a_home_keeps_is_state_the_inventory_leaves_out():
    """``owner_only.HOME_COPIES`` names what ``durability.ignored`` leaves out of the state under
    the same names, so a rename on either side fails here."""
    assert [name for name in HOME_COPIES if not _matches(name, IGNORED)] == []


# closest: test_the_home_view_is_one_list_for_both_backends (test_the_home_fence_holds_its_names.py); not extended because that one runs each backend's sandbox, and this one reads the profile and launcher they are built from  # noqa: E501
def test_both_backends_show_the_one_list():
    """The macOS profile allows back exactly the list's names, under each spelling of each home,
    and holds the read-only ones, the installers' cache of the runs outside the sandbox and the
    tmux socket; the Linux launcher shows the same names, and the same read-only ones."""
    import json

    from personalclaw._installer import HOST_INSTALLER_CACHE_DIRNAME
    from personalclaw.owner_only import audit_homes
    from personalclaw.tmux_substrate import SOCKET_FILENAME, SOCKET_FOLDER, user_folder

    lines = sandbox._build_seatbelt_profile("strict").splitlines()
    admitted = set(sandbox.home_view_admits())
    launcher = sandbox._build_launcher_script("strict")
    prefix = "HOME_ADMITS, HOME_READ_ONLY, HELD_FOLDERS, SPOOL_NAME, SPOOL_LAUNCH, IN_USE_FILES = "
    (line,) = [line for line in launcher.splitlines() if line.startswith(prefix)]
    view = json.loads(line[len(prefix) :])
    linux_admits, linux_read_only, _folders, _spool, _launch, linux_in_use = view
    assert set(linux_admits) == admitted
    # Out of a tool server's launch the home in use shows nothing more than the list.
    assert linux_in_use == []
    assert linux_read_only == [*sandbox._named_for_the_sandbox(), INTERNAL_SECRET]
    for home in audit_homes():
        for spelling in {os.path.abspath(home), os.path.realpath(home)}:
            prefix = f'(allow file-read* file-link file-clone (subpath "{spelling}{os.sep}'
            shown = {line[len(prefix) : -3] for line in lines if line.startswith(prefix)}
            assert shown == admitted, spelling
            for name in (
                *sandbox._named_for_the_sandbox(),
                INTERNAL_SECRET,
                HOST_INSTALLER_CACHE_DIRNAME,
            ):
                target = os.path.join(spelling, name)
                assert f'(deny file-write* (subpath "{target}"))' in lines
            for socket in (
                os.path.join(spelling, SOCKET_FOLDER, SOCKET_FILENAME),
                os.path.join(spelling, SOCKET_FILENAME),
            ):
                literal = f'(path-literal "{socket}")'
                assert f"(deny network-outbound (remote unix-socket {literal}))" in lines
    folder = user_folder()
    for parent in {os.path.abspath(folder.parent), os.path.realpath(folder.parent)}:
        spelling = os.path.join(parent, folder.name)
        assert f'(deny network-outbound (remote unix-socket (subpath "{spelling}")))' in lines
