"""One plan per run from the diff (tools/ci/plan.py), over a planted catalogue and overrides.

Every case reads a catalogue and an areas file written here, never the tree's:
tests/rails/test_ci_plan_tree.py holds the real catalogue's rows.
"""

from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tools.ci import catalogue
from tools.ci import plan as planner
from tools.ci import workflows

pytestmark = pytest.mark.deep


_TEXT = """
[tier.merge]
jobs = [
  "rails", "python-suite", "python-suite-macos", "security", "security-deep", "docs-check", "web",
  "build", "sdk", "lint", "audit",
]

[[job]]
id = "rails"
tiers = ["change", "merge"]
inputs = ["src/", "tests/"]
external_inputs = []
toolchain = ["uv-sync"]
cache = ["uv"]
security = "ordinary"
timeout_min = 10
command = [{ argv = ["uv", "run", "pytest", "tests/rails"] }]

[[job]]
id = "python-suite"
tiers = ["merge"]
inputs = ["src/", "tests/"]
external_inputs = []
toolchain = ["uv-sync"]
cache = ["uv"]
security = "security"
timeout_min = 55
command = [{ argv = ["uv", "run", "pytest", "tests"] }]

[[job]]
id = "python-suite-macos"
tiers = ["merge"]
inputs = ["src/", "tests/"]
external_inputs = []
toolchain = ["uv-sync"]
cache = ["uv"]
security = "security"
platform = "macos-26"
timeout_min = 50
command = [{ argv = ["uv", "run", "pytest", "tests"] }]

[[job]]
id = "security"
tiers = ["merge"]
inputs = [":(glob)**"]
external_inputs = []
toolchain = ["uv-sync"]
cache = ["uv"]
security = "security"
timeout_min = 25
command = [{ argv = ["uv", "run", "pytest", "tests/security"] }]

[[job]]
id = "security-deep"
tiers = ["merge"]
inputs = [":(glob)**"]
external_inputs = []
toolchain = ["uv-sync"]
cache = ["uv"]
security = "security"
timeout_min = 25
command = [{ argv = ["uv", "run", "pytest", "tests/security"] }]

[[job]]
id = "docs-check"
tiers = ["change", "merge"]
inputs = ["docs/", ":(glob)*.md", ":(glob)web/**/*.md"]
external_inputs = []
toolchain = []
cache = []
security = "ordinary"
timeout_min = 5
command = [
  { argv = ["sh", "scripts/check_docs.sh"] },
  { argv = ["python3", "tools/check_links.py"] },
]

[[job]]
id = "web"
tiers = ["merge"]
inputs = ["web/", ":(exclude,glob)web/**/*.md"]
external_inputs = []
toolchain = []
cache = []
security = "ordinary"
timeout_min = 5
after = ["build"]
command = [{ argv = ["node", "e2e/check.mjs"], workdir = "web" }]

[[job]]
id = "build"
tiers = ["merge"]
inputs = ["package.json"]
external_inputs = []
toolchain = []
cache = []
security = "ordinary"
timeout_min = 5
command = [{ argv = ["npm", "run", "build"] }]

[[job]]
id = "sdk"
tiers = ["merge"]
inputs = ["src/sdk/"]
external_inputs = []
toolchain = []
cache = []
security = "ordinary"
timeout_min = 5
command = [{ argv = ["python3", "contract.py"], workdir = "scripts/sdk" }]

[[job]]
id = "lint"
tiers = ["merge"]
inputs = ["scripts/"]
external_inputs = []
toolchain = []
cache = []
security = "ordinary"
timeout_min = 5
command = [{ argv = ["python3", "-m", "flake8", "scripts"] }]

[[job]]
id = "audit"
tiers = ["merge"]
inputs = ["pyproject.toml"]
external_inputs = ["advisory-feed"]
toolchain = []
cache = []
security = "ordinary"
live = true
timeout_min = 5
command = [{ argv = ["python3", "-m", "tools.ci", "audit", "run"] }]
"""

#: The planted catalogue's overrides, as tools/ci/areas.toml holds them.
_AREAS = """
[[override]]
paths = ["README.md"]
jobs = ["build"]
reason = "the sdist must carry README.md, so a README change rebuilds the package"

[[override]]
paths = ["ci.yml"]
whole_tier = true
reason = "the file that defines the jobs: editing it re-runs all of them"
"""

#: The jobs a merge plan always holds: the rails, the four security jobs, and the live audit.
_FLOOR = {"rails", "python-suite", "python-suite-macos", "security", "security-deep", "audit"}
_MERGE = {
    "rails",
    "python-suite",
    "python-suite-macos",
    "security",
    "security-deep",
    "docs-check",
    "web",
    "build",
    "sdk",
    "lint",
    "audit",
}


def _cat(text: str = _TEXT) -> catalogue.Catalogue:
    return catalogue.load(text)


def _plan(paths, tier: str = "merge", text: str = _TEXT, areas: str = _AREAS, **kw):
    cat = _cat(text)
    return planner.plan(cat, tier, paths, overrides=catalogue.load_areas(areas, cat), **kw)


# ── what a diff selects ──────────────────────────────────────────────────────────────────────


def test_a_docs_diff_selects_its_job_and_the_floor_only() -> None:
    p = _plan(["docs/guide.md"])
    assert not p.full
    assert set(p.jobs) == _FLOOR | {"docs-check"}
    assert any("docs/guide.md" in r for r in p.reasons["docs-check"])


def test_a_jobs_after_is_planned_with_it() -> None:
    p = _plan(["web/src/App.tsx"])
    assert {"web", "build"} <= set(p.jobs) and "sdk" not in p.jobs
    assert any("after" in r for r in p.reasons["build"])


def test_a_declared_input_schedules_its_job() -> None:
    assert "sdk" in _plan(["src/sdk/channel.py"]).jobs
    assert "sdk" not in _plan(["src/app.py"]).jobs


def test_a_path_a_step_names_schedules_that_job() -> None:
    p = _plan(["scripts/check_docs.sh"])
    assert "docs-check" in p.jobs and not p.full
    assert any("a step runs it" in r for r in p.reasons["docs-check"])


def test_a_steps_workdir_is_part_of_the_path_it_runs() -> None:
    """sdk's step runs contract.py from scripts/sdk; its inputs (src/sdk/) do not reach it."""
    p = _plan(["scripts/sdk/contract.py"])
    assert "sdk" in p.jobs and not p.full
    assert any("a step runs it" in r for r in p.reasons["sdk"])


def test_a_script_a_steps_script_imports_schedules_that_job(tmp_path) -> None:
    (tmp_path / "scripts" / "sdk").mkdir(parents=True)
    (tmp_path / "scripts" / "sdk" / "contract.py").write_text("import json\nimport snapshot\n")
    (tmp_path / "scripts" / "sdk" / "snapshot.py").write_text("SIGNATURES = {}\n")
    p = _plan(["scripts/sdk/snapshot.py"], root=tmp_path)
    assert "sdk" in p.jobs and not p.full
    assert any("a step runs it" in r for r in p.reasons["sdk"])
    assert "sdk" not in _plan(["scripts/sdk/snapshot.py"]).jobs, "no root, so no import is read"


def test_a_path_only_a_step_names_is_unknown_and_plans_the_whole_tier() -> None:
    """A step schedules its job, but only a declared input makes a path known: docs-check's
    step runs tools/check_links.py, which no input other than the whole tree names."""
    p = _plan(["tools/check_links.py"])
    assert p.full and set(p.jobs) == _MERGE
    assert any("a step runs it" in r for r in p.reasons["docs-check"])
    assert any("named by no input but the whole tree" in r for r in p.full_reasons)


def test_an_after_chain_is_planned_to_its_end() -> None:
    """a needs b needs c, and c comes first in the catalogue, so one pass over it stops at b."""
    cat = _cat()
    sdk = cat.job("sdk")
    chain = (
        dataclasses.replace(sdk, id="c", inputs=("c/",), after=()),
        dataclasses.replace(sdk, id="b", inputs=("b/",), after=("c",)),
        dataclasses.replace(sdk, id="a", inputs=("a/",), after=("b",)),
    )
    longer = dataclasses.replace(cat, jobs=(*cat.jobs, *chain))
    p = planner.plan(longer, "merge", ["a/x.py"], overrides=())
    assert not p.full and {"a", "b", "c"} <= set(p.jobs)


def test_the_area_map_is_the_catalogue_so_an_input_edit_moves_the_plan() -> None:
    """Nothing is kept beside the catalogue: narrowing docs-check's inputs is all it takes for
    a Markdown page under web/ to stop scheduling it."""
    assert "docs-check" in _plan(["web/notes.md"]).jobs
    narrowed = _TEXT.replace(
        'inputs = ["docs/", ":(glob)*.md", ":(glob)web/**/*.md"]', 'inputs = ["docs/"]', 1
    )
    assert narrowed != _TEXT
    p = _plan(["web/notes.md"], text=narrowed)
    assert not p.full and "docs-check" not in p.jobs and "web" not in p.jobs


def test_an_excluded_path_leaves_its_job_out() -> None:
    p = _plan(["web/docs/notes.md"])
    assert not p.full and "web" not in p.jobs and "docs-check" in p.jobs


def test_an_override_adds_its_jobs_with_its_reason() -> None:
    p = _plan(["README.md"])
    assert "build" in p.jobs and "docs-check" in p.jobs and not p.full
    assert any("the sdist must carry README.md" in r for r in p.reasons["build"])


