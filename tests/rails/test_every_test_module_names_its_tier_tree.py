"""Every test module names its tier, quick or deep, and a quick one does only what quick may.

The rule is ``tools/ci/tier.py``'s :func:`~tools.ci.tier.violations`: a module names exactly one
tier in its own top-level ``pytestmark``, and a quick module waits on no fixed sleep, sets no
longer timeout, holds no quarantined test, asserts on no wall-clock duration, runs no large
property test and starts no nested pytest. Every tracked path maps to a half, and the CI config
reaches every test. This rail holds the tree to it, and each control plants one way to break it
(or one shape that must pass) in a tree of its own, so a check that stopped seeing it fails here.
It reads each module's text, never the import graph, so it stays quick:
``tests/rails/test_every_security_closure_is_complete_tree.py`` holds the rules that read it.

Test list first: the closest existing test is the security-marker row of
``tests/rails/test_ci_contract.py``, which holds every fail-closed module to its marker the same
way, from source. It is not extended because that module is deep (753 s on CI), and the rule that
keeps every module tiered has to run in the quick tier, on every change.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from rails_repo import REPO
from tier_rail_shared import PYPROJECT, Control, empty, module, plant, scaffold, write

from tools.ci import catalogue, security_gaps, tier

pytestmark = pytest.mark.quick


_DURATION = (
    "def test_it_is_quick():\n"
    "    start = time.monotonic()\n"
    "    elapsed = time.monotonic() - start\n"
    "    assert elapsed < 2\n"
)

CONTROLS = (
    Control(
        "a module with no pytestmark fails",
        plant("tests/test_new.py", "def test_it():\n    pass\n"),
    ),
    Control(
        "a module with only another mark fails",
        plant("tests/test_new.py", module("pytest.mark.security")),
    ),
    Control("a misspelt tier fails", plant("tests/test_new.py", module("pytest.mark.quik"))),
    Control(
        "a module naming both tiers fails",
        plant("tests/test_new.py", module("[pytest.mark.quick, pytest.mark.deep]")),
    ),
    Control(
        "a tier set inside a function is not the module's",
        plant(
            "tests/test_new.py",
            "import pytest\n\n\ndef test_it():\n    pytestmark = pytest.mark.quick\n",
        ),
    ),
    Control(
        "a quick module with a listed fixed wait fails",
        plant(
            "tests/test_waits.py", module("pytest.mark.quick", "def test_it_waits():\n    pass\n")
        ),
    ),
    Control(
        "a quick module with a timeout past the suite's fails",
        plant("tests/test_slow.py", module("pytest.mark.quick")),
    ),
    Control(
        "a quick module asserting on a wall-clock duration fails",
        plant("tests/test_new.py", module("pytest.mark.quick", _DURATION, "import time\n")),
    ),
    Control(
        "the duration read through an alias fails too",
        plant(
            "tests/test_new.py",
            module(
                "pytest.mark.quick",
                "def test_it():\n    t0 = pc()\n    assert pc() - t0 <= 0.5\n",
                "from time import perf_counter as pc\n",
            ),
        ),
    ),
    Control(
        "a quick module running 200 property examples fails",
        plant(
            "tests/test_new.py",
            module("pytest.mark.quick", "@settings(max_examples=200)\ndef test_it():\n    pass\n"),
        ),
    ),
    Control(
        "a quick module starting a nested pytest fails",
        plant("tests/test_new.py", module("pytest.mark.quick", head="import nested_pytest\n")),
    ),
    Control(
        "a quick module holding a quarantined test fails",
        lambda root: (
            write(root, "tests/test_new.py", module("pytest.mark.quick")),
            write(root, tier.QUARANTINE, '[[entry]]\nnodeid = "tests/test_new.py::test_it"\n'),
        ),
    ),
    Control(
        "a settings file that registers no deep marker fails",
        plant("pyproject.toml", PYPROJECT.replace(', "deep: d"', "")),
    ),
    Control(
        "a contract with no literal wait list fails closed",
        plant(tier.CONTRACT, "import pytest\n\npytestmark = pytest.mark.deep\n"),
    ),
    Control(
        "pytest's settings with no default timeout fail closed",
        plant("pyproject.toml", PYPROJECT.replace('addopts = ["--timeout=30"]\n', "")),
    ),
    Control("a tree with no test module fails", lambda root: empty(root)),
    Control(
        "the tier in a list beside the security mark passes",
        plant("tests/test_new.py", module("[pytest.mark.security, pytest.mark.quick]")),
        fails=False,
    ),
    Control(
        "a quick module ordering clock readings, not a duration, passes",
        plant(
            "tests/test_new.py",
            module(
                "pytest.mark.quick",
                "def test_it():\n    before = time.time()\n    stamp = before\n"
                "    after = time.time()\n    assert before <= stamp <= after\n",
                "import time\n",
            ),
        ),
        fails=False,
    ),
    Control(
        "a fake clock's reading is no wall clock",
        plant(
            "tests/test_new.py",
            module(
                "pytest.mark.quick",
                "def test_it(clock):\n    t0 = clock.monotonic()\n"
                "    assert clock.monotonic() - t0 < 1\n",
            ),
        ),
        fails=False,
    ),
    Control(
        "a deep module may do every one of those",
        plant(
            "tests/test_new.py",
            module("pytest.mark.deep", _DURATION, "import time\n\nimport nested_pytest\n"),
        ),
        fails=False,
    ),
    Control(
        "a quick module with a small property run passes",
        plant(
            "tests/test_new.py",
            module("pytest.mark.quick", "@settings(max_examples=50)\ndef test_it():\n    pass\n"),
        ),
        fails=False,
    ),
)


def test_every_test_module_names_one_tier_and_a_quick_one_does_only_what_quick_may() -> None:
    bad = tier.violations(REPO)
    assert not bad, "\n  ".join(["the tier rule (tools/ci/tier.py) fails on this tree:", *bad])


def test_the_scaffold_holds_the_rule(tmp_path: Path) -> None:
    scaffold(tmp_path)
    assert tier.violations(tmp_path) == []


@pytest.mark.parametrize("control", CONTROLS, ids=[c.name for c in CONTROLS])
def test_a_plant_that_breaks_the_rule_fails_and_a_shape_it_allows_passes(
    control: Control, tmp_path: Path
) -> None:
    scaffold(tmp_path)
    control.plant(tmp_path)
    found = tier.violations(tmp_path)
    assert bool(found) is control.fails, found


def test_every_tracked_path_maps_so_a_deep_run_refuses_none_of_them() -> None:
    """A deep run over a diff refuses a path no half maps: every path the tree tracks maps, so a
    new top-level folder or file has to be placed (a module, a whole-tree trigger, named only)."""
    done = subprocess.run(
        ["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, text=True, check=True
    )
    tracked = [p for p in done.stdout.split("\0") if p]
    assert len(tracked) > 1000, "git listed too few files for the map to be checked"
    assert tier.unmapped(tracked) == []


def test_each_read_by_entry_names_a_named_only_path_and_test_modules_the_tree_has() -> None:
    modules = set(tier.module_paths(REPO))
    for entry, readers in tier.READ_BY.items():
        assert (
            tier.path_class(entry.rstrip("/") + ("/x" if entry.endswith("/") else ""))[0] == "named"
        )
        assert (REPO / entry).exists(), entry
        assert readers and set(readers) <= modules, (entry, readers)
    for entry in tier.INERT:
        assert (REPO / entry).exists(), f"INERT names {entry}, which the tree does not have"


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        (".github/workflows/merge.yml", "whole"),
        (".github/actions/setup/action.yml", "whole"),
        (".github/dependabot.yml", "whole"),
        (".github/ISSUE_TEMPLATE/bug.yml", "named"),
        (".github/PULL_REQUEST_TEMPLATE.md", "named"),
    ],
)
def test_the_ci_config_reaches_every_test_and_its_templates_reach_none(
    path: str, kind: str
) -> None:
    """The workflows, actions and Dependabot's settings run every deep test; the issue and pull
    request templates are inert. Held here, as a rail, since naming ``.github`` reads the tree."""
    assert tier.path_class(path)[0] == kind
    assert tier.inert(path) is (kind == "named")


def test_the_security_deep_job_picks_its_files_then_runs_them_on_every_pull_request() -> None:
    """``security-deep`` runs the security-marked deep modules beside the quick suite: its first
    step writes ``tier list security``'s pick for the diff from ``{base}``, and its pytest run reads
    exactly that file. Security posture, on every pull request's and queue run, and every push."""
    cat = catalogue.read(REPO)
    job = cat.job("security-deep")
    assert job.security == "security"
    assert set(job.tiers) >= {"entry", "merge"}
    assert "security-deep" in cat.every_push
    listed = "{runner_temp}/" + tier.SECURITY_LIST
    first, second = (tuple(step.argv) for step in job.command)
    assert first[-8:] == (
        "tools.ci",
        "tier",
        "list",
        "security",
        "--base",
        "{base}",
        "--out",
        listed,
    )
    assert second[:3] == ("uv", "run", "pytest")
    assert second[second.index("--shard-list") + 1] == listed


def test_the_security_job_has_listed_modules_to_run() -> None:
    """``--shard-list`` refuses an empty list, and the pick holds every GAPS module: the day GAPS
    empties, the job's pytest step has to take an empty pick before the last entry goes."""
    assert security_gaps.GAPS, "GAPS is empty: make security-deep's pytest step take an empty pick"


def test_the_closure_rail_runs_in_every_security_pick() -> None:
    """The deep closure rail reads the import graph, so it is deep; it guards every change because
    every security pick holds it, and the security-deep job runs on every pull request."""
    assert (REPO / tier.CLOSURE_RAIL).is_file()
    assert tier.CLOSURE_RAIL in tier.module_paths(REPO)
