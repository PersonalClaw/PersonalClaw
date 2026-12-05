"""Every test module names its tier, quick or deep, and a quick one does only what quick may.

The rule is ``tools/ci/tier.py``'s :func:`~tools.ci.tier.violations`: a module has exactly one
tier, from its own top-level ``pytestmark`` or from its one line in ``tests/tiers.txt`` (never
both), and a quick module waits on no fixed sleep, sets no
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
from collections.abc import Callable
from pathlib import Path

import pytest
import tier_list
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


def _listed(
    rel: str | None, *lines: str, own: str = "", body: str = "", also: str = ""
) -> Callable[[Path], None]:
    """Plant *lines* as tests/tiers.txt, and *rel* as a module whose own tier is *own* (none when
    empty), holding *body*; with *also*, ``tests/test_<also>.py`` too, with no tier of its own."""

    def planted(root: Path) -> None:
        write(root, tier.TIER_LIST, "# the list\n\n" + "".join(f"{line}\n" for line in lines))
        test = "def test_it():\n    pass\n"
        if rel is not None:
            text = module(own, test, body) if own else f"{body}\n\n{test}"
            write(root, rel, text)
        if also:
            write(root, f"tests/test_{also}.py", test)

    return planted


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
    # tests/tiers.txt: a module with no tier of its own takes one line's.
    Control(
        "a module the list gives a tier, with none of its own, passes",
        _listed("tests/test_new.py", "quick tests/test_new.py"),
        fails=False,
    ),
    Control(
        "a module listed and marked as well fails",
        _listed("tests/test_new.py", "quick tests/test_new.py", own="pytest.mark.quick"),
    ),
    Control("a line for a module that is gone fails", _listed(None, "quick tests/test_gone.py")),
    Control(
        "a module listed twice fails",
        _listed("tests/test_new.py", "quick tests/test_new.py", "deep tests/test_new.py"),
    ),
    Control(
        "a line that is not a tier and a path fails",
        _listed("tests/test_new.py", "fast tests/test_new.py"),
    ),
    Control(
        "a line for a module outside tests/ fails",
        _listed(None, "quick packages/client/tests/test_a.py"),
    ),
    Control(
        "lines out of path order fail",
        _listed("tests/test_new.py", "quick tests/test_new.py", "quick tests/test_a.py", also="a"),
    ),
    Control(
        "a module listed quick that does what only deep may fails",
        _listed("tests/test_new.py", "quick tests/test_new.py", body="import nested_pytest\n"),
    ),
    Control(
        "a module listed deep that does it passes",
        _listed("tests/test_new.py", "deep tests/test_new.py", body="import nested_pytest\n"),
        fails=False,
    ),
    Control(
        "a security module listed deep fails",
        _listed("tests/test_new.py", "deep tests/test_new.py", own="pytest.mark.security"),
    ),
    Control(
        "a security module listed quick passes",
        _listed("tests/test_new.py", "quick tests/test_new.py", own="pytest.mark.security"),
        fails=False,
    ),
    Control(
        "a security module marked deep beside its security mark passes",
        plant("tests/test_new.py", module("[pytest.mark.security, pytest.mark.deep]")),
        fails=False,
    ),
)


def test_every_test_module_names_one_tier_and_a_quick_one_does_only_what_quick_may() -> None:
    bad = tier.violations(REPO)
    assert not bad, "\n  ".join(["the tier rule (tools/ci/tier.py) fails on this tree:", *bad])
    # The census and the collection hook that marks each listed module read the list alike.
    text = (REPO / tier.TIER_LIST).read_text(encoding="utf-8")
    assert tier_list.read(text) == tier.read_tier_list(text)[0]
    assert tier_list.LIST == tier.TIER_LIST and tier_list.TIERS == tier.TIERS


class _Item:
    """A collected test as :func:`tier_list.untiered` reads one: a path, a node id, marks."""

    def __init__(self, root: Path, rel: str, *marks: str) -> None:
        self.path, self.nodeid = root / rel, f"{rel}::test_it"
        self._marks = [getattr(pytest.mark, name).mark for name in marks]

    def iter_markers(self) -> list[pytest.Mark]:
        return self._marks


def test_the_session_guard_names_each_test_under_tests_with_no_tier_or_two(tmp_path: Path) -> None:
    """The guard ``tests/conftest.py`` registers stops a session on what this returns, before
    ``-m`` deselects anything; ``tests/test_tier_list.py`` runs it in a session of its own."""
    items = [
        _Item(tmp_path, "tests/test_a.py", "quick"),
        _Item(tmp_path, "tests/test_b.py", "security"),
        _Item(tmp_path, "tests/sub/test_c.py", "quick", "deep"),
        _Item(tmp_path, "tests/test_d.py", "deep", "security"),
        _Item(tmp_path, "packages/client/tests/test_e.py"),
    ]
    assert tier_list.untiered(items, tmp_path) == [
        "tests/test_b.py::test_it: no tier",
        "tests/sub/test_c.py::test_it: both tiers",
    ]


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
    """``security-deep`` runs the security-marked deep modules beside the quick suite: each shard's
    first step writes its own part of ``tier list security``'s pick for the diff from ``{base}``
    (``--shard {shard}/N``, N the job's shards), and its pytest run reads exactly that file. So the
    shards' parts add up to the one pick, each module in one shard (tools/ci/tier.py's
    security_shard). Security posture, on every pull request's and queue run, and every push."""
    cat = catalogue.read(REPO)
    job = cat.job("security-deep")
    assert job.security == "security"
    assert set(job.tiers) >= {"entry", "merge"}
    assert "security-deep" in cat.every_push
    listed = "{runner_temp}/" + tier.SECURITY_LIST
    first, second = (tuple(step.argv) for step in job.command)
    assert first[-10:] == (
        "tools.ci",
        "tier",
        "list",
        "security",
        "--base",
        "{base}",
        "--shard",
        f"{{shard}}/{job.shards}",
        "--out",
        listed,
    )
    assert second[:3] == ("uv", "run", "pytest")
    assert second[second.index("--shard-list") + 1] == listed
    assert "-m" not in second and "-k" not in second, "security-deep's pytest narrows its pick"


def test_the_security_job_has_listed_modules_to_run() -> None:
    """``--shard-list`` refuses an empty list, and every pick holds every GAPS module, dealt one
    to a shard in turn: while GAPS lists as many as security-deep has shards, no shard's part is
    empty. The day it lists fewer, the pytest step has to take an empty part first."""
    shards = catalogue.read(REPO).job("security-deep").shards
    assert len(security_gaps.GAPS) >= shards, (
        f"GAPS lists {len(security_gaps.GAPS)}, fewer than security-deep's {shards} shards:"
        " make its pytest step take an empty part"
    )


def test_the_closure_rail_runs_in_every_security_pick() -> None:
    """The deep closure rail reads the import graph, so it is deep; it guards every change because
    every security pick holds it, and the security-deep job runs on every pull request."""
    assert (REPO / tier.CLOSURE_RAIL).is_file()
    assert tier.CLOSURE_RAIL in tier.module_paths(REPO)