def test_a_whole_tier_override_plans_the_whole_tier() -> None:
    p = _plan(["ci.yml"])
    assert p.full and set(p.jobs) == _MERGE
    assert any("defines the jobs" in r for r in p.full_reasons)


#: A path of each kind the planted catalogue knows: an input's, an override's, a step's, none's.
_EVERY_KIND_OF_PATH = (
    ["README.md"],
    ["docs/a.md"],
    ["web/x.ts"],
    ["src/sdk/a.py"],
    ["ci.yml"],
    ["Makefile"],
    ["nowhere/new.txt"],
    ["tools/check_links.py"],
)


def test_overrides_only_add() -> None:
    for paths in _EVERY_KIND_OF_PATH:
        assert set(_plan(paths, areas="").jobs) <= set(_plan(paths).jobs), paths


@pytest.mark.parametrize(
    "paths", ['["Makefile"]', '[":(glob)**"]', '["*"]', '["?*"]', '[":(exclude)docs/"]']
)
def test_an_override_never_makes_a_path_known(paths) -> None:
    """An override adds its jobs, and only an input names a path: Makefile is no input's, so it
    still plans the whole tier, the override's job and reason in it, whatever the override
    reaches."""
    areas = (
        _AREAS
        + f'\n[[override]]\npaths = {paths}\njobs = ["build"]\n'
        + 'reason = "an override that reaches a path no input names"\n'
    )
    p = _plan(["Makefile"], areas=areas)
    assert p.full and set(p.jobs) == _MERGE, paths
    assert any("no input names" in r for r in p.reasons["build"]), p.reasons["build"]
    for kind_of_path in _EVERY_KIND_OF_PATH:
        assert set(_plan(kind_of_path).jobs) <= set(_plan(kind_of_path, areas=areas).jobs)


#: The job that runs `rails check`, with inputs no diff of these tests reaches.
_RAILS_CHECKS = """
[[job]]
id = "rails-checks"
tiers = ["change", "merge"]
inputs = ["ASSET_LICENSES.json"]
external_inputs = []
toolchain = ["uv-sync"]
cache = ["uv"]
security = "ordinary"
timeout_min = 10
command = [{ argv = ["uv", "run", "python", "-m", "tools.ci", "rails", "check"] }]
"""


@pytest.mark.parametrize(
    ("tier", "paths"),
    [("merge", ["docs/a.md"]), ("change", ["tests/rails/test_new_rail.py"])],
    ids=["a-docs-diff", "a-new-rail"],
)
def test_the_rails_own_check_is_planned_whatever_its_inputs(tier, paths) -> None:
    """`rails check` holds every rail to one leg of the rails job: it runs whenever the rails
    do, so a diff that adds a rail plans it even once its own inputs are narrowed."""
    text = _TEXT.replace('jobs = [\n  "rails",', 'jobs = [\n  "rails", "rails-checks",', 1)
    p = _plan(paths, tier=tier, text=text + _RAILS_CHECKS)
    assert not p.full and "rails-checks" in p.jobs, (p.jobs, p.full_reasons)
    assert p.reasons["rails-checks"] == ["the rails' own check always runs"]


def test_a_plan_holds_only_its_tiers_jobs() -> None:
    p = _plan(["web/src/App.tsx", "docs/a.md"], tier="change")
    assert set(p.jobs) == {"rails", "docs-check"}


def test_the_plan_keeps_the_catalogues_order() -> None:
    p = _plan(["web/x.ts", "docs/a.md", "src/sdk/a.py"])
    order = [j.id for j in _cat().tier("merge")]
    assert list(p.jobs) == [j for j in order if j in p.jobs]


# ── fail-safe: what the planner cannot read runs the whole tier ──────────────────────────────


@pytest.mark.parametrize(
    ("paths", "why"),
    [
        ([], "the diff is empty"),
        (["nowhere/new.txt"], "nowhere/new.txt is named by no input but the whole tree"),
        ([""], "cannot be read"),
        (["/etc/passwd"], "cannot be read"),
        (["../outside.py"], "cannot be read"),
        (["docs/a\nb.md"], "cannot be read"),
        (["docs/a.md", 3], "cannot be read"),
        (["docs/a.md\r"], "cannot be read"),
        (["docs/a.md\0src/x.py"], "cannot be read"),
        (["docs//a.md"], "cannot be read"),
        (["./docs/a.md"], "cannot be read"),
        (["docs/./a.md"], "cannot be read"),
        (["docs/a.md/"], "cannot be read"),
        (None, "the diff could not be read"),
    ],
    ids=[
        "empty",
        "unknown",
        "blank",
        "absolute",
        "parent",
        "newline",
        "not-a-string",
        "carriage-return",
        "nul",
        "double-slash",
        "dot-slash",
        "dot-part",
        "trailing-slash",
        "none",
    ],
)
def test_a_diff_it_cannot_read_plans_the_whole_tier(paths, why) -> None:
    p = _plan(paths)
    assert p.full and set(p.jobs) == _MERGE
    assert any(why in r for r in p.full_reasons), p.full_reasons


def test_one_unknown_path_outvotes_any_number_of_known_ones() -> None:
    p = _plan(["docs/a.md", "docs/b.md", "brand-new/thing.ts"])
    assert p.full and set(p.jobs) == _MERGE


