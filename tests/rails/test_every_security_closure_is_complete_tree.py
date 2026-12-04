"""Every security-marked deep test module's import closure can be shown complete, or is listed.

A security-marked deep module runs on any change its import closure reaches (``tools/ci/tier.py``),
so its closure has to be complete: neither it nor a helper under ``tests/`` its closure reaches
starts a child the import graph cannot follow (Python, pytest, a command built at run time), and a
``src/`` module that starts a child says in ``tools/ci/security_gaps.py``'s ``SRC_CHILDREN`` which
of the package's modules the child runs. A module whose closure has a gap is quick, or listed in
``GAPS`` with why, or its children's paths are in ``REACHES``; the lists only shrink. Every
named-only path some test reads. :func:`~tools.ci.tier.closure_violations`,
:func:`~tools.ci.tier.src_child_problems` and :func:`~tools.ci.tier.untested` are the rules, and
each control plants one way to break them in a tree of its own.

These read ``tools.ci select``'s import graph of the whole tree, past 30 s on a cold CI leg, so
the module is deep, and its rails run where ``rails select`` names them and at a release cut.

Test list first: the closest existing test is the quick tier rail beside it, which plants its
trees the same way (``tier_rail_shared``). It is not extended because these rules read the import
graph, which would put that rail past the quick tier's time.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from rails_repo import REPO
from tier_rail_shared import Control, module, plant, scaffold, write

from tools.ci import tier

pytestmark = pytest.mark.deep

#: The tree tests read the whole tree's import graph: past 30 s on a cold CI leg.
_GRAPH_CAP = pytest.mark.timeout(120)


@pytest.fixture(scope="module")
def graph():
    return tier.graph_of(REPO)


CLOSURE_CONTROLS = (
    Control(
        "a security-marked deep module that starts sys.executable fails",
        plant(
            "tests/test_guard.py",
            module(
                "[pytest.mark.security, pytest.mark.deep]",
                "def test_it():\n    subprocess.run([sys.executable, '-c', 'pass'])\n",
                "import subprocess\nimport sys\n",
            ),
        ),
    ),
    Control(
        "so does one whose helper under tests/ starts a command it builds",
        lambda root: (
            write(
                root,
                "tests/guard_helper.py",
                "import subprocess\n\n\ndef go(argv):\n    return subprocess.run(argv)\n",
            ),
            write(
                root,
                "tests/test_guard.py",
                module("[pytest.mark.security, pytest.mark.deep]", head="import guard_helper\n"),
            ),
        ),
    ),
    Control(
        "so does one that starts a nested pytest through an aliased import",
        plant(
            "tests/test_guard.py",
            module(
                "[pytest.mark.security, pytest.mark.deep]",
                "def test_it():\n    sp.Popen(['pytest', '-q'])\n",
                "import subprocess as sp\n",
            ),
        ),
    ),
    Control(
        "a security-marked deep module that runs git passes",
        plant(
            "tests/test_guard.py",
            module(
                "[pytest.mark.security, pytest.mark.deep]",
                "def test_it():\n    subprocess.run(['git', 'status'], check=False)\n",
                "import subprocess\n",
            ),
        ),
        fails=False,
    ),
    Control(
        "a security-marked quick module may start any child",
        plant(
            "tests/test_guard.py",
            module(
                "[pytest.mark.security, pytest.mark.quick]",
                "def test_it():\n    subprocess.run([sys.executable, '-c', 'pass'])\n",
                "import subprocess\nimport sys\n",
            ),
        ),
        fails=False,
    ),
    Control(
        "a deep module that is not security-marked may start any child",
        plant(
            "tests/test_guard.py",
            module(
                "pytest.mark.deep",
                "def test_it():\n    subprocess.run([sys.executable, '-c', 'pass'])\n",
                "import subprocess\nimport sys\n",
            ),
        ),
        fails=False,
    ),
)


def test_a_closure_through_a_module_the_graph_cannot_read_fails_loudly(tmp_path: Path) -> None:
    """A graph that could not read a module of a security closure leaves the closure unknown: the
    rule goes red on it, never passes it as complete."""
    scaffold(tmp_path)
    write(tmp_path, "tests/broken_helper.py", "def go(:\n")
    write(
        tmp_path,
        "tests/test_guard.py",
        module("[pytest.mark.security, pytest.mark.deep]", head="import broken_helper\n"),
    )
    found = tier.closure_violations(tmp_path, gaps={}, reaches={})
    assert any("tests/broken_helper.py" in line for line in found), found


@_GRAPH_CAP
def test_every_security_deep_module_has_a_complete_closure_or_is_listed(graph) -> None:
    bad = tier.closure_violations(REPO, graph=graph)
    assert not bad, "\n  ".join(["the closure rule (tools/ci/tier.py) fails on this tree:", *bad])


@pytest.mark.parametrize("control", CLOSURE_CONTROLS, ids=[c.name for c in CLOSURE_CONTROLS])
def test_a_plant_that_breaks_the_closure_rule_fails_and_a_shape_it_allows_passes(
    control: Control, tmp_path: Path
) -> None:
    scaffold(tmp_path)
    control.plant(tmp_path)
    found = tier.closure_violations(tmp_path, gaps={}, reaches={})
    assert bool(found) is control.fails, found


_GAP = module(
    "[pytest.mark.security, pytest.mark.deep]",
    "def test_it():\n    subprocess.run([sys.executable, '-c', 'pass'])\n",
    "import subprocess\nimport sys\n",
)


@pytest.mark.parametrize(
    ("text", "fails"),
    [
        (_GAP, False),
        (module("[pytest.mark.security, pytest.mark.quick]"), True),
        (module("[pytest.mark.security, pytest.mark.deep]"), True),
    ],
    ids=[
        "a listed module with a gap passes",
        "a listed module that went quick fails, so the list shrinks",
        "a listed module whose gap is gone fails",
    ],
)
def test_a_rewrite_entry_holds_only_while_its_module_still_needs_it(
    text: str, fails: bool, tmp_path: Path
) -> None:
    scaffold(tmp_path)
    write(tmp_path, "tests/test_guard.py", text)
    found = tier.closure_violations(
        tmp_path, gaps={"tests/test_guard.py": "a planted entry"}, reaches={}
    )
    assert bool(found) is fails, found


def test_a_rewrite_entry_whose_module_is_gone_fails(tmp_path: Path) -> None:
    scaffold(tmp_path)
    found = tier.closure_violations(
        tmp_path, gaps={"tests/test_gone.py": "a planted entry"}, reaches={}
    )
    assert any(
        "tests/test_gone.py is in tools/ci/security_gaps.py's GAPS" in line for line in found
    )


@pytest.mark.parametrize(
    ("reaches", "gaps", "fails"),
    [
        ({"tests/test_guard.py": ("src/",)}, {}, False),
        ({"tests/test_guard.py": ("src/gone/",)}, {}, True),
        ({"tests/test_guard.py": ("src/",)}, {"tests/test_guard.py": "both"}, True),
        ({"tests/test_fine.py": ("src/",)}, {}, True),
    ],
    ids=[
        "a gap module whose children REACHES names passes",
        "a REACHES path the tree does not have fails",
        "a module in both lists fails",
        "a REACHES entry for a module with no gap fails",
    ],
)
def test_reaches_answers_a_gap_only_with_paths_the_tree_has(
    reaches: dict[str, tuple[str, ...]], gaps: dict[str, str], fails: bool, tmp_path: Path
) -> None:
    scaffold(tmp_path)
    (tmp_path / "src").mkdir()
    write(tmp_path, "tests/test_guard.py", _GAP)
    found = tier.closure_violations(tmp_path, gaps=gaps, reaches=reaches)
    assert bool(found) is fails, found


@_GRAPH_CAP
def test_every_named_only_path_is_read_by_a_test_or_inert(graph) -> None:
    """A deep run refuses a named-only path no test reads, rather than pass quietly: every tracked
    one is read by a test (a path literal, or READ_BY) or is INERT."""
    done = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, text=True, check=True
    )
    tracked = [p for p in done.stdout.split("\0") if p]
    assert len(tracked) > 1000, "git listed too few files for the map to be checked"
    assert tier.untested(tracked, graph) == [], (
        "a named-only path no test reads: name it in a test, list its readers in READ_BY, or"
        " list it in INERT"
    )


@_GRAPH_CAP
def test_every_src_spawner_says_which_of_the_packages_modules_its_children_run(
    graph,
) -> None:
    """A security test's closure follows a ``src/`` spawner's children only through
    ``security_gaps.SRC_CHILDREN``: every spawner is there, every entry still spawns, and every
    module the gateway starts as ``python -m`` (``_frozen_child.CHILD_MODULES``) is run by one."""
    bad = tier.src_child_problems(REPO, graph)
    assert not bad, "\n  ".join(bad)


def test_an_undeclared_src_spawner_in_a_security_closure_is_a_gap(tmp_path: Path) -> None:
    scaffold(tmp_path)
    write(
        tmp_path,
        "src/personalclaw/spawner.py",
        "import subprocess\nimport sys\n\n\ndef go():\n"
        "    subprocess.run([sys.executable, '-m', 'personalclaw.child'])\n",
    )
    write(tmp_path, "src/personalclaw/__init__.py", "")
    write(
        tmp_path,
        "tests/test_guard.py",
        module(
            "[pytest.mark.security, pytest.mark.deep]", head="from personalclaw import spawner\n"
        ),
    )
    found = tier.closure_violations(tmp_path, gaps={}, reaches={})
    assert any("src/personalclaw/spawner.py, in its closure" in line for line in found), found
