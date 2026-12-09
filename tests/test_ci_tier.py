"""``tier`` (tools/ci/tier.py) on planted trees: how a module's tier and module are read, which
deep tests a change runs, what a release cut adds, and how a run reports and exits.

Test list first: the closest existing test is ``tests/test_ci_select.py``, which plants trees for
``tools.ci select`` and reads them with select's own parser. It is not extended because it holds
select's graph (what each edge reaches), while these hold tier's own rules on top of it, and that
module is deep while these must run in the quick tier. The tree rule itself is held by
``tests/rails/test_every_test_module_names_its_tier_tree.py``.
"""

from __future__ import annotations

import posixpath
import subprocess
import sys
from pathlib import Path

import pytest

from tools.ci import security_gaps, select, tier

pytestmark = pytest.mark.quick


@pytest.mark.parametrize(
    ("text", "tiers"),
    [
        ("import pytest\n\npytestmark = pytest.mark.quick\n", {"quick"}),
        ("pytestmark = [pytest.mark.security, pytest.mark.deep]\n", {"deep"}),
        ("pytestmark = (\n    pytest.mark.anyio,\n    pytest.mark.quick,\n)\n", {"quick"}),
        ("pytestmark: list = [pytest.mark.deep]\n", {"deep"}),
        ("pytestmark = pytest.mark.quick\npytestmark = pytest.mark.deep\n", {"deep"}),
        ("pytestmark = [pytest.mark.quick, pytest.mark.deep]\n", {"quick", "deep"}),
        ("pytestmark = pytest.mark.security\n", set()),
        ("def test_it():\n    pytestmark = pytest.mark.quick\n", set()),
        ("pytestmark = mark.quick\n", set()),
    ],
)
def test_a_modules_tier_is_what_its_last_top_level_pytestmark_names(
    text: str, tiers: set[str]
) -> None:
    assert tier.tiers_of(text) == tiers


@pytest.mark.parametrize(
    ("path", "text", "module"),
    [
        (
            "tests/test_a.py",
            "from personalclaw.memory import store\nfrom personalclaw.config import load\n"
            "from personalclaw.config import other\n",
            "memory",
        ),
        (
            "tests/test_b.py",
            "from personalclaw import (\n    dashboard,\n    errors,\n)\n",
            "dashboard",
        ),
        ("tests/test_c.py", "import personalclaw.llm.router\nimport personalclaw.llm\n", "llm"),
        ("tests/test_d.py", "from personalclaw.config import load\n", "config"),
        ("tests/rails/test_e_tree.py", "from personalclaw.memory import store\n", "rails"),
        ("tests/test_f.py", "from tools.ci import shards\n", "ci"),
        ("tests/test_g.py", "import json\n", "(none)"),
        # What a test imports to build its case is not what it tests: tools.ci comes first.
        ("tests/test_h.py", "from personalclaw.sdk import x\nfrom tools.ci import run\n", "ci"),
        # A name its file name spells comes before a name it imports more often.
        (
            "tests/test_config_roundtrip.py",
            "from personalclaw.dashboard import a\nfrom personalclaw.dashboard import b\n"
            "from personalclaw.config import load\n",
            "config",
        ),
        # A name in a string is no import, and an import list ends where its line does.
        ("tests/test_i.py", 'SOURCE = """\nfrom personalclaw.memory import store\n"""\n', "(none)"),
        (
            "tests/test_j.py",
            "from personalclaw import errors\nfrom typing import Any, cast\n",
            "errors",
        ),
    ],
)
def test_a_test_modules_module_is_the_name_it_imports_most_with_hubs_last(
    path: str, text: str, module: str
) -> None:
    imports = [
        name for name, _top in select.parse(text, path[:-3].replace("/", "."), False).imports
    ]
    assert tier.module_of(path, imports) == module