def test_a_planner_error_plans_the_whole_tier(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("a bug in the matcher")

    monkeypatch.setattr(planner, "reaches", boom)
    p = _plan(["docs/a.md"])
    assert p.full and set(p.jobs) == _MERGE
    assert any("a bug in the matcher" in r for r in p.full_reasons)


def test_full_plans_the_whole_tier() -> None:
    p = _plan(["docs/a.md"], full=True)
    assert p.full and set(p.jobs) == _MERGE
    assert p.full_reasons == ("the run asked for the whole tier (--full)",)


def test_an_unknown_paths_reason_says_what_would_have_named_it() -> None:
    p = _plan(["nowhere/new.txt"])
    assert p.full_reasons == ("nowhere/new.txt is named by no input but the whole tree",)


@pytest.mark.parametrize(
    ("tier", "why"),
    [
        ("Merge", "'Merge' is not a tier"),
        ("nightly", "'nightly' is not a tier"),
        ("weekly", "the weekly tier has no job"),
    ],
)
def test_a_tier_the_catalogue_has_no_job_in_is_refused(tier, why) -> None:
    """A plan of a tier with no job would run nothing; one with a misspelled name, too."""
    with pytest.raises(ValueError, match=why):
        _plan(["docs/a.md"], tier=tier)


def test_a_security_or_live_job_is_never_selected_out() -> None:
    for paths in (["docs/a.md"], ["web/x.ts"], ["README.md"]):
        assert _FLOOR <= set(_plan(paths).jobs), paths


# ── the matcher agrees with git ──────────────────────────────────────────────────────────────

_FILES = (
    "src/x.py src/a/y.py src/a/b/z.py src/z.py docs/d.md README.md src/a/R.md "
    ".github/workflows/ci.yml .github/workflows/other.yml tests/t.py top.txt web/e2e/a.spec.ts "
    "harness x[1].txt x1.txt a-b.txt a^b.txt"
).split()

_SPECS = [
    [":(glob)**"],
    [":(glob)src"],
    [":(glob)src/*"],
    [":(glob)src/**"],
    [":(glob)*.md"],
    [":(glob)**/*.md"],
    ["src"],
    ["src/"],
    ["src/a/"],
    ["*.md"],
    ["src/*"],
    [":(literal)src"],
    [":(icase)SRC/x.py"],
    [":/src/a"],
    [":(glob)src/a/**/z.py"],
    [":(glob)**", ":(exclude,glob).github/**", ":(exclude,glob)*.md"],
    [":(exclude,glob)src/**"],
    [":(glob)**", ":!docs/", ":^tests/"],
    ["web/e2e/a.spec.ts"],
    # A folder spec names no file of its name; git compares every spec as a literal path first.
    ["top.txt/"],
    ["harness/"],
    [":(glob)**", ":(exclude)harness/"],
    ["x[1].txt"],
    [":(glob)x[1].txt"],
    [":(literal)x[1].txt"],
    # A negated class: git reads ! and ^ alike, and under :(glob) a class never matches a /.
    ["a[^^]b.txt"],
    ["a[!-]b.txt"],
    [":(glob)a[^^]b.txt"],
    [":(glob)src/[!x]*"],
    ["src/[ax]*"],
    [":(glob)src[!x]a/*"],
    ["src[!x]a/*"],
    [":(glob)src?a/*"],
    ["src?a/*"],
    # Without :(glob), every run of * crosses folders and ** is no folder rule.
    ["src/**/z.py"],
    ["src/a**"],
    ["*"],
    ["?*"],
    [":(glob)**/*"],
    [":(glob)*"],
    [":(icase)*.MD"],
    [":(icase,glob)**/*.MD"],
    [":(icase,literal)SRC/X.PY"],
    [":(glob)**", ":(exclude,icase)SRC/"],
    [":(top)src"],
    [":/:src/a"],
    [":(glob)**", ":!:docs"],
    # An empty path is the whole tree. (An exclude of every path is refused: git versions read
    # `src/ :!` and `src/ :(exclude,glob)**` otherwise.)
    [":/"],
    [":(top)"],
    [":(glob)"],
]


def test_every_form_the_matcher_is_held_to_is_one_the_catalogue_accepts() -> None:
    for specs in _SPECS:
        for spec in specs:
            assert catalogue.pathspec_fault(spec) is None, spec


@pytest.mark.parametrize(
    ("spec", "fault"),
    [
        (".", "normal form"),
        ("./", "normal form"),
        ("./src", "normal form"),
        ("src/./a", "normal form"),
        ("src/.", "normal form"),
        ("src//a", "normal form"),
        ("src//", "normal form"),
        (":(top).", "normal form"),
        (":(top)./src", "normal form"),
        (":(literal,glob)src", "literal and glob"),
        ("src\\*", "backslash"),
        ("x[1.txt", "never closes"),
        (":(glob)src/[a/b]", "a / in a class"),
        ("src/[[:alpha:]]*", "character class"),
        # An exclude of every path: git 2.54 excludes everything by `src/ :!`, 2.55 nothing.
        (":(exclude,glob)**", "git versions read otherwise"),
        (":(glob,exclude)**", "git versions read otherwise"),
        (":(exclude,icase,glob)**", "git versions read otherwise"),
        (":(exclude,glob)**/*", "git versions read otherwise"),
        (":!", "git versions read otherwise"),
        (":^", "git versions read otherwise"),
        (":!:", "git versions read otherwise"),
        (":(exclude)", "git versions read otherwise"),
        (":(exclude)*", "git versions read otherwise"),
        (":!?*", "git versions read otherwise"),
        (":(exclude,top)", "git versions read otherwise"),
    ],
)
def test_a_pathspec_git_reads_otherwise_than_the_matcher_is_refused(spec, fault) -> None:
    """git reads . and ./src as the tree and src, but :(top). as nothing: the loader takes each
    path in its one normal form, and no wildcard the matcher would read otherwise than git."""
    got = catalogue.pathspec_fault(spec)
    assert got is not None and fault in got, (spec, got)


def _with_build_inputs(*inputs: str) -> catalogue.Catalogue:
    cat = _cat()
    build = dataclasses.replace(cat.job("build"), inputs=inputs)
    return dataclasses.replace(cat, jobs=tuple(build if j.id == "build" else j for j in cat.jobs))


@pytest.mark.parametrize(
    "spec", [":(glob)**", ":/", ":(top)", ":(glob)", "*", "?*", ":(glob)**/*", ":(icase)*"]
)
def test_an_input_of_the_whole_tree_names_no_path_however_it_is_spelled(spec) -> None:
    """build declares a whole-tree input: it is scheduled by any path, and makes none known."""
    whole = _with_build_inputs(spec)
    p = planner.plan(whole, "merge", ["nowhere/new.txt"], overrides=())
    assert p.full and set(p.jobs) == _MERGE, spec
    assert planner.whole_tree(spec), spec
    assert "build" in planner.plan(whole, "merge", ["docs/a.md"], overrides=()).jobs, spec


@pytest.mark.parametrize("spec", [":!", ":(exclude)*"])
def test_an_exclude_of_the_whole_tree_names_no_path_either(spec) -> None:
    """An exclude names the paths a job skips; one that skips every path names none."""
    cat = _with_build_inputs("src/sdk/", spec)
    p = planner.plan(cat, "merge", ["nowhere/new.txt"], overrides=())
    assert p.full and set(p.jobs) == _MERGE, spec
    assert not planner.whole_tree(spec), spec


def _git(repo: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    done = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, env=env, check=True
    )
    return done.stdout


@pytest.fixture(scope="module")
def _listed_tree(tmp_path_factory) -> Path:
    """:data:`_FILES` in a repository of their own, made once for every case below: each case asks
    git for one listing, so its work is one ``git ls-files`` however loaded the machine is. Fifty
    listings in one test took longer than the 30 s cap on a machine at a 1-minute load of 40."""
    tree = tmp_path_factory.mktemp("ls-files-tree")
    for rel in _FILES:
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        (tree / rel).write_text("x\n")
    _git(tree, "init", "-q")
    _git(tree, "add", "-A")
    return tree


@pytest.mark.parametrize("specs", _SPECS, ids=[" ".join(s) for s in _SPECS])
def test_reaches_matches_what_git_ls_files_selects(_listed_tree: Path, specs: list[str]) -> None:
    want = set(_git(_listed_tree, "ls-files", "--", *specs).splitlines())
    got = {f for f in _FILES if planner.reaches(tuple(specs), f)}
    assert got == want, specs


# ── the rails floor ──────────────────────────────────────────────────────────────────────────


def _rails_legs(minutes: object, conclusion: str = "success") -> str:
    """The three legs as a history's jobs JSON, by matrix key: the first at *minutes* (spelled
    as given), the other two at 1."""
    return ", ".join(
        (
            json.dumps({"name": f"rails ({n}/3)", "conclusion": conclusion, "minutes": 1.0})
            if n > 1
            else f'{{"name": "rails ({n}/3)", "conclusion": "{conclusion}", "minutes": {minutes}}}'
        )
        for n in (1, 2, 3)
    )


def _history(folder: Path, run_id: int, workflow: str, rails: float, conclusion: str) -> None:
    """A run of *workflow* whose rails legs end at *rails* minutes with *conclusion*."""
    legs = json.loads(f"[{_rails_legs(rails, conclusion)}]")
    head = {
        "kind": "run",
        "run_id": run_id,
        "workflow": workflow,
        "jobs": [*legs, {"name": "lint", "conclusion": "success", "minutes": 1.0}],
    }
    test = {"kind": "test", "test": "tests/test_x.py::test_it"}
    lines = [json.dumps(head), json.dumps(test)]
    (folder / f"history-{run_id}-1.jsonl").write_text("\n".join(lines) + "\n")


def _head(folder: Path, run_id: int, head: str) -> None:
    (folder / f"history-{run_id}-1.jsonl").write_text(head + "\n")


def test_the_rails_floor_is_the_median_of_cis_recorded_rails_runs(tmp_path) -> None:
    """The median, not the mean (14.5 here), of merge.yml's passing rails runs alone: not
    breadth's, not a cancelled one, not ci.yml's (#3915 deleted it), not a test line's."""
    _history(tmp_path, 1, "merge.yml", 6.0, "success")
    _history(tmp_path, 2, "merge.yml", 30.0, "success")
    _history(tmp_path, 3, "merge.yml", 7.5, "success")
    _history(tmp_path, 4, "breadth.yml", 99.0, "success")
    _history(tmp_path, 5, "merge.yml", 1.0, "cancelled")
    _history(tmp_path, 8, "ci.yml", 2.0, "success")
    legs = _rails_legs(2)
    _head(tmp_path, 6, '{"kind": "test", "workflow": "merge.yml", "jobs": [%s]}' % legs)
    _head(
        tmp_path, 7, '{"kind": "run", "workflow": "merge.yml", "jobs": [%s]}' % _rails_legs("true")
    )
    assert planner.rails_floor(tmp_path) == {"minutes": 7.5, "runs": 3}


@pytest.mark.parametrize(
    "head",
    [
        '{"kind": "run", "workflow": "merge.yml", "jobs": 5}',
        '{"kind": "run", "workflow": "merge.yml", "jobs": true}',
        '{"kind": "run", "workflow": "merge.yml", "jobs": {"rails": 3}}',
        '{"kind": "run", "workflow": "merge.yml", "jobs": [5, "rails", null]}',
        "[1, 2]",
        '{"kind": "run", "workflow": "merge.yml", "jobs": [%s]}' % _rails_legs("NaN"),
        '{"kind": "run", "workflow": "merge.yml", "jobs": [%s]}' % _rails_legs("Infinity"),
        '{"kind": "run", "workflow": "merge.yml", "jobs": [%s]}' % _rails_legs(-3),
    ],
    ids=[
        "jobs-int",
        "jobs-bool",
        "jobs-table",
        "job-not-table",
        "not-a-table",
        "nan",
        "inf",
        "neg",
    ],
)
def test_a_history_head_it_cannot_measure_from_is_skipped(tmp_path, head) -> None:
    _history(tmp_path, 1, "merge.yml", 6.0, "success")
    _head(tmp_path, 2, head)
    assert planner.rails_floor(tmp_path) == {"minutes": 6.0, "runs": 1}
    p = _plan(["docs/a.md"], history=tmp_path)
    assert not p.full and p.rails_floor == {"minutes": 6.0, "runs": 1}


def test_a_history_the_floor_cannot_be_read_from_plans_anyway(tmp_path, monkeypatch) -> None:
    def broken(_folder):
        raise RuntimeError("a bug in the floor")

    monkeypatch.setattr(planner, "rails_floor", broken)
    p = _plan(["docs/a.md"], history=tmp_path)
    assert not p.full and p.rails_floor == planner.NOT_MEASURED


@pytest.mark.parametrize("where", ["missing", "empty"])
def test_with_no_recorded_runs_the_floor_is_not_measured(tmp_path, where) -> None:
    folder = tmp_path / "history"
    if where == "empty":
        folder.mkdir()
    assert planner.rails_floor(folder) == planner.NOT_MEASURED
    assert planner.rails_floor(None) == planner.NOT_MEASURED


def test_every_plan_reports_the_floor() -> None:
    assert _plan(["docs/a.md"]).rails_floor == planner.NOT_MEASURED
    assert _plan([]).rails_floor == planner.NOT_MEASURED


def _legs(
    folder: Path, run_id: int, *legs: tuple[str, str, float], workflow: str = workflows.MERGE
) -> None:
    jobs = [{"name": n, "conclusion": c, "minutes": m} for n, c, m in legs]
    _head(folder, run_id, json.dumps({"kind": "run", "workflow": workflow, "jobs": jobs}))


#: The three legs, passing, in minutes, by matrix key as merge.yml names them.
def _three(first: float, second: float, third: float) -> tuple[tuple[str, str, float], ...]:
    return (
        ("rails (1/3)", "success", first),
        ("rails (2/3)", "success", second),
        ("rails (3/3)", "success", third),
    )


#: The same legs as the deleted ci.yml's matrix named them.
def _numbered(first: float, second: float, third: float) -> tuple[tuple[str, str, float], ...]:
    return tuple(
        (f"rails ({n})", c, m) for n, (_, c, m) in enumerate(_three(first, second, third), 1)
    )


def test_the_floor_reads_the_rails_job_as_three_legs() -> None:
    # merge.yml names each leg by its matrix key, as run-job keys its record.
    assert planner.FLOOR_MATRIX_LEGS == ("rails (1/3)", "rails (2/3)", "rails (3/3)")


def test_the_floor_reads_the_workflow_a_push_to_main_runs_in() -> None:
    assert planner.FLOOR_WORKFLOWS == workflows.MAIN_PUSH == (workflows.MERGE,)


@pytest.mark.parametrize(
    ("workflow", "legs"),
    [
        pytest.param(workflows.MERGE, _numbered(6.0, 5.0, 4.0), id="ci.yml's names in merge.yml"),
        pytest.param("ci.yml", _three(6.0, 5.0, 4.0), id="a run of the deleted ci.yml"),
        pytest.param("ci.yml", (("rails", "success", 6.0),), id="ci.yml's one rails job"),
        pytest.param(
            workflows.MERGE,
            _three(6.0, 5.0, 4.0)[:2] + (("rails (3)", "success", 4.0),),
            id="both names in one run",
        ),
        pytest.param(workflows.FEEDBACK, _three(6.0, 5.0, 4.0), id="pr.yml's run"),
    ],
)
def test_a_run_whose_legs_are_not_its_workflows_measures_nothing(tmp_path, workflow, legs) -> None:
    _legs(tmp_path, 1, *legs, workflow=workflow)
    assert planner.rails_floor(tmp_path) == planner.NOT_MEASURED


def test_a_run_in_legs_floor_is_its_slowest_leg(tmp_path) -> None:
    """The rails end when the slowest leg ends: 6, 4 and 5 is a 6-minute run, never 4 or 15."""
    _legs(tmp_path, 1, *_three(6.0, 4.0, 5.0))
    _legs(tmp_path, 2, *_three(5.0, 5.5, 3.0))
    _legs(tmp_path, 3, *_three(9.0, 1.0, 1.0))
    assert planner.rails_floor(tmp_path) == {"minutes": 6.0, "runs": 3}


@pytest.mark.parametrize(
    "legs",
    [
        _three(6.0, 4.0, 5.0)[:2] + (("rails (3/3)", "cancelled", 10.3),),
        _three(6.0, float("nan"), 5.0),
    ],
    ids=["a-leg-cut-off", "a-leg-unmeasured"],
)
def test_a_run_with_a_leg_that_did_not_pass_measures_nothing(tmp_path, legs) -> None:
    """A run whose other leg was cut off at the cap did not finish its rails in 6 minutes."""
    _legs(tmp_path, 1, *legs)
    assert planner.rails_floor(tmp_path) == planner.NOT_MEASURED


#: Runs whose rails jobs are not exactly the three legs, each once.
_NOT_THE_LEGS = {
    "only leg 1": (("rails (1/3)", "success", 6.0),),
    "legs 1 and 2, as the two halves were": _three(6.0, 5.0, 4.0)[:2],
    "legs 1 and 3": (_three(6.0, 5.0, 4.0)[0], _three(6.0, 5.0, 4.0)[2]),
    "leg 1 twice": _three(6.0, 5.0, 4.0) + (("rails (1/3)", "success", 5.0),),
    "a fourth leg": _three(6.0, 5.0, 4.0) + (("rails (4/4)", "success", 4.0),),
    "the whole job beside the legs": (("rails", "success", 9.0), *_three(6.0, 5.0, 4.0)),
    "the whole job alone, as ci.yml ran it before the legs": (("rails", "success", 6.0),),
    "the whole job twice": (("rails", "success", 6.0), ("rails", "success", 5.0)),
}


@pytest.mark.parametrize("legs", list(_NOT_THE_LEGS.values()), ids=list(_NOT_THE_LEGS))
def test_a_run_missing_a_leg_measures_nothing(tmp_path, legs) -> None:
    """A run whose history lacks a leg, or names one twice, does not say when its rails ended."""
    _legs(tmp_path, 1, *legs)
    assert planner.rails_floor(tmp_path) == planner.NOT_MEASURED


@pytest.mark.parametrize(
    "name",
    [
        "rails-checks",
        "rails (x)",
        "rails (1",
        "rails (12",
        "rails (1)x",
        "rails ()",
        "rails-macos (1)",
    ],
)
def test_a_job_that_is_not_a_rails_leg_is_not_read_as_one(tmp_path, name) -> None:
    """Beside the three legs, a job named like one is another job: neither a further leg that
    voids the run nor a slower leg."""
    _legs(tmp_path, 1, *_three(6.0, 4.0, 5.0), (name, "success", 9.0))
    assert planner.rails_floor(tmp_path) == {"minutes": 6.0, "runs": 1}
    _legs(tmp_path, 1, (name, "success", 3.0))
    assert planner.rails_floor(tmp_path) == planner.NOT_MEASURED


# ── the command ──────────────────────────────────────────────────────────────────────────────


def _command(*args: str, stdin: str = "docs/a.md\n") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tools.ci", "plan", *args],
        capture_output=True,
        text=True,
        input=stdin,
        cwd=Path(__file__).resolve().parents[1],
    )


