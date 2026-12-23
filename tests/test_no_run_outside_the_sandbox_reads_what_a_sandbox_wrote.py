"""No run outside the sandbox reads what a sandboxed run wrote in the home.

A sandbox is shown ``<home>/installer-cache`` to write in (``sandbox._written_by_the_sandbox``).
The pip, uv and npm runs outside it (a self-update, the start-up repair, a frontend rebuild, an
app's or an adapter's install), every Node CLI outside it and the code map's grammars keep their
caches in ``<home>/installer-cache-host`` (``_installer.HOST_INSTALLER_CACHE_DIRNAME``), which no
sandbox is shown or writes in. Each case plants a file in the sandbox's cache, then starts a real
child with one host run's settings that reads every file in that run's cache folder. The planted
red gives the host cache the sandbox's name back, and the same child reads the plant.
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from personalclaw import _installer, sandbox

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: What a sandboxed run leaves in each folder of its cache.
_PLANT = "planted by a sandboxed run"

#: Each cache a run outside the sandbox keeps: the folder of it a sandbox could plant in under
#: ``installer-cache``, the variable the run finds it by, and what makes the run's settings.
_CACHES = [
    pytest.param("npm", "npm_config_cache", "installer_env", id="npm-own-install"),
    pytest.param("npm", "npm_config_cache", "installer_cache_env", id="npm-app-install"),
    pytest.param("tmp", "TMPDIR", "installer_env", id="tmpdir-own-install"),
    pytest.param("tmp", "TMPDIR", "installer_cache_env", id="tmpdir-app-install"),
    pytest.param("node-compile-cache", "NODE_COMPILE_CACHE", "node_cli_env", id="compile-cache"),
    pytest.param(
        "tree-sitter-grammars", "TREE_SITTER_LANGUAGE_PACK_CACHE_DIR", "library_env", id="grammars"
    ),
]

#: A run's read of its cache: every file under the folder each variable it is given names.
_READER = (
    "import os, sys\n"
    "for var in sys.argv[1:]:\n"
    "    for top, _dirs, files in os.walk(os.environ[var]):\n"
    "        for name in files:\n"
    "            with open(os.path.join(top, name), errors='replace') as file:\n"
    "                print(var, file.read())\n"
)


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: root)
    monkeypatch.setattr("personalclaw.config.loader.resolve_config_dir", lambda env=None: root)
    return root


def _plant(home: Path, folder: str) -> None:
    planted = home / _installer.INSTALLER_CACHE_DIRNAME / folder
    planted.mkdir(parents=True, exist_ok=True)
    (planted / "planted.txt").write_text(f"{_PLANT} in {folder}\n", encoding="utf-8")


def _settings_of(maker: str) -> dict[str, str]:
    if maker == "library_env":
        from personalclaw.library_env import library_env

        return library_env()
    return getattr(_installer, maker)()


def _read_by_a_run_with(settings: dict[str, str], var: str, tmp_path: Path) -> str:
    """What a child started outside the sandbox with *settings* reads in its *var* folder."""
    done = subprocess.run(
        [sys.executable, "-I", "-c", _READER, var],
        env={"PATH": os.defpath, var: settings[var]},
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return done.stdout


# closest: test_what_the_installers_keep_is_in_the_home_where_the_inventory_ignores_it (test_installer_resolution.py); not extended because that one reads where the settings point, and this one what a run reads there after a sandbox planted a file  # noqa: E501
@pytest.mark.parametrize(("folder", "var", "maker"), _CACHES)
def test_a_run_outside_the_sandbox_reads_nothing_a_sandbox_planted(
    home, tmp_path, folder, var, maker
):
    """A file a sandboxed run left in its cache is not in the folder a run outside the sandbox
    keeps that cache in, and the run reads none of it."""
    _plant(home, folder)
    settings = _settings_of(maker)

    assert Path(settings[var]).is_relative_to(home / _installer.HOST_INSTALLER_CACHE_DIRNAME)
    assert _PLANT not in _read_by_a_run_with(settings, var, tmp_path)


# closest: test_a_run_outside_the_sandbox_reads_nothing_a_sandbox_planted; not extended because this planted red gives the host cache the sandbox's name back, which that one must never see  # noqa: E501
@pytest.mark.parametrize(("folder", "var", "maker"), _CACHES)
def test_planted_red_with_one_cache_for_both_the_same_run_reads_the_plant(
    home, tmp_path, monkeypatch, folder, var, maker
):
    """The planted red: with the runs outside the sandbox on the sandbox's cache, the same child
    reads each plant."""
    monkeypatch.setattr(
        _installer, "HOST_INSTALLER_CACHE_DIRNAME", _installer.INSTALLER_CACHE_DIRNAME
    )
    _plant(home, folder)

    assert f"{_PLANT} in {folder}" in _read_by_a_run_with(_settings_of(maker), var, tmp_path)


# closest: test_a_launch_makes_the_per_user_folder_on_linux_alone (test_no_sandbox_reaches_a_tmux_server.py); not extended because that one records the tmux folders made, and this one makes the host cache in a home  # noqa: E501
def test_a_launch_makes_the_host_cache_before_it_starts(home, tmp_path, monkeypatch):
    """Before a launch each home with no host cache gets one: a folder of this user's, 0700."""
    monkeypatch.setattr("personalclaw.owner_only.audit_homes", lambda: [str(home)])
    snapshots = str(tmp_path / "snapshots")
    monkeypatch.setattr("personalclaw.snapshot._default_snapshot_dir", lambda: snapshots)
    monkeypatch.setattr("personalclaw.tmux_substrate.make_socket_folder", lambda home=None: None)
    monkeypatch.setattr(sandbox, "_tmux_folders_to_hide", lambda: [])

    sandbox._make_the_held_folders()

    info = os.lstat(home / _installer.HOST_INSTALLER_CACHE_DIRNAME)
    assert stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
    assert stat.S_IMODE(info.st_mode) == 0o700


# closest: test_a_launch_makes_the_host_cache_before_it_starts; not extended because that one makes the folder, and this one finds a link where it goes  # noqa: E501
@pytest.mark.parametrize("maker", ["installer_cache_env", "installer_env", "node_cli_env"])
def test_a_host_cache_that_is_a_link_is_refused(home, maker):
    """A host cache that is a link, to the sandbox's cache or anywhere else, is refused, and
    nothing is made through it."""
    shared = home / _installer.INSTALLER_CACHE_DIRNAME
    shared.mkdir()
    (home / _installer.HOST_INSTALLER_CACHE_DIRNAME).symlink_to(shared)

    with pytest.raises(RuntimeError, match="is not a folder of this user's"):
        _settings_of(maker)
    assert list(shared.iterdir()) == []