@pytest.mark.parametrize(
    ("path", "module"),
    [
        ("src/personalclaw/memory/store.py", "memory"),
        ("src/personalclaw/errors.py", "errors"),
        ("tools/ci/shards.py", "ci"),
        ("scripts/gate_report.py", "scripts"),
        ("web/src/app.ts", None),
        ("README.md", None),
    ],
)
def test_a_changed_path_belongs_to_the_module_it_lives_in(path: str, module: str | None) -> None:
    assert tier.module_of_path(path) == module


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("uv.lock", "whole"),
        ("pyproject.toml", "whole"),
        (".python-version", "whole"),
        ("nix/pins.toml", "whole"),
        ("Makefile", "whole"),
        (".githooks/pre-push", "whole"),
        ("tools/ci/areas.toml", "whole"),
        ("tools/ci/rails-leg-2.txt", "whole"),
        ("deploy/docker/Dockerfile.backend", "whole"),
        ("packages/personalclaw-client-py/pyproject.toml", "whole"),
        ("src/personalclaw/__init__.py", "whole"),
        ("src/personalclaw/memory/store.py", "module"),
        ("tools/ci/shards.py", "module"),
        ("tests/nested_pytest.py", "tests"),
        ("docs/maintainers/ci.md", "named"),
        ("web/src/App.tsx", "named"),
        ("README.md", "named"),
        ("notes/scratch.md", ""),
        ("vendor/lib/patched.py", ""),
    ],
)
def test_each_changed_path_is_a_whole_tree_trigger_a_module_a_test_or_named_else_unmapped(
    path: str, kind: str
) -> None:
    assert tier.path_class(path)[0] == kind


def test_a_whole_tree_trigger_runs_every_deep_test_rails_and_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = _plan(tier.Ask("deep", changed=("tools/ci/areas.toml",)), tmp_path, monkeypatch)
    deep = sorted(
        m.path for m in _found() if m.tier == "deep" and not m.path.startswith("packages/")
    )
    assert _files(steps) == deep


@pytest.mark.parametrize(
    ("path", "quiet"),
    [
        ("deploy/new.sh", True),
        ("deploy/install.sh", False),
        ("schemas/turns.schema.json", False),
        ("docs/maintainers/ci.md", False),
        ("NOTES.md", False),
        ("web/src/App.tsx", False),
        ("src/personalclaw/memory/store.py", False),
    ],
    ids=[
        "a named-only path no test reads is refused",
        "one a test names passes",
        "one READ_BY lists passes",
        "docs are inert",
        "Markdown outside the module trees is inert",
        "another half's path is that half's",
        "a module's file is no named-only path",
    ],
)
def test_a_named_only_path_no_test_reads_is_refused_not_passed_quietly(
    path: str, quiet: bool
) -> None:
    graph = _graph(
        {**_GRAPH, "tests/test_loose_deep.py": "SCRIPT = 'deploy/install.sh'\n"},
        frozenset({"deploy"}),
    )
    assert (tier.untested([path], graph) == [path]) is quiet


def test_a_path_read_by_lists_runs_its_deep_readers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tier, "READ_BY", {"schemas/": ("tests/test_loose_deep.py",)})
    files, _ = tier.deep_suite(
        ["schemas/turns.schema.json"], _found(), tmp_path, graph=_graph(_GRAPH)
    )
    assert files == {"tests/test_loose_deep.py": "it reads schemas/ (READ_BY)"}


def test_a_path_no_half_maps_is_refused_by_name(monkeypatch: pytest.MonkeyPatch) -> None:
    assert tier.unmapped(["notes/scratch.md", "docs/x.md", "web/src/App.tsx"]) == [
        "notes/scratch.md"
    ]
    monkeypatch.setitem(tier.MAPS, "notes", lambda path: path.startswith("notes/"))
    assert tier.unmapped(["notes/scratch.md"]) == []