def _cli(tmp_path: Path, *args: str, paths: str = "docs/a.md\n") -> tuple[int, str]:
    cat = tmp_path / "catalogue.toml"
    cat.write_text(_TEXT)
    (tmp_path / "areas.toml").write_text(_AREAS)
    listed = tmp_path / "changed.txt"
    listed.write_text(paths)
    done = _command("merge", "--catalogue", str(cat), "--paths", str(listed), *args)
    return done.returncode, done.stdout


def test_the_command_prints_the_plan_as_json(tmp_path) -> None:
    code, out = _cli(tmp_path)
    assert code == 0
    data = json.loads(out)
    assert set(data) == {"tier", "full", "jobs", "reasons", "full_reasons", "rails_floor"}
    assert set(data["jobs"]) == _FLOOR | {"docs-check"} and data["full"] is False
    assert data["rails_floor"] == planner.NOT_MEASURED


def test_the_command_plans_the_whole_tier_for_an_empty_list(tmp_path) -> None:
    code, out = _cli(tmp_path, paths="")
    assert code == 0 and json.loads(out)["full"] is True


@pytest.mark.parametrize("listed", ["missing", "not-utf-8"])
def test_the_command_plans_the_whole_tier_for_a_list_it_cannot_read(tmp_path, listed) -> None:
    code, _ = _cli(tmp_path)
    assert code == 0
    paths = tmp_path / "unreadable.txt"
    if listed == "not-utf-8":
        paths.write_bytes(b"docs/\xff.md\n")
    done = _command("merge", "--catalogue", str(tmp_path / "catalogue.toml"), "--paths", str(paths))
    data = json.loads(done.stdout)
    assert done.returncode == 0 and data["full"] is True
    assert data["full_reasons"] == ["the diff could not be read"]


def test_the_command_reads_a_nul_separated_list(tmp_path) -> None:
    code, out = _cli(tmp_path, "-z", paths="docs/a.md\0src/sdk/b.py\0")
    assert code == 0 and "sdk" in json.loads(out)["jobs"]


def test_the_command_with_full_plans_the_whole_tier(tmp_path) -> None:
    code, out = _cli(tmp_path, "--full")
    assert code == 0 and json.loads(out)["full"] is True


# ── a push to main whose tree a pull request's run tested ───────────────────────────────────

#: The scaffold with the jobs a push runs whatever the tree check answers.
_TESTED_TEXT = _TEXT.replace(
    '  "build", "sdk", "lint", "audit",\n]\n',
    '  "build", "sdk", "lint", "audit",\n]\n'
    'every_push = ["audit", "security", "security-deep"]\n',
    1,
)


def test_a_tested_push_plans_only_the_jobs_every_push_runs() -> None:
    cat = _cat(_TESTED_TEXT)
    p = planner.plan(cat, "merge", ["src/x.py"], overrides=(), tested=True)
    assert p.full is False
    # In the tier's order, whatever the diff: the tree check, not the paths, chose them.
    want = {"audit", "security", "security-deep"}
    assert p.jobs == tuple(j.id for j in cat.tier("merge") if j.id in want)
    assert all("whatever the tree check answers" in why[0] for why in p.reasons.values())


def test_a_tested_push_with_no_every_push_list_runs_the_whole_tier() -> None:
    p = planner.plan(_cat(), "merge", ["src/x.py"], overrides=(), tested=True)
    assert p.full is True and set(p.jobs) == _MERGE
    assert "names no every_push list" in p.full_reasons[0]


