"""A ``TMPDIR`` the run is given is the temporary folder it uses, or the run stops before its first
test.

🔴 The defect. ``tempfile`` passes over a ``TMPDIR`` that names no folder, or one it can't write
in, without a word, and takes the next folder it can use: the machine's shared ``/tmp`` on macOS.
A local script removed the ``TMPDIR`` it had given a run before the next pytest started on it, and
that pytest left its hard-deadline files in ``/tmp``, beside every other process's.

``tests/conftest.py`` now ends the session as it is imported, in every process, when ``TMPDIR`` is
set and is not the folder ``tempfile`` resolved (``_the_tmpdir_the_run_names_is_the_temporary_
folder_it_uses``, its first statement): a module it imports makes a folder in the temporary folder
as it is imported. A nested run given a ``TMPDIR`` that was deleted, or one it can't write in,
stops with a usage error that names it, runs no test, and writes nothing to the folder
``tempfile`` fell back to.

Test list first: the closest existing test is
``tests/test_a_basetemp_the_run_names_is_a_tests_own.py``, which holds the other start-of-run
check of where the run's temporary files go. It is not extended because it holds whether the docker
and git guards take a named ``--basetemp`` as a test's own, a different decision from whether the
run's temporary folder is the one ``TMPDIR`` names. The check that a nested run's temporary folder
is the one its parent gave it extends
``tests/test_a_runs_scratch_folder_is_removed_when_its_work_ends.py``'s nested-run test.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import conftest
import nested_pytest
import pytest

pytestmark = pytest.mark.deep

_TESTS_DIR = Path(__file__).resolve().parent

_check = conftest._the_tmpdir_the_run_names_is_the_temporary_folder_it_uses


def test_a_tmpdir_that_names_no_folder_is_refused(tmp_path, monkeypatch) -> None:
    used = tmp_path / "used"
    used.mkdir()
    gone = tmp_path / "gone"
    monkeypatch.setattr(tempfile, "tempdir", str(used))
    monkeypatch.setenv("TMPDIR", str(gone))

    with pytest.raises(pytest.UsageError) as refused:
        _check()

    assert f"TMPDIR={gone} is not this run's temporary folder" in str(refused.value)
    assert os.path.realpath(used) in str(refused.value)


@pytest.mark.parametrize("spelled", ["unset", "empty", "a trailing slash", "a link to it"])
def test_a_tmpdir_that_names_the_folder_tempfile_uses_passes(spelled, tmp_path, monkeypatch):
    used = tmp_path / "used"
    used.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(used))
    if spelled == "unset":
        monkeypatch.delenv("TMPDIR", raising=False)
    elif spelled == "empty":
        monkeypatch.setenv("TMPDIR", "")
    elif spelled == "a trailing slash":
        monkeypatch.setenv("TMPDIR", f"{used}/")
    else:
        (tmp_path / "link").symlink_to(used)
        monkeypatch.setenv("TMPDIR", str(tmp_path / "link"))

    _check()


_NEVER_RUNS = """
def test_never_runs():
    raise AssertionError("a run whose TMPDIR it cannot use ran a test")
"""


def _a_tmpdir_it_cant_use(tmp_path: Path, shape: str) -> Path:
    named = tmp_path / shape
    if shape == "deleted":
        named.mkdir()
        named.rmdir()
    elif os.geteuid() == 0:
        # root writes in a folder whatever its mode: what root can't write in is a file's path.
        named.write_text("", encoding="utf-8")
    else:
        named.mkdir(mode=0o500)
    return named


@pytest.mark.parametrize("shape", ["deleted", "unwritable"])
def test_a_nested_run_whose_tmpdir_it_cant_use_stops_before_it_writes_a_temporary_file(
    shape, tmp_path
):
    """The folder ``tempfile`` falls back to is one of the test's own (``TEMP``, read after
    ``TMPDIR``), so a run that slipped past the check would write in it, not in ``/tmp``.
    🔴 Red with the check at configure: the programs' folder this conftest makes as it is imported
    was left in that folder."""
    (tmp_path / "test_never_runs.py").write_text(_NEVER_RUNS, encoding="utf-8")
    named = _a_tmpdir_it_cant_use(tmp_path, shape)
    fallback = tmp_path / "fallback"
    fallback.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "PERSONALCLAW_"))}
    env["PYTHONPATH"] = os.pathsep.join([str(_TESTS_DIR), env.get("PYTHONPATH", "")]).rstrip(
        os.pathsep
    )
    env["TMPDIR"] = str(named)
    env["TEMP"] = str(fallback)
    env.pop("TMP", None)
    try:
        proc = subprocess.run(
            nested_pytest.argv(
                tmp_path / "run",
                "-o",
                "addopts=",
                "-p",
                "no:cacheprovider",
                "-p",
                "conftest",
                "-q",
                "--color=no",
                "test_never_runs.py",
            ),
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
    finally:
        if named.is_dir():
            named.chmod(0o700)
    out = proc.stdout[-3000:] + proc.stderr[-3000:]
    assert proc.returncode == pytest.ExitCode.USAGE_ERROR, out
    assert f"TMPDIR={named} is not this run's temporary folder" in proc.stderr, out
    assert sorted(os.listdir(fallback)) == [], out