def _found() -> list[tier.Module]:
    def m(path: str, tier_name: str, module: str, security: bool = False) -> tier.Module:
        return tier.Module(path, frozenset({tier_name}), module, (), security)

    return [
        m("tests/test_memory_quick.py", "quick", "memory"),
        m("tests/test_memory_deep.py", "deep", "memory"),
        m("tests/test_dashboard_deep.py", "deep", "dashboard"),
        m("tests/test_loose_deep.py", "deep", "(none)"),
        m("tests/test_guard_deep.py", "deep", "dashboard", security=True),
        m("tests/test_listed_guard_deep.py", "deep", "(none)", security=True),
        m("tests/rails/test_deep_tree.py", "deep", "rails"),
        m("tests/rails/test_quick_tree.py", "quick", "rails"),
        m("packages/client/tests/test_client.py", "quick", "(none)"),
    ]


def _graph(files: dict[str, str], tops: frozenset[str] = frozenset()) -> select.Graph:
    paths = sorted(files)
    has_init = {posixpath.dirname(p): True for p in paths if p.endswith("/__init__.py")}
    facts = {
        p: select.parse(files[p], select.names_of(p, has_init)[0], p.endswith("/__init__.py"))
        for p in paths
    }
    named = frozenset(p.split("/", 1)[0] for p in files)
    return select.build(Path("."), paths, facts, named | tops)


_GRAPH = {
    "src/personalclaw/__init__.py": "",
    "src/personalclaw/memory/__init__.py": "",
    "src/personalclaw/memory/store.py": "",
    "src/personalclaw/dashboard/__init__.py": "from personalclaw.memory import store\n",
    "tests/test_memory_deep.py": "from personalclaw.memory import store\n",
    "tests/test_dashboard_deep.py": "from personalclaw import dashboard\n",
    "tests/test_loose_deep.py": "import json\n",
    "tests/test_guard_deep.py": "from personalclaw import dashboard\n",
    "tests/test_listed_guard_deep.py": "import json\n",
}


@pytest.mark.parametrize(
    ("changed", "picked", "whole"),
    [
        # The exact module's deep tests, never an importer's: dashboard imports memory. A
        # security-marked deep test joins by its closure: it imports dashboard, which imports
        # memory's store.
        (
            ["src/personalclaw/memory/store.py"],
            ["tests/test_guard_deep.py", "tests/test_memory_deep.py"],
            False,
        ),
        # A changed quick test brings its module's deep ones; a changed deep test runs itself.
        (["tests/test_memory_quick.py"], ["tests/test_memory_deep.py"], False),
        (["tests/test_loose_deep.py"], ["tests/test_loose_deep.py"], False),
        (["tests/rails/test_deep_tree.py"], ["tests/rails/test_deep_tree.py"], False),
        (["docs/readme.md"], [], False),
        # What configures every test takes every deep suite module, and no rail.
        (
            ["tests/conftest.py"],
            [
                "tests/test_dashboard_deep.py",
                "tests/test_guard_deep.py",
                "tests/test_listed_guard_deep.py",
                "tests/test_loose_deep.py",
                "tests/test_memory_deep.py",
            ],
            True,
        ),
    ],
)
def test_a_change_runs_the_deep_tests_of_the_modules_it_touches(
    changed: list[str], picked: list[str], whole: bool, tmp_path: Path
) -> None:
    files, why = tier.deep_suite(changed, _found(), tmp_path, graph=_graph(_GRAPH))
    assert list(files) == picked
    assert bool(why) is whole


def test_a_change_to_what_a_spawners_child_runs_reaches_the_security_tests_that_reach_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    planted = {
        **_GRAPH,
        "src/personalclaw/runner.py": "",
        "src/personalclaw/child.py": "",
        "tests/test_guard_deep.py": "from personalclaw import runner\n",
    }
    monkeypatch.setattr(
        security_gaps, "SRC_CHILDREN", {"src/personalclaw/runner.py": ("personalclaw.child",)}
    )
    monkeypatch.setattr(security_gaps, "SRC_CHILDREN_BY_SEAM", {})
    graph = _graph(planted)
    before, _ = tier.deep_suite(["src/personalclaw/child.py"], _found(), tmp_path, graph=graph)
    tier.add_child_edges(graph)
    after, _ = tier.deep_suite(["src/personalclaw/child.py"], _found(), tmp_path, graph=graph)
    assert "tests/test_guard_deep.py" not in before
    assert (
        after["tests/test_guard_deep.py"]
        == "a security test whose import closure the change reaches"
    )