def test_a_tested_push_brings_the_jobs_its_jobs_wait_for() -> None:
    # web waits for build's output: a push that runs web runs build before it.
    cat = _cat(
        _TESTED_TEXT.replace(
            'every_push = ["audit", "security", "security-deep"]',
            'every_push = ["security", "security-deep", "web"]',
        )
    )
    assert cat.job("web").after == ("build",)
    p = planner.plan(cat, "merge", None, overrides=(), tested=True)
    assert set(p.jobs) == {"security", "security-deep", "web", "build"}
    assert p.reasons["build"] == ["after: web uses its output"]


@pytest.mark.parametrize(
    ("tier", "full", "why"),
    [("change", False, "a push to main's merge tier"), ("merge", True, "with --full")],
)
def test_tested_is_refused_off_the_merge_tier_or_with_full(tier: str, full: bool, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        planner.plan(_cat(_TESTED_TEXT), tier, None, overrides=(), full=full, tested=True)


def test_the_command_with_tested_plans_only_the_jobs_every_push_runs(tmp_path) -> None:
    cat = tmp_path / "catalogue.toml"
    cat.write_text(_TESTED_TEXT)
    (tmp_path / "areas.toml").write_text(_AREAS)
    listed = tmp_path / "changed.txt"
    listed.write_text("src/x.py\n")
    done = _command(
        "merge", "--catalogue", str(cat), "--paths", str(listed), "--tested", "--outputs"
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines()[:2] == [
        "full=false",
        'jobs=["security","security-deep","audit"]',
    ]
    both = _command("merge", "--catalogue", str(cat), "--paths", str(listed), "--tested", "--full")
    assert both.returncode == 2 and "with --full" in both.stderr


@pytest.mark.parametrize(
    "paths", ["docs/a.md\r\nsrc/x.py\r\n", "docs/a.md\0src/x.py\n"], ids=["crlf", "nul"]
)
def test_the_command_plans_the_whole_tier_for_a_list_it_cannot_split(tmp_path, paths) -> None:
    code, out = _cli(tmp_path, paths=paths)
    assert code == 0 and json.loads(out)["full"] is True


@pytest.mark.parametrize(
    ("tier", "why"), [("Merge", "'Merge' is not a tier"), ("weekly", "the weekly tier has no job")]
)
def test_the_command_exits_2_on_a_tier_with_no_job(tmp_path, tier, why) -> None:
    cat = tmp_path / "catalogue.toml"
    cat.write_text(_TEXT)
    (tmp_path / "areas.toml").write_text(_AREAS)
    done = _command(tier, "--catalogue", str(cat))
    assert done.returncode == 2 and done.stdout == "", (done.returncode, done.stdout)
    assert why in done.stderr


@pytest.mark.parametrize("minutes", ["NaN", "Infinity", "-Infinity"])
def test_the_command_prints_strict_json_whatever_the_history(tmp_path, minutes) -> None:
    history = tmp_path / "history"
    history.mkdir()
    _head(
        history, 1, '{"kind": "run", "workflow": "merge.yml", "jobs": [%s]}' % _rails_legs(minutes)
    )
    code, out = _cli(tmp_path, "--history", str(history))
    assert code == 0
    data = json.loads(out, parse_constant=lambda c: pytest.fail(f"not strict JSON: {c}"))
    assert data["rails_floor"] == planner.NOT_MEASURED


@pytest.mark.parametrize("jobs", ["5", "true", "[5]"])
def test_the_command_plans_on_a_history_it_cannot_read(tmp_path, jobs) -> None:
    history = tmp_path / "history"
    history.mkdir()
    _head(history, 1, '{"kind": "run", "workflow": "merge.yml", "jobs": %s}' % jobs)
    code, out = _cli(tmp_path, "--history", str(history))
    assert code == 0 and json.loads(out)["rails_floor"] == planner.NOT_MEASURED


def test_the_command_exits_2_on_a_catalogue_it_cannot_read(tmp_path) -> None:
    bad = tmp_path / "bad.toml"
    bad.write_text("not toml [[[")
    done = _command("merge", "--catalogue", str(bad))
    assert done.returncode == 2 and done.stdout == ""


def test_the_command_reads_the_overrides_beside_the_catalogue(tmp_path) -> None:
    code, out = _cli(tmp_path, paths="ci.yml\n")
    assert code == 0 and json.loads(out)["full"] is True
    other = tmp_path / "elsewhere.toml"
    other.write_text("")
    code, out = _cli(tmp_path, "--areas", str(other), paths="ci.yml\n")
    assert code == 0 and json.loads(out)["full"] is True, "ci.yml is no input's, so unknown"
    assert json.loads(out)["full_reasons"] == ["ci.yml is named by no input but the whole tree"]


# ── main's overrides hold whatever the tree under test says: the union ───────────────────────

#: The planted pull request's areas file: main's whole-tier override for ci.yml dropped.
_DROPPED = _AREAS.split('[[override]]\npaths = ["ci.yml"]')[0]
#: The planted pull request's catalogue: ci.yml named by an input, so the path is known and,
#: without main's override, planned narrowly.
_KNOWN = _TEXT.replace('inputs = ["package.json"]', 'inputs = ["package.json", "ci.yml"]', 1)


def _main_copy(tmp_path: Path, areas: str = _AREAS) -> Path:
    """Main's catalogue and areas file, in a folder of their own: the trusted copy."""
    main = tmp_path / "main"
    main.mkdir()
    (main / "catalogue.toml").write_text(_TEXT)
    (main / "areas.toml").write_text(areas)
    return main / "areas.toml"


def _pull_request(tmp_path: Path, text: str = _KNOWN, areas: str = _DROPPED) -> list[str]:
    cat = tmp_path / "catalogue.toml"
    cat.write_text(text)
    (tmp_path / "areas.toml").write_text(areas)
    listed = tmp_path / "changed.txt"
    listed.write_text("ci.yml\n")
    return ["merge", "--catalogue", str(cat), "--paths", str(listed)]


def test_a_pull_request_that_drops_a_whole_tier_override_still_plans_the_whole_tier(
    tmp_path,
) -> None:
    """The planted pull request drops main's whole-tier override for ci.yml and names ci.yml by
    an input. Read alone, its own files plan a narrow set; with main's areas file trusted,
    main's override plans the whole tier, under main's reason."""
    assert "ci.yml" not in _DROPPED and "README.md" in _DROPPED and _KNOWN != _TEXT
    argv = _pull_request(tmp_path)
    alone = _command(*argv)
    assert alone.returncode == 0 and json.loads(alone.stdout)["full"] is False, alone.stdout
    trusted = _main_copy(tmp_path)
    done = _command(*argv, "--trusted-areas", str(trusted))
    data = json.loads(done.stdout)
    assert done.returncode == 0 and data["full"] is True and set(data["jobs"]) == _MERGE
    assert any("main's tools/ci/areas.toml" in r for r in data["full_reasons"]), data
    outputs = _command(*argv, "--trusted-areas", str(trusted), "--outputs")
    assert outputs.stdout.splitlines()[0] == "full=true", outputs.stdout


def test_a_pull_request_that_keeps_the_override_plans_as_before(tmp_path) -> None:
    """Either copy saying whole-tier is enough; both saying so plans the same whole tier, its
    reason listed once for each copy."""
    argv = _pull_request(tmp_path, areas=_AREAS)
    done = _command(*argv, "--trusted-areas", str(_main_copy(tmp_path)))
    data = json.loads(done.stdout)
    assert done.returncode == 0 and data["full"] is True and set(data["jobs"]) == _MERGE
    why = "ci.yml: the file that defines the jobs: editing it re-runs all of them"
    assert data["full_reasons"] == [why, f"{why} (main's tools/ci/areas.toml)"], data


def test_main_adds_every_override_it_holds(tmp_path) -> None:
    """The overrides in force are the union: main's job-adding override comes too, read against
    main's catalogue and checked against the tree's, each reason marked main's."""
    trusted = _main_copy(tmp_path)
    added = planner.trusted_overrides(trusted, _cat())
    assert [(o.paths, o.jobs, o.whole_tier) for o in added] == [
        (("README.md",), ("build",), False),
        (("ci.yml",), (), True),
    ]
    assert all("main's tools/ci/areas.toml" in o.reason for o in added)
    code, out = _cli(tmp_path, "--trusted-areas", str(trusted), paths="docs/a.md\n")
    assert code == 0 and json.loads(out)["full"] is False, "a path main names no override for"


def test_the_pull_requests_own_override_still_counts_beside_mains(tmp_path) -> None:
    """The union's other half: an override only the pull request's areas file holds still adds
    its job, for its own reason, once main's copy is trusted (plan JSON and --outputs)."""
    own = '[[override]]\npaths = ["docs/a.md"]\njobs = ["lint"]\nreason = "the tree adds lint"\n'
    trusted = _main_copy(tmp_path)
    argv = _pull_request(tmp_path, text=_TEXT, areas=_AREAS)
    (tmp_path / "changed.txt").write_text("docs/a.md\n")
    without = json.loads(_command(*argv, "--trusted-areas", str(trusted)).stdout)
    assert not without["full"] and "lint" not in without["jobs"], "lint is the override's alone"
    (tmp_path / "areas.toml").write_text(_AREAS + "\n" + own)
    done = _command(*argv, "--trusted-areas", str(trusted))
    data = json.loads(done.stdout)
    assert done.returncode == 0 and not data["full"] and "lint" in data["jobs"], done.stderr
    assert data["reasons"]["lint"] == ["docs/a.md: the tree adds lint"], data
    outputs = _command(*argv, "--trusted-areas", str(trusted), "--outputs").stdout.splitlines()
    assert outputs[0] == "full=false" and "lint" in json.loads(outputs[1].removeprefix("jobs="))


def test_a_pull_request_that_drops_a_job_adding_override_still_plans_that_job(tmp_path) -> None:
    """The planted pull request drops main's README.md override, which adds build: read alone
    its own files leave build out; with main's copy trusted, build is planned for main's
    reason."""
    no_readme = _AREAS.split('[[override]]\npaths = ["README.md"]')[0] + (
        "[[override]]" + _AREAS.split("[[override]]")[2]
    )
    assert "README.md" not in no_readme and "ci.yml" in no_readme
    argv = _pull_request(tmp_path, text=_TEXT, areas=no_readme)
    (tmp_path / "changed.txt").write_text("README.md\n")
    alone = json.loads(_command(*argv).stdout)
    assert not alone["full"] and "build" not in alone["jobs"], alone
    done = json.loads(_command(*argv, "--trusted-areas", str(_main_copy(tmp_path))).stdout)
    assert not done["full"] and "build" in done["jobs"], done
    assert any("main's tools/ci/areas.toml" in r for r in done["reasons"]["build"]), done


@pytest.mark.parametrize(
    "jobs",
    [("build",), ("sdk", "build"), ("build", "sdk")],
    ids=["its one job", "the second of its two", "the first of its two"],
)
def test_a_job_main_adds_that_the_tree_dropped_plans_the_whole_tier(tmp_path, jobs) -> None:
    """The pull request removes a job main's override adds, and the override with it: the job
    it promised can no longer be named, so its paths run the whole tier, however many other
    jobs the override adds and wherever the lost one stands among them."""
    main_areas = _AREAS.replace('jobs = ["build"]', f"jobs = {json.dumps(list(jobs))}", 1)
    assert f"jobs = {json.dumps(list(jobs))}" in main_areas
    assert '"build", "sdk", "lint"' in _TEXT
    no_build = _TEXT.replace('"build", "sdk", "lint"', '"sdk", "lint"', 1)
    cut = no_build.index('[[job]]\nid = "build"')
    no_build = no_build[:cut] + no_build[no_build.index("[[job]]", cut + 1) :]
    no_build = no_build.replace('after = ["build"]\n', "", 1)
    no_build = no_build.replace('inputs = ["src/sdk/"]', 'inputs = ["src/sdk/", "README.md"]', 1)
    assert 'id = "build"' not in no_build
    argv = _pull_request(tmp_path, text=no_build, areas=_DROPPED.split("[[override]]")[0])
    (tmp_path / "changed.txt").write_text("README.md\n")
    assert json.loads(_command(*argv).stdout)["full"] is False
    done = _command(*argv, "--trusted-areas", str(_main_copy(tmp_path, main_areas)))
    data = json.loads(done.stdout)
    assert done.returncode == 0 and data["full"] is True, done.stderr
    assert any("adds build, which this catalogue does not have" in r for r in data["full_reasons"])


def test_main_is_read_against_its_own_catalogue(tmp_path) -> None:
    """The pull request renames a job main's areas file names. Main's file is read against
    main's catalogue, so the rename can neither make it unreadable nor void its whole tier."""
    renamed = _KNOWN.replace('"build"', '"build-wheel"')
    assert 'id = "build-wheel"' in renamed
    argv = _pull_request(tmp_path, text=renamed, areas=_DROPPED.replace('"build"', '"build-wheel"'))
    assert json.loads(_command(*argv).stdout)["full"] is False
    done = _command(*argv, "--trusted-areas", str(_main_copy(tmp_path)))
    assert done.returncode == 0 and json.loads(done.stdout)["full"] is True, done.stderr


#: The planted pull request's catalogue: the live audit dropped, from its entry and the merge list.
_NO_AUDIT = _TEXT[: _TEXT.index('[[job]]\nid = "audit"')].replace('"lint", "audit",', '"lint",', 1)


def test_a_catalogue_main_refuses_plans_nothing(tmp_path) -> None:
    """Main's catalogue, beside the trusted areas file, is the reference the tree's is read
    against: a pull request that drops main's live audit plans nothing, exit 2, so the changes
    step runs the whole tier. Read alone, the same files plan."""
    assert 'id = "audit"' not in _NO_AUDIT and '"audit"' not in _NO_AUDIT
    argv = _pull_request(tmp_path, text=_NO_AUDIT, areas=_AREAS)
    assert _command(*argv).returncode == 0, "the plant took no effect: it does not load alone"
    done = _command(*argv, "--trusted-areas", str(_main_copy(tmp_path)), "--outputs")
    assert done.returncode == 2 and done.stdout == "", done.stdout
    assert (
        "plan: audit: main's catalogue has this live job, and this catalogue drops it: mark it"
        ' retiring = "#<issue>" in a merge of its own first'
    ) in done.stderr.splitlines(), done.stderr


def test_a_job_main_marks_retiring_may_leave_the_plan(tmp_path) -> None:
    """The second of the two merges: main's copy marks the audit retiring, so a pull request
    that drops it plans, without it."""
    main = _main_copy(tmp_path)
    marked = _TEXT.replace('id = "audit"\n', 'id = "audit"\nretiring = "#4999"\n', 1)
    assert marked != _TEXT
    (main.parent / "catalogue.toml").write_text(marked)
    argv = _pull_request(tmp_path, text=_NO_AUDIT, areas=_AREAS)
    done = _command(*argv, "--trusted-areas", str(main))
    assert done.returncode == 0, done.stderr
    assert "audit" not in json.loads(done.stdout)["jobs"]


#: The planted catalogue with breadth's nightly audit, running the merge tier's audit's steps, and
#: the same with the merge tier's audit marked with it.
_WITH_TWIN = _TEXT + (
    '\n[[job]]\nid = "audit-nightly"\ntiers = ["breadth"]\ninputs = [":(glob)**"]\n'
    'external_inputs = ["advisory-feed"]\ntoolchain = []\ncache = []\nsecurity = "ordinary"\n'
    'live = true\ntimeout_min = 5\ncommand = [{ argv = ["python3", "-m", "tools.ci", "audit",'
    ' "run"] }]\n'
)
_NIGHTLY = _WITH_TWIN.replace('id = "audit"\n', 'id = "audit"\nnightly = "audit-nightly"\n', 1)


def test_a_live_job_breadth_runs_every_night_is_planned_by_its_inputs() -> None:
    assert _NIGHTLY != _WITH_TWIN
    held = _plan(["docs/a.md"], text=_WITH_TWIN)
    assert held.reasons["audit"] == ["live: never selected out"], held.reasons
    left = _plan(["docs/a.md"], text=_NIGHTLY)
    assert not left.full and "audit" not in left.jobs, left.jobs
    reached = _plan(["pyproject.toml"], text=_NIGHTLY)
    assert reached.reasons["audit"] == ["pyproject.toml: a declared input"], reached.reasons


@pytest.mark.parametrize(
    "main_text, planned",
    [(_WITH_TWIN, True), (_NIGHTLY, False)],
    ids=["main-lacks-the-mark", "main-carries-the-mark"],
)
def test_a_nightly_mark_lets_the_job_out_only_once_main_carries_it(
    tmp_path, main_text: str, planned: bool
) -> None:
    """The pull request that adds the mark still plans the job: read against main's catalogue,
    a mark main's copy lacks counts for nothing. Once main carries it, a docs change leaves the
    audit out."""
    main = tmp_path / "main"
    main.mkdir()
    (main / "catalogue.toml").write_text(main_text)
    (main / "areas.toml").write_text(_AREAS)
    (tmp_path / "catalogue.toml").write_text(_NIGHTLY)
    (tmp_path / "areas.toml").write_text(_AREAS)
    done = _command(
        "merge",
        "--catalogue",
        str(tmp_path / "catalogue.toml"),
        "--trusted-areas",
        str(main / "areas.toml"),
    )
    assert done.returncode == 0, done.stderr
    assert ("audit" in json.loads(done.stdout)["jobs"]) is planned, done.stdout


@pytest.mark.parametrize("what", ["no areas file", "no catalogue beside it", "a bad areas file"])
def test_a_trusted_copy_it_cannot_read_plans_nothing(tmp_path, what) -> None:
    """Exit 2 and nothing on stdout: the changes step then publishes the whole tier. The error
    names the trusted copy's file it could not read, so the exit is that read's, not a usage
    error over the flag."""
    trusted = _main_copy(tmp_path)
    unread = trusted
    if what == "no areas file":
        trusted.unlink()
    elif what == "no catalogue beside it":
        unread = trusted.parent / "catalogue.toml"
        unread.unlink()
    else:
        trusted.write_text("[[override]]\npaths = []\n")
    argv = _pull_request(tmp_path, text=_TEXT, areas=_AREAS)
    done = _command(*argv, "--trusted-areas", str(trusted), "--outputs")
    assert done.returncode == 2 and done.stdout == ""
    lines = done.stderr.splitlines()
    assert any(line.startswith("plan: ") and str(unread) in line for line in lines), done.stderr


@pytest.mark.parametrize("areas", [None, "[[override]]\npaths = []\n"], ids=["missing", "bad"])
def test_the_command_exits_2_on_overrides_it_cannot_read(tmp_path, areas) -> None:
    cat = tmp_path / "catalogue.toml"
    cat.write_text(_TEXT)
    if areas is not None:
        (tmp_path / "areas.toml").write_text(areas)
    done = _command("merge", "--catalogue", str(cat))
    assert done.returncode == 2 and done.stdout == "", done.stderr
    assert "areas.toml" in done.stderr


# ── the area map's overrides ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("old", "new", "expect"),
    [
        ('jobs = ["build"]', 'jobs = ["no-such-job"]', "names no-such-job, which is no job"),
        (
            'reason = "the sdist must carry README.md, so a README change rebuilds the package"',
            'reason = ""',
            "reason is a non-empty string",
        ),
        ('paths = ["README.md"]', 'paths = ["../README.md"]', "leaves the repository"),
        ('paths = ["README.md"]', "paths = []", "paths names at least one pathspec"),
        ('jobs = ["build"]', 'jobs = ["build"]\nextra = 1', "unknown key 'extra'"),
        ('jobs = ["build"]', "jobs = []", "adds no job and is not whole_tier"),
        (
            'reason = "the sdist must carry README.md, so a README change rebuilds the package"',
            'reason = "   "',
            "reason is a non-empty string",
        ),
        (
            'reason = "the sdist must carry README.md, so a README change rebuilds the package"',
            "reason = 5",
            "reason is a non-empty string",
        ),
        ('paths = ["README.md"]', 'paths = ["./README.md"]', "normal form"),
    ],
)
def test_an_override_the_catalogue_cannot_hold_is_refused(old, new, expect) -> None:
    assert old in _AREAS
    with pytest.raises(catalogue.CatalogueError) as caught:
        catalogue.load_areas(_AREAS.replace(old, new, 1), _cat())
    assert any(expect in p for p in caught.value.problems), caught.value.problems


@pytest.mark.parametrize(
    ("text", "expect"),
    [
        ("override = 5\n", "override is a list of"),
        ("override = [1]\n", "override 1: is not a table"),
        (_AREAS + '\n[[job]]\nid = "x"\n', "unknown table 'job'"),
        ("not toml [[[", "is not TOML"),
    ],
    ids=["not-a-list", "not-a-table", "a-job", "not-toml"],
)
def test_an_areas_file_the_loader_cannot_read_is_refused(text, expect) -> None:
    with pytest.raises(catalogue.CatalogueError) as caught:
        catalogue.load_areas(text, _cat())
    assert any(expect in p for p in caught.value.problems), caught.value.problems


def test_the_catalogue_holds_no_override() -> None:
    """The overrides live in the areas file alone, so the catalogue refuses one."""
    with pytest.raises(catalogue.CatalogueError) as caught:
        catalogue.load(_TEXT + _AREAS)
    assert any("unknown table 'override'" in p for p in caught.value.problems)


def test_the_overrides_load_typed() -> None:
    first, second = catalogue.load_areas(_AREAS, _cat())
    assert first.paths == ("README.md",) and first.jobs == ("build",) and not first.whole_tier
    assert second.whole_tier and second.jobs == ()


# ── the rails floor on CI, from the collector's history ──────────────────────────────────────

_REPO = "example/repo"


def _zip(
    run_id: int,
    rails: float,
    workflow: str = workflows.MERGE,
    *,
    kind: str = "run",
    line_bytes: int | None = None,
    legs: tuple[tuple[str, str, float], ...] = (),
) -> bytes:
    """One history archive whose run line names ``run_id``: the three legs passing, the slowest
    at ``rails`` minutes, or the jobs ``legs`` names (name, conclusion, minutes). ``line_bytes``
    pads that line, its newline included, to exactly that length."""
    import io
    import zipfile

    jobs = [
        {"name": n, "conclusion": c, "minutes": m}
        for n, c, m in (legs or _three(rails, min(rails, 1.0), min(rails, 1.0)))
    ]
    head: dict[str, object] = {"kind": kind, "run_id": run_id, "workflow": workflow, "jobs": jobs}
    line = json.dumps(head) + "\n"
    if line_bytes is not None:
        head["pad"] = ""
        bare = len(json.dumps(head)) + 1
        head["pad"] = "x" * (line_bytes - bare)
        line = json.dumps(head) + "\n"
        assert len(line.encode()) == line_bytes
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"history-{run_id}-1.jsonl", line)
    return out.getvalue()


