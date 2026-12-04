"""``tests/tier_list.py`` in a session of its own: a listed module's tests take its tier as they are
collected, so ``-m quick`` and ``-m deep`` select them, and a test that reaches the deselection with
no tier or two stops the session, naming it.

Test list first: the closest existing test is ``tests/test_shard_list.py``, which plants a tree and
runs nested sessions over it for ``tests/shard_list.py``, the other collection helper the conftest
loads. It is not extended because it holds the shard list's option and reports, while these hold
the tier list's marks and guard. The census side of the list (what a line may say, which module it
may name) is the tier rail's, ``tests/rails/test_every_test_module_names_its_tier_tree.py``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import nested_pytest
import pytest

pytestmark = pytest.mark.deep

TESTS = Path(__file__).resolve().parent

CONFTEST = f"""
import sys
sys.path.insert(0, {str(TESTS)!r})
import tier_list


def pytest_configure(config):
    config.addinivalue_line("markers", "quick: q")
    config.addinivalue_line("markers", "deep: d")
    tier_list.configure(config)
    config.pluginmanager.register(tier_list.Guard(), "tier-guard")


def pytest_itemcollected(item):
    tier_list.apply(item)
"""

_TEST = "def test_it():\n    pass\n"


def _tree(tmp_path: Path, listed: str | None, files: dict[str, str]) -> Path:
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "conftest.py").write_text(CONFTEST, encoding="utf-8")
    if listed is not None:
        (tests / "tiers.txt").write_text(listed, encoding="utf-8")
    for rel, text in files.items():
        (tests / rel).write_text(text, encoding="utf-8")
    return tmp_path


def _collect(root: Path, *args: str, run: bool = False) -> subprocess.CompletedProcess[str]:
    only = [] if run else ["--collect-only"]
    return subprocess.run(
        [*nested_pytest.argv(root), *only, "-q", "-p", "no:cacheprovider"]
        + ["-o", "addopts=", "tests", *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def _ids(done: subprocess.CompletedProcess[str]) -> list[str]:
    return sorted(line for line in done.stdout.splitlines() if "::" in line)


def test_a_listed_module_takes_its_tier_and_each_tier_selects_its_own(tmp_path: Path) -> None:
    listed = "quick tests/test_a.py\ndeep tests/test_b.py\n"
    root = _tree(tmp_path, listed, {"test_a.py": _TEST, "test_b.py": _TEST})
    quick, deep = _collect(root, "-m", "quick"), _collect(root, "-m", "deep")
    assert quick.returncode == 0, quick.stdout + quick.stderr
    assert _ids(quick) == ["tests/test_a.py::test_it"]
    assert deep.returncode == 0, deep.stdout + deep.stderr
    assert _ids(deep) == ["tests/test_b.py::test_it"]


def test_a_line_spelled_otherwise_than_its_module_stops_the_session_naming_its_test(
    tmp_path: Path,
) -> None:
    """The line names the module, read as a path, but not as collection spells it: its test
    takes no tier, and the session stops, running nothing, rather than let ``-m quick`` drop it."""
    listed = "quick tests/./test_a.py\ndeep tests/test_b.py\n"
    root = _tree(tmp_path, listed, {"test_a.py": _TEST, "test_b.py": _TEST})
    done = _collect(root, "-m", "quick", run=True)
    assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout + done.stderr
    assert "1 test(s) under tests/ reach collection with no tier or two" in done.stderr
    assert "tests/test_a.py::test_it: no tier" in done.stderr
    assert "no tests ran" in done.stdout and "passed" not in done.stdout


def test_a_test_with_both_tiers_stops_the_session(tmp_path: Path) -> None:
    both = (
        "import pytest\n\npytestmark = pytest.mark.quick\n\n\n"
        "@pytest.mark.deep\ndef test_it():\n    pass\n"
    )
    root = _tree(tmp_path, "deep tests/test_b.py\n", {"test_a.py": both, "test_b.py": _TEST})
    done = _collect(root, "-m", "deep")
    assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout + done.stderr
    assert "tests/test_a.py::test_it: both tiers" in done.stderr


def test_a_tree_whose_root_holds_no_list_is_not_held(tmp_path: Path) -> None:
    """A nested run's tree in a temporary folder has no tests/tiers.txt: its tests may name no
    tier."""
    root = _tree(tmp_path, None, {"test_a.py": _TEST})
    done = _collect(root)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _ids(done) == ["tests/test_a.py::test_it"]