@pytest.mark.parametrize(
    ("changed", "joins"),
    [(["src/personalclaw/errors.py"], True), (["tests/test_x.py"], True), (["docs/x.md"], False)],
)
def test_a_listed_security_rewrite_joins_any_change_under_src_or_tests(
    changed: list[str], joins: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(security_gaps, "GAPS", {"tests/test_listed_guard_deep.py": "planted"})
    files, _ = tier.deep_suite(changed, _found(), tmp_path, graph=_graph(_GRAPH))
    assert ("tests/test_listed_guard_deep.py" in files) is joins


@pytest.mark.parametrize(
    ("changed", "joins"),
    [(["src/personalclaw/browse/cdp.py"], True), (["src/personalclaw/errors.py"], False)],
)
def test_a_module_reaches_names_joins_a_change_under_what_it_names(
    changed: list[str], joins: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reaches = {"tests/test_listed_guard_deep.py": ("src/personalclaw/browse/",)}
    monkeypatch.setattr(security_gaps, "REACHES", reaches)
    monkeypatch.setattr(security_gaps, "GAPS", {})
    files, _ = tier.deep_suite(changed, _found(), tmp_path, graph=_graph(_GRAPH))
    assert ("tests/test_listed_guard_deep.py" in files) is joins


def test_a_deep_module_that_names_a_changed_path_joins(tmp_path: Path) -> None:
    planted = {**_GRAPH, "tests/test_loose_deep.py": "SCRIPT = 'deploy/install.sh'\n"}
    graph = _graph(planted, frozenset({"deploy"}))
    files, _ = tier.deep_suite(["deploy/install.sh"], _found(), tmp_path, graph=graph)
    assert files == {"tests/test_loose_deep.py": "it names deploy/install.sh"}


def test_a_changed_helper_runs_the_deep_tests_that_import_it(tmp_path: Path) -> None:
    planted = {
        **_GRAPH,
        "tests/fixtures_shared.py": "",
        "tests/test_loose_deep.py": "import fixtures_shared\n",
    }
    files, _ = tier.deep_suite(
        ["tests/fixtures_shared.py"], _found(), tmp_path, graph=_graph(planted)
    )
    assert list(files) == ["tests/test_loose_deep.py"]


@pytest.mark.parametrize(
    ("before", "after", "moved"),
    [
        ("quick tests/test_a.py\n", "deep tests/test_a.py\n", {"tests/test_a.py"}),
        ("", "quick tests/test_a.py\n", {"tests/test_a.py"}),
        (
            "quick tests/test_a.py\nquick tests/test_b.py\n",
            "quick tests/test_b.py\n",
            {"tests/test_a.py"},
        ),
        ("quick tests/test_a.py\n", "# a note\nquick tests/test_a.py  # kept\n", set()),
    ],
    ids=["given the other tier", "added", "taken out", "a comment only"],
)
def test_a_module_whose_line_in_the_tier_list_changed_is_retiered(
    before: str, after: str, moved: set[str]
) -> None:
    assert tier.retiered(before, after) == moved


def test_a_diff_that_moves_a_modules_tier_line_changes_that_module(tmp_path: Path) -> None:
    """A deep run over a diff takes a module whose tier moved in tests/tiers.txt as changed, as it
    takes one whose own mark moved: in the checkout, and in the commits since the base."""

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    (tmp_path / "tests").mkdir()
    for name in ("a", "b"):
        (tmp_path / "tests" / f"test_{name}.py").write_text("def test_it():\n    pass\n")
    listed = tmp_path / tier.TIER_LIST
    listed.write_text("quick tests/test_a.py\nquick tests/test_b.py\n", encoding="utf-8")
    git("init", "-q", "-b", "main")
    git("add", "-A")
    commit = ("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q")
    git(*commit, "-m", "base")
    listed.write_text("quick tests/test_a.py\ndeep tests/test_b.py\n", encoding="utf-8")
    moved = ["tests/test_b.py", tier.TIER_LIST]
    assert tier.changed_paths(tmp_path, "HEAD", working_tree=True) == moved
    git(*commit, "-a", "-m", "retier")
    assert tier.changed_paths(tmp_path, "HEAD~1", working_tree=False) == moved
    assert tier.changed_paths(tmp_path, "HEAD", working_tree=True) == []


_DEEP_SUITE = tier.deep_suite


def _plan(ask: tier.Ask, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tier.Step]:
    graph = _graph(_GRAPH)
    # rails select reads main's record of what each rail read; here it names no rail for a path.
    monkeypatch.setattr(tier, "deep_rails", lambda paths, found, root: ([], ""))
    monkeypatch.setattr(
        tier,
        "deep_suite",
        lambda changed, found, root: _DEEP_SUITE(changed, found, root, graph=graph),
    )
    return tier.py_plan(ask, tmp_path, _found())


def _files(steps: list[tier.Step]) -> list[str]:
    return [p for s in steps for p in s.paths]


def test_quick_runs_every_quick_module_but_a_packages_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = _plan(tier.Ask("quick"), tmp_path, monkeypatch)
    assert _files(steps) == ["tests/test_memory_quick.py", "tests/rails/test_quick_tree.py"]
    assert [s.half for s in steps] == ["py"]


def test_a_release_cut_adds_every_deep_rail_to_what_changed_since_its_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed = ("src/personalclaw/memory/store.py",)
    routine = _plan(tier.Ask("deep", changed=changed), tmp_path, monkeypatch)
    cut = _plan(tier.Ask("deep", changed=changed, cut=True), tmp_path, monkeypatch)
    assert _files(routine) == ["tests/test_guard_deep.py", "tests/test_memory_deep.py"]
    assert _files(cut) == [
        "tests/rails/test_deep_tree.py",
        "tests/test_guard_deep.py",
        "tests/test_memory_deep.py",
    ]


def test_deep_for_a_module_runs_as_a_change_to_all_of_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "src" / "personalclaw" / "memory" / "store.py"
    store.parent.mkdir(parents=True)
    store.write_text("", encoding="utf-8")
    steps = _plan(tier.Ask("deep", modules=("memory",)), tmp_path, monkeypatch)
    assert _files(steps) == ["tests/test_guard_deep.py", "tests/test_memory_deep.py"]


def test_a_routine_deep_run_takes_the_deep_rails_rails_select_names(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[list[str]] = []

    def named(paths: list[str], found: object, root: Path) -> tuple[list[str], str]:
        asked.append(list(paths))
        return ["tests/rails/test_deep_tree.py"], ""

    changed = ("src/personalclaw/memory/store.py",)
    graph = _graph(_GRAPH)
    monkeypatch.setattr(tier, "deep_rails", named)
    monkeypatch.setattr(
        tier,
        "deep_suite",
        lambda changed, found, root: _DEEP_SUITE(changed, found, root, graph=graph),
    )
    steps = tier.py_plan(tier.Ask("deep", changed=changed), tmp_path, _found())
    assert asked == [list(changed)]
    assert "tests/rails/test_deep_tree.py" in _files(steps)


def test_a_run_reports_each_step_and_exits_with_the_worst_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def step(half: str, code: int) -> tier.Step:
        return tier.Step(
            half, half, (sys.executable, "-c", f"raise SystemExit({code})"), str(tmp_path), 0
        )

    monkeypatch.setattr(
        tier,
        "HALVES",
        {
            "py": lambda ask, root: [step("py", 0)],
            "web": lambda ask, root: [step("web", 3)],
            "idle": lambda ask, root: [],
        },
    )
    assert tier.run(tier.Ask("quick"), tmp_path) == 3
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("tier: quick py files=0 wall=") and lines[0].endswith(" rc=0")
    assert lines[1].startswith("tier: quick web files=0 wall=") and lines[1].endswith(" rc=3")
    assert lines[2] == "tier: quick idle files=0 wall=0 rc=0 (nothing to run)"


def test_a_step_ended_by_a_signal_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    kill = "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"
    step = tier.Step("py", "py", (sys.executable, "-c", kill), str(tmp_path), 0)
    monkeypatch.setattr(tier, "HALVES", {"py": lambda ask, root: [step]})
    assert tier.run(tier.Ask("quick"), tmp_path) == 137
    assert capsys.readouterr().out.rstrip().endswith(" rc=137")


def test_a_step_whose_tool_is_not_installed_stops_its_half_with_the_command_to_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ran = tmp_path / "ran"
    ran.mkdir()
    (tmp_path / "web").mkdir()

    def step(half: str, label: str, needs: tuple[str, ...] = ()) -> tier.Step:
        code = f"open({str(ran / label)!r}, 'w').close()"
        argv = (sys.executable, "-c", code)
        return tier.Step(half, label, argv, str(tmp_path / "web"), 0, needs=needs)

    halves = {
        "web": lambda ask, root: [step("web", "first", ("vitest",)), step("web", "second")],
        "desktop": lambda ask, root: [step("desktop", "other")],
    }
    monkeypatch.setattr(tier, "HALVES", halves)
    assert tier.run(tier.Ask("quick"), tmp_path) == 2
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == (
        "tier: quick web rc=2: vitest is not installed in this clone: run `npm ci` at the"
        " repository root first"
    )
    assert lines[1] == "tier: quick web NOT RUN: second (vitest is not installed)"
    assert sorted(p.name for p in ran.iterdir()) == ["other"]
    tools = tmp_path / "node_modules" / ".bin"
    tools.mkdir(parents=True)
    (tools / "vitest").touch()
    assert tier.run(tier.Ask("quick"), tmp_path) == 0
    assert sorted(p.name for p in ran.iterdir()) == ["first", "other", "second"]


def test_a_failed_gate_stops_its_halfs_later_steps_and_no_other_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def step(half: str, label: str, code: int, gate: bool = False) -> tier.Step:
        argv = (sys.executable, "-c", f"raise SystemExit({code})")
        return tier.Step(half, label, argv, str(tmp_path), 0, gate=gate)

    halves = {
        "e2e": lambda ask, root: [step("e2e", "check", 2, gate=True), step("e2e", "smoke", 0)],
        "desktop": lambda ask, root: [step("desktop", "fails", 3), step("desktop", "after", 0)],
    }
    monkeypatch.setattr(tier, "HALVES", halves)
    assert tier.run(tier.Ask("quick"), tmp_path) == 3
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("tier: quick e2e files=0 wall=") and lines[0].endswith(" rc=2")
    assert lines[1] == "tier: quick e2e NOT RUN: smoke (check failed)"
    assert lines[2].endswith(" rc=3") and lines[3].endswith(" rc=0"), lines[2:]


def test_a_release_cut_with_nothing_changed_still_runs_every_deep_rail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    steps = _plan(tier.Ask("deep", changed=(), cut=True), tmp_path, monkeypatch)
    assert _files(steps) == ["tests/rails/test_deep_tree.py"]


def test_deep_for_a_module_no_tree_has_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert tier.main(["deep", "memroy"]) == 2
    assert "no module named memroy" in capsys.readouterr().err


def test_deep_with_no_module_and_no_diff_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        tier.main(["deep"])
    assert stop.value.code == 2
    assert "deep needs a module, --changed, or --since TAG" in capsys.readouterr().err


def _security_found() -> list[tier.Module]:
    def m(path: str, tier_name: str, security: bool) -> tier.Module:
        return tier.Module(path, frozenset({tier_name}), "memory", (), security)

    return [
        m("tests/test_guard_a.py", "deep", True),
        m("tests/test_guard_b.py", "deep", True),
        m("tests/test_guard_listed.py", "deep", True),
        m("tests/test_guard_quick.py", "quick", True),
        m("tests/test_memory_deep.py", "deep", False),
    ]


def _pick(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    changed: object,
    picks: dict[str, str] | None = None,
    whole: str = "",
) -> tuple[dict[str, str], str]:
    monkeypatch.setattr(security_gaps, "GAPS", {"tests/test_guard_listed.py": "planted"})
    monkeypatch.setattr(tier, "census", lambda root: _security_found())

    def diff(root: Path, base: str, working_tree: bool) -> list[str]:
        if isinstance(changed, BaseException):
            raise changed
        return list(changed)  # type: ignore[call-overload]

    monkeypatch.setattr(tier, "changed_paths", diff)
    monkeypatch.setattr(tier, "deep_suite", lambda changed, found, root: (picks or {}, whole))
    return tier.security_pick(tmp_path, "planted-base")


_EVERY = ["tests/test_guard_a.py", "tests/test_guard_b.py", "tests/test_guard_listed.py"]


def test_the_security_job_takes_the_listed_modules_and_the_closure_picks_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    picks = {"tests/test_guard_a.py": "closure", "tests/test_memory_deep.py": "a test of memory"}
    chosen, why = _pick(monkeypatch, tmp_path, ["src/personalclaw/memory/store.py"], picks)
    assert sorted(chosen) == sorted(
        ["tests/test_guard_a.py", "tests/test_guard_listed.py", tier.CLOSURE_RAIL]
    )
    assert why == ""


def test_the_listed_modules_are_in_every_security_list_even_when_nothing_is_reached(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chosen, _ = _pick(monkeypatch, tmp_path, ["docs/x.md"])
    assert sorted(chosen) == sorted(["tests/test_guard_listed.py", tier.CLOSURE_RAIL])


@pytest.mark.parametrize(
    ("changed", "whole", "reason"),
    [
        (SystemExit("tier: git merge-base planted-base failed"), "", "the pick failed"),
        (["notes/scratch.md"], "", "maps to no half"),
        (["uv.lock"], "uv.lock changed (uv.lock)", "uv.lock changed"),
        (RuntimeError("a graph that could not be read"), "", "the pick failed"),
    ],
    ids=["a base the checkout lacks", "an unmapped path", "a whole-tree path", "any error"],
)
def test_a_pick_that_cannot_be_trusted_runs_every_security_deep_module_never_the_listed_alone(
    changed: object, whole: str, reason: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    chosen, why = _pick(monkeypatch, tmp_path, changed, whole=whole)
    assert sorted(chosen) == sorted([*_EVERY, tier.CLOSURE_RAIL])
    assert reason in why


@pytest.mark.parametrize("shards", [2, 3])
def test_a_sharded_security_pick_gives_each_module_one_shard_whatever_else_the_pick_holds(
    monkeypatch: pytest.MonkeyPatch, shards: int
) -> None:
    """A late shard in the merge queue may read a newer base and pick less: a module's shard is
    fixed by the module alone, so the shards' picks together run each module once, and every
    shard holds a listed module while there are as many as shards. Two shards are security-deep's
    on Linux, three the macOS suite's."""
    gaps = {f"tests/test_gap_{i}.py": "planted" for i in range(3)}
    monkeypatch.setattr(security_gaps, "GAPS", gaps)
    rest = [f"tests/test_{c}.py" for c in "abcdefgh"]
    long_pick, short_pick = [*gaps, *rest], [*gaps, *rest[::3]]
    parts = [tier.security_shard(long_pick, k, shards) for k in range(1, shards + 1)]
    assert all(any(p in gaps for p in part) for part in parts)
    assert sorted(p for part in parts for p in part) == sorted(long_pick)
    for k in range(1, shards + 1):
        assert set(tier.security_shard(short_pick, k, shards)) <= set(parts[k - 1])
    with pytest.raises(ValueError):
        tier.security_shard(long_pick, shards + 1, shards)