class _Clock:
    """A clock that moves only when a fake gh call takes time."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def _gh(
    runs: dict[int, tuple[str, bytes | None]],
    *,
    collector: bool = True,
    owner: str = _REPO,
    size: int = 10,
    clock: _Clock | None = None,
    cost=None,
    timeouts: list[float | None] | None = None,
):
    """A fake gh: the listed runs, each with its conclusion and its history archive, all of them
    merge.yml's, and no other workflow's. With a ``clock``, each call takes
    ``cost(args)`` seconds, or its timeout, when that is shorter, and then fails as a hung call
    would."""
    from tools.ci import telemetry

    def spend(args: tuple[str, ...], timeout: float | None) -> None:
        if timeouts is not None:
            timeouts.append(timeout)
        if clock is None:
            return
        took = cost(args) if cost else 0.0
        if timeout is not None and took > timeout:
            clock.now += timeout
            raise subprocess.TimeoutExpired(["gh", *args], timeout)
        clock.now += took

    def text(*args: str, timeout: float | None = None) -> str:
        spend(args, timeout)
        path = args[1]
        if path.startswith(f"repos/{_REPO}/actions/workflows/"):
            of_merge = path.startswith(f"repos/{_REPO}/actions/workflows/{workflows.MERGE}/")
            listed = runs if of_merge else {}
            return "".join(f"{r} {c} {owner}\n" for r, (c, _) in listed.items())
        if path.startswith(f"repos/{_REPO}/actions/artifacts?name="):
            run = int(path.split("telemetry-history-")[1].split("-")[0])
            if runs[run][1] is None:
                return json.dumps({"artifacts": []})
            made_by = {"id": 9000 + run, "head_branch": "main"}
            made_by.update(head_repository_id=1, repository_id=1)
            listed = [{"id": run, "size_in_bytes": size, "expired": False, "workflow_run": made_by}]
            return json.dumps({"artifacts": listed})
        if path.startswith(f"repos/{_REPO}/actions/runs/"):
            return json.dumps(
                {
                    "path": telemetry.COLLECTOR_PATH if collector else "an-impostor-workflow.yml",
                    "event": "workflow_run",
                    "head_branch": "main",
                    "head_repository": {"full_name": _REPO},
                }
            )
        raise AssertionError(args)

    def binary(*args: str, timeout: float | None = None) -> bytes:
        spend(args, timeout)
        run = int(args[1].split("/artifacts/")[1].split("/")[0])
        data = runs[run][1]
        assert data is not None
        return data

    return text, binary


def _floor(text, binary, **kw):
    return planner.rails_floor_from_ci(_REPO, text=text, binary=binary, **kw)


def test_the_ci_floor_lists_merge_yml_s_runs_alone() -> None:
    """merge.yml's push runs, the one workflow a push to main runs in since the flip (#3915). A
    run listed under it counts only when its history names it: one that names the deleted
    ci.yml measures nothing."""
    asked: list[str] = []
    runs = {
        3: ("success", _zip(3, 8.0)),
        2: ("success", _zip(2, 6.0)),
        # Listed under merge.yml, but its history names ci.yml: no measurement of merge.yml's.
        1: ("success", _zip(1, 99.0, "ci.yml")),
        0: ("success", _zip(0, 7.0)),
    }
    text, binary = _gh(runs)

    def listing(*args: str, timeout: float | None = None) -> str:
        if "/actions/workflows/" in args[1]:
            asked.append(args[1].split("/actions/workflows/")[1].split("/")[0])
        return text(*args, timeout=timeout)

    assert _floor(listing, binary) == {"minutes": 7.0, "runs": 3}
    assert asked == [workflows.MERGE]


def test_the_ci_floor_is_the_median_of_the_newest_three_collected_runs() -> None:
    """A cancelled run is skipped; a red run counts, since its rails job passed."""
    runs = {
        5: ("success", _zip(5, 8.0)),
        4: ("cancelled", _zip(4, 1.0)),
        3: ("failure", _zip(3, 6.0)),
        2: ("success", None),
        1: ("success", _zip(1, 7.0)),
        0: ("success", _zip(0, 99.0)),
    }
    assert _floor(*_gh(runs)) == {"minutes": 7.0, "runs": 3}


def _ordered(
    first: float, second: float, third: float, slowest_first: bool
) -> tuple[tuple[str, str, float], ...]:
    legs = _three(first, second, third)
    slowest = max(legs, key=lambda leg: leg[2])
    rest = tuple(leg for leg in legs if leg is not slowest)
    return (slowest, *rest) if slowest_first else (*rest, slowest)


@pytest.mark.parametrize("slowest_first", [True, False], ids=["slowest-first", "slowest-last"])
def test_the_ci_floor_of_runs_in_legs_is_each_runs_slowest_leg(slowest_first) -> None:
    """The path the plan step reads: a run's rails minutes are its slowest leg's, in whichever
    order its history lists them; a run with a leg cut off measures nothing, so the next run is
    read instead."""
    cut_off = _three(3.0, 2.0, 1.0)[:2] + (("rails (3/3)", "cancelled", 10.3),)
    runs = {
        5: ("success", _zip(5, 0, legs=_ordered(6.0, 4.0, 5.0, slowest_first))),
        4: ("failure", _zip(4, 0, legs=cut_off)),
        3: ("success", _zip(3, 0, legs=_ordered(5.0, 5.5, 3.0, slowest_first))),
        2: ("success", _zip(2, 7.5)),
        1: ("success", _zip(1, 99.0)),
    }
    assert _floor(*_gh(runs)) == {"minutes": 6.0, "runs": 3}


@pytest.mark.parametrize("legs", list(_NOT_THE_LEGS.values()), ids=list(_NOT_THE_LEGS))
def test_a_ci_run_missing_a_leg_measures_nothing(legs) -> None:
    text, binary = _gh({1: ("success", _zip(1, 0, legs=legs))})
    assert _floor(text, binary) == planner.NOT_MEASURED


def test_history_the_collector_did_not_upload_is_not_read() -> None:
    text, binary = _gh({1: ("success", _zip(1, 7.0))}, collector=False)
    assert _floor(text, binary) == planner.NOT_MEASURED


def test_a_history_line_for_another_run_is_not_read() -> None:
    assert _floor(*_gh({1: ("success", _zip(2, 7.0))})) == planner.NOT_MEASURED


def test_a_run_of_another_repository_is_not_read() -> None:
    """A fork's run on its own main can carry a history of the same name."""
    text, binary = _gh({1: ("success", _zip(1, 7.0))}, owner="someone/fork")
    assert _floor(text, binary) == planner.NOT_MEASURED


