"""No test checks a temp path every process shares, or names one as the attacker's file.

The rule is :func:`shared_temp_paths.findings` (``tests/shared_temp_paths.py``), and its red and
green cases are ``tests/test_shared_temp_paths.py``'s. This rail reads every Python file under
``tests/`` with it: the test modules, and the conftests and helpers, where a fixture that asserts
a shared path is absent repeats the same bug.

Until the fix that added it, three tests named ``/tmp/pwned`` (``/tmp/pwned.txt``) as the file a
slipped defence would make. One sent a payload that would remove ``/tmp/pwned`` and then asserted
that file was absent, so a payload that ran passed it, and a machine that had the file failed it
whatever the code did: a local quick run went red on a 0-byte ``/tmp/pwned`` left there. Each
now names a file under its own ``tmp_path`` and asserts that file is absent.

Only files with one of :data:`shared_temp_paths.MARKERS` in their text are parsed (every shape
the rule names has one), so the walk stays quick.

Test list first: the closest existing test is
``tests/rails/test_a_nested_pytest_keeps_a_basetemp_of_its_own_tree.py``, the rail that keeps a
nested pytest's temp folder its own. It is not extended because it reads workflow and command
text for ``--basetemp``, while this rule reads every test module's Python for a check or a payload.
"""

from __future__ import annotations

import pytest
import shared_temp_paths
from rails_repo import REPO

pytestmark = pytest.mark.quick

TESTS = REPO / "tests"

#: About nine tenths of the test modules the tree held when the rail was written (3,480): a walk
#: that finds fewer has broken and must not pass on an empty suite.
FLOOR = 3100


def _python_files() -> list:
    return sorted(path for path in TESTS.rglob("*.py") if "__pycache__" not in path.parts)


def test_the_walk_reads_the_whole_suite() -> None:
    files = _python_files()
    assert len([path for path in files if path.name.startswith("test_")]) >= FLOOR
    assert any(path.name == "conftest.py" for path in files), "the walk reads the conftests too"


def test_no_test_checks_or_targets_a_shared_temp_path() -> None:
    bad = []
    for path in _python_files():
        text = path.read_text(encoding="utf-8")
        if not any(marker in text for marker in shared_temp_paths.MARKERS):
            continue
        rel = path.relative_to(REPO).as_posix()
        bad += [f"{rel} {found}" for found in shared_temp_paths.findings(text)]
    assert not bad, (
        "a test checks, or names as the attacker's file, a temp path every process shares; name a "
        "file under the test's tmp_path that the value would make, and assert it is absent:\n"
        + "\n".join(bad)
    )