@pytest.mark.parametrize(
    ("workflow", "kind"), [("other.yml", "run"), ("ci.yml", "test")], ids=["workflow", "kind"]
)
def test_a_head_of_another_workflow_or_kind_is_not_read(workflow: str, kind: str) -> None:
    text, binary = _gh({1: ("success", _zip(1, 7.0, workflow, kind=kind))})
    assert _floor(text, binary) == planner.NOT_MEASURED


def test_a_history_line_is_read_only_within_its_bound() -> None:
    """A line of the bound, its newline included, is read; one byte more is refused."""
    from tools.ci import shards

    bound = shards.MAX_HISTORY_LINE_BYTES
    at = _gh({1: ("success", _zip(1, 7.0, line_bytes=bound))})
    over = _gh({1: ("success", _zip(1, 7.0, line_bytes=bound + 1))})
    assert _floor(*at) == {"minutes": 7.0, "runs": 1}
    assert _floor(*over) == planner.NOT_MEASURED


def test_a_long_history_line_is_never_read_whole(monkeypatch) -> None:
    """The bound is on what is read, not only on what is kept: of a line three times over it,
    about the bound is read (io's readline may read one buffer past its limit), never the
    line."""
    import zipfile

    from tools.ci import shards

    bound = shards.MAX_HISTORY_LINE_BYTES
    read: list[int] = []
    real = zipfile.ZipExtFile.readline

    def readline(self, limit: int = -1) -> bytes:
        got = real(self, limit)
        read.append(len(got))
        return got

    monkeypatch.setattr(zipfile.ZipExtFile, "readline", readline)
    assert _floor(*_gh({1: ("success", _zip(1, 7.0, line_bytes=3 * bound))})) == (
        planner.NOT_MEASURED
    )
    assert read and max(read) < 2 * bound, read


def test_an_archive_it_cannot_read_is_skipped_and_the_next_is_read() -> None:
    runs = {2: ("success", b"not a zip archive"), 1: ("success", _zip(1, 7.0))}
    assert _floor(*_gh(runs)) == {"minutes": 7.0, "runs": 1}


def test_a_failing_api_gives_not_measured_never_a_guess(capsys) -> None:
    def text(*_a: str, timeout: float | None = None) -> str:
        raise OSError("api down")

    assert _floor(text, text) == planner.NOT_MEASURED
    assert "rails floor not read" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("listing", "each"),
    [(59.0, 119.0), (30.0, 100.0), (1.0, 119.0), (0.0, 30.0), (0.0, 500.0), (61.0, 1.0)],
)
def test_reading_never_passes_its_time_limit(listing: float, each: float) -> None:
    """Every gh call is given only the time left, so a slow API cannot hold the gating job
    past the limit, however its time is spread across calls."""
    from tools.ci import shards

    clock = _Clock()
    runs = {r: ("success", _zip(r, 8.0)) for r in range(9, 0, -1)}
    timeouts: list[float | None] = []

    def cost(args: tuple[str, ...]) -> float:
        return listing if "/actions/workflows/" in args[1] else each

    text, binary = _gh(runs, clock=clock, cost=cost, timeouts=timeouts)
    _floor(text, binary, clock=clock)
    assert clock.now <= planner.FLOOR_SECONDS, clock.now
    assert timeouts and all(t is not None and 0 < t <= shards.GH_TIMEOUT_SECONDS for t in timeouts)


def test_a_read_that_runs_out_of_time_keeps_what_it_read(capsys) -> None:
    clock = _Clock()
    runs = {2: ("success", _zip(2, 8.0)), 1: ("success", _zip(1, 6.0))}
    # 15 s a call: merge.yml's listing, then run 2's artifact, uploader and archive spend the
    # 60 s, and run 1 is never read.
    text, binary = _gh(runs, clock=clock, cost=lambda args: 15.0)
    assert _floor(text, binary, clock=clock) == {"minutes": 8.0, "runs": 1}
    assert clock.now <= planner.FLOOR_SECONDS
    assert "rails floor not read" in capsys.readouterr().err


def test_a_floor_given_to_plan_is_the_one_reported() -> None:
    p = _plan(["docs/a.md"], floor={"minutes": 7.0, "runs": 3})
    assert p.rails_floor == {"minutes": 7.0, "runs": 3}


def _outputs(tmp_path: Path, paths: str, *extra: str) -> subprocess.CompletedProcess[str]:
    cat = tmp_path / "catalogue.toml"
    cat.write_text(_TEXT)
    (tmp_path / "areas.toml").write_text(_AREAS)
    listed = tmp_path / "changed.txt"
    listed.write_text(paths)
    return _command("merge", "--catalogue", str(cat), "--paths", str(listed), "--outputs", *extra)


@pytest.mark.parametrize(
    ("paths", "full", "jobs"),
    [
        ("docs/a.md\n", "false", _FLOOR | {"docs-check"}),
        ("newtop/x.py\n", "true", _MERGE),
        ("", "true", _MERGE),
    ],
    ids=["a plan", "an unknown path", "an empty diff"],
)
def test_outputs_prints_github_output_lines_and_the_plan_on_stderr(
    tmp_path, paths: str, full: str, jobs: set[str]
) -> None:
    done = _outputs(tmp_path, paths)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.splitlines()
    assert len(lines) == 2 and lines[0] == f"full={full}", lines
    assert lines[1].startswith("jobs=")
    listed = lines[1][len("jobs=") :]
    assert set(json.loads(listed)) == jobs
    assert listed == json.dumps(json.loads(listed), separators=(",", ":"))
    assert json.loads(done.stderr)["full"] is (full == "true")


def test_outputs_with_full_plans_the_whole_tier(tmp_path) -> None:
    done = _outputs(tmp_path, "docs/a.md\n", "--full")
    assert done.returncode == 0 and done.stdout.splitlines()[0] == "full=true"


def _main_outputs(tmp_path: Path, monkeypatch, capsys, text, binary) -> tuple[int, list[str], str]:
    """``plan merge --repo --outputs`` in this process, its gh calls answered by the fakes."""
    from tools.ci import shards

    cat = tmp_path / "catalogue.toml"
    cat.write_text(_TEXT)
    (tmp_path / "areas.toml").write_text(_AREAS)
    listed = tmp_path / "changed.txt"
    listed.write_text("docs/a.md\n")
    monkeypatch.setattr(shards, "_gh_text", text)
    monkeypatch.setattr(shards, "_gh_binary", binary)
    code = planner.main(
        ["merge", "--catalogue", str(cat), "--paths", str(listed), "--repo", _REPO, "--outputs"]
    )
    captured = capsys.readouterr()
    return code, captured.out.splitlines(), captured.err


def test_an_api_answer_that_is_not_json_still_gives_the_plan(tmp_path, monkeypatch, capsys) -> None:
    """The floor is a report, never a gate: whatever the API answers, the plan is printed."""
    good, binary = _gh({1: ("success", _zip(1, 7.0))})

    def text(*args: str, timeout: float | None = None) -> str:
        if "/actions/artifacts?name=" in args[1]:
            return "<html>an error page</html>"
        return good(*args, timeout=timeout)

    code, out, err = _main_outputs(tmp_path, monkeypatch, capsys, text, binary)
    assert code == 0, err
    assert out[0] == "full=false" and out[1].startswith("jobs=") and len(out) == 2
    assert "rails floor not read" in err


def test_a_warning_during_the_floor_read_stays_off_the_outputs(
    tmp_path, monkeypatch, capsys
) -> None:
    """stdout carries the two output lines alone; what the floor read says goes to stderr."""
    from tools.ci import shards

    big = shards.MAX_HISTORY_ARCHIVE_BYTES + 1
    text, binary = _gh({1: ("success", _zip(1, 7.0))}, size=big)
    code, out, err = _main_outputs(tmp_path, monkeypatch, capsys, text, binary)
    assert code == 0 and len(out) == 2, out
    assert out[0] == "full=false" and out[1].startswith("jobs=")
    assert "telemetry history skipped" in err
    assert json.loads(err[err.index("{") :])["rails_floor"] == planner.NOT_MEASURED
