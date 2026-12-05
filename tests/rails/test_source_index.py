"""The source index walks each root once, parses each file once, and warms outside every timeout.

Each claim tests/source_index.py makes is held here, each with a control that breaks it:

- every walk has a vacuity floor, and a walk over a near-empty root fails it;
- no file is parsed twice in one process, and a planted second parse is refused where it happens;
- the warm-up runs before pytest-timeout starts timing the first rail, so a slow warm-up passes
  under a one-second limit, and the same warm-up moved inside the test fails it;
- so do the census warm-ups (tests/census_warm_up.py), each for the modules that read its census,
  and a module that only takes the structural script's names reads none of its scans;
- collecting a rail that used to read the tree at import parses nothing from test code.
"""

from __future__ import annotations

import ast
import gc
import importlib
import importlib.util
import os
import re
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import census_warm_up
import nested_pytest
import pytest
import source_index
from rails_repo import REPO

TESTS = REPO / "tests"


def _write(root: Path, rel: str, text: str = "") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _near_empty_root(root: Path) -> Path:
    """One file under each of the four roots: a tree every floor must refuse."""
    _write(root, "src/personalclaw/__init__.py")
    _write(root, "web/src/main.ts")
    _write(root, "docs/index.md")
    _write(root, ".github/workflows/ci.yml")
    return root


@pytest.mark.parametrize("name", sorted(source_index.ROOTS))
def test_a_walk_that_finds_too_little_fails_its_floor(tmp_path, name):
    index = source_index.SourceIndex(_near_empty_root(tmp_path))
    with pytest.raises(source_index.VacuousWalk, match=f"the {name} walk found 1 files"):
        index.files(name)


@pytest.mark.parametrize("name", sorted(source_index.ROOTS))
def test_a_walk_at_its_floor_passes(tmp_path, name):
    """The control for the floors: the same near-empty root passes once a floor is 1."""
    index = source_index.SourceIndex(
        _near_empty_root(tmp_path), floors=dict.fromkeys(source_index.ROOTS, 1)
    )
    assert len(index.files(name)) == 1


def test_a_path_outside_every_root_is_refused(tmp_path):
    """A rail whose control plants its own tree must read that tree, not the real one: the index
    refuses to answer for a path under none of its roots, where it used to hand back the real
    walk and leave the rail to report a real file against the planted root."""
    planted = _write(tmp_path, "core/phone_home.py", "X = 1\n")
    assert not source_index.holds(planted)
    for asked in (source_index.text, source_index.tree, source_index.rel):
        with pytest.raises(source_index.NotIndexed, match="under none of the index's roots"):
            asked(planted)
    with pytest.raises(source_index.NotIndexed, match="under none of the index's roots"):
        source_index.under(source_index.package_files(), tmp_path / "core")


def test_a_path_under_a_root_is_answered():
    """The control: the same calls answer for a file and a folder the index holds."""
    path = source_index.package_files()[0]
    assert source_index.holds(path)
    assert source_index.text(path) is source_index.text(path)
    assert source_index.rel(path).startswith("src/personalclaw/")
    assert source_index.under(source_index.package_files(), path.parent)


def test_every_real_walk_clears_its_floor():
    for name in source_index.ROOTS:
        assert len(source_index.INDEX.files(name)) >= source_index.FLOORS[name], name


def test_the_package_walk_holds_only_python_modules():
    assert all(p.suffix == ".py" for p in source_index.package_files())


def test_no_file_was_parsed_twice_in_this_process():
    """By the time this runs, every rail this worker ran before it has asked for its trees."""
    source_index.tree(source_index.package_files()[0])
    twice = {source_index.rel(p): n for p, n in source_index.PARSES.items() if n > 1}
    assert twice == {}


def test_a_second_parse_of_the_same_file_is_refused(tmp_path):
    """The planted double parse: two indexes over one file, each with its own cache, which is
    exactly what two rails each keeping a private tree amounted to."""
    _near_empty_root(tmp_path)
    path = _write(tmp_path, "src/personalclaw/mod.py", "X = 1\n")
    floors = dict.fromkeys(source_index.ROOTS, 1)
    first = source_index.SourceIndex(tmp_path, floors)
    assert isinstance(first.tree(path), ast.Module)
    assert first.tree(path) is first.tree(path)
    with pytest.raises(source_index.DoubleParse, match="src/personalclaw/mod.py was parsed again"):
        source_index.SourceIndex(tmp_path, floors).tree(path)


def test_a_parse_a_timeout_ended_is_made_again_by_the_next_reader(tmp_path, monkeypatch):
    """A parse that never returned (pytest-timeout's alarm raised in it, a reader having walked
    the package inside its own time) made no tree, so the next reader parses the file rather than
    finding it counted and not cached, the refusal that ended a whole worker in its warm-up."""

    class TimedOut(BaseException):  # pytest-timeout's Failed is a BaseException too
        pass

    def times_out(*args, **kwargs):
        raise TimedOut

    _near_empty_root(tmp_path)
    path = _write(tmp_path, "src/personalclaw/mod.py", "X = 1\n")
    index = source_index.SourceIndex(tmp_path, dict.fromkeys(source_index.ROOTS, 1))
    with monkeypatch.context() as patched:
        patched.setattr(ast, "parse", times_out)
        with pytest.raises(TimedOut):
            index.tree(path)
    assert source_index.PARSES[path] == 0
    assert isinstance(index.tree(path), ast.Module)
    assert source_index.PARSES[path] == 1
    with pytest.raises(source_index.DoubleParse):
        source_index.SourceIndex(tmp_path, dict.fromkeys(source_index.ROOTS, 1)).tree(path)


def _planted(name: str, source: str) -> types.ModuleType:
    module = types.ModuleType(name)
    exec(compile(textwrap.dedent(source), f"<{name}>", "exec"), module.__dict__)  # noqa: S102
    return module


def test_a_module_that_imports_the_index_inside_a_test_is_a_reader():
    """The warm-up runs before a reader's first test; a reader whose ``import source_index`` is
    in a test's body (or a test method's, or a helper nested in one) is one, so it never walks
    the package inside its own timeout."""
    in_a_test = _planted(
        "planted_reads_in_a_test",
        """
        def test_walks():
            import source_index
            return source_index.package_files()
        """,
    )
    in_a_method = _planted(
        "planted_reads_in_a_method",
        """
        class TestTree:
            def test_walks(self):
                from source_index import tree
                return tree
        """,
    )
    in_a_nested_helper = _planted(
        "planted_reads_in_a_nested_helper",
        """
        def test_walks_through_a_helper():
            def walk():
                import source_index
                return source_index.package_files()
            return walk
        """,
    )
    reads_nothing = _planted(
        "planted_reads_nothing",
        """
        import ast

        def test_parses_its_own():
            return ast.parse("x = 1")
        """,
    )
    assert source_index.reads_the_index(in_a_test)
    assert source_index.reads_the_index(in_a_method)
    assert source_index.reads_the_index(in_a_nested_helper)
    assert not source_index.reads_the_index(reads_nothing)


def test_a_reader_behind_a_decorator_or_in_a_nested_class_is_a_reader():
    """The walk reads through what wraps a test: hypothesis's ``@given``, a pytest fixture,
    ``functools.wraps``, and a test class nested in another."""
    planted = {
        "given": """
            from hypothesis import given, strategies as st

            @given(st.integers())
            def test_drawn(n):
                import source_index
                return source_index.package_files()
            """,
        "fixture": """
            import pytest

            @pytest.fixture
            def trees():
                import source_index
                return source_index.package_trees()
            """,
        "wraps": """
            import functools

            def _timed(test):
                @functools.wraps(test)
                def run(*args, **kwargs):
                    return test(*args, **kwargs)
                return run

            @_timed
            def test_walks():
                import source_index
                return source_index.package_files()
            """,
        "nested class": """
            class TestOuter:
                class TestInner:
                    def test_walks(self):
                        import source_index
                        return source_index.package_files()
            """,
    }
    missed = [
        shape
        for shape, source in planted.items()
        if not source_index.reads_the_index(
            _planted(f"planted_reads_through_{shape.replace(' ', '_')}", source)
        )
    ]
    assert missed == []


def _imports_the_index_in_a_function(tree: ast.Module) -> bool:
    """Whether a function anywhere in *tree* imports the index in its body. Import nodes only, so
    a module that names it in a string (a planted test's source, a child's script) is not one."""
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Import) and any(a.name == "source_index" for a in inner.names):
                return True
            if isinstance(inner, ast.ImportFrom) and inner.module == "source_index":
                return True
    return False


def _loaded(path: Path) -> types.ModuleType:
    """The test module at *path*, as this process collected it, else imported by its name."""
    for module in list(sys.modules.values()):
        if getattr(module, "__file__", None) == str(path):
            return module
    return importlib.import_module(path.stem)


def test_every_test_module_that_imports_the_index_in_a_function_is_a_reader():
    """The census: each test module whose function imports the index (read from its tree, so a
    name in a string is no import) is one the warm-up takes for a reader, so none walks the
    package inside its own timeout."""
    indented = re.compile(r"^[ \t]+(import source_index\b|from source_index import)", re.M)
    found = []
    for path in sorted((REPO / "tests").rglob("test_*.py")):
        text = path.read_text(encoding="utf-8")
        # An indented import line first, so only the few candidates are parsed; the tree decides.
        if indented.search(text) and _imports_the_index_in_a_function(ast.parse(text)):
            found.append(path)
    assert len(found) >= 3, found  # the three readers that import it in a test, at least
    missed = [
        str(p.relative_to(REPO)) for p in found if not source_index.reads_the_index(_loaded(p))
    ]
    assert missed == []


def test_the_run_start_census_is_warmed_before_it_walks_the_package():
    """The reader that ran past 30 s on a loaded macOS worker of a queue run, then crashed the
    next reader's warm-up: it imports the index inside its test."""
    import test_a_run_someone_else_starts_names_no_command as census

    assert "source_index" not in vars(census)
    assert source_index.reads_the_index(census)


def _generation(obj: object) -> int | None:
    """The collector generation *obj* is tracked in, or None when it is not tracked."""
    for generation in (0, 1, 2):
        if any(o is obj for o in gc.get_objects(generation=generation)):
            return generation
    return None


def test_a_built_index_holds_its_trees_in_the_oldest_generation(tmp_path):
    """Built, the trees sit where the collector seldom looks, so a later test's collections do not
    walk millions of nodes they cannot free."""
    _near_empty_root(tmp_path)
    index = source_index.SourceIndex(tmp_path, dict.fromkeys(source_index.ROOTS, 1))
    source_index._build(index)
    (tree,) = index._trees.values()
    assert _generation(tree) == 2


def test_an_index_built_without_the_promotion_leaves_its_trees_young(tmp_path):
    """The control: the same build without the collection leaves the tree where every young
    collection walks it, which is what the test above fails on if _build stops promoting."""
    _near_empty_root(tmp_path)
    index = source_index.SourceIndex(tmp_path, dict.fromkeys(source_index.ROOTS, 1))
    enabled = gc.isenabled()
    gc.disable()
    try:
        index.warm()
        (tree,) = index._trees.values()
        assert _generation(tree) == 0
    finally:
        if enabled:
            gc.enable()


def test_a_tree_carries_its_repository_path():
    path = source_index.package_files()[0]
    tree = source_index.tree(path)
    assert compile(tree, source_index.rel(path), "exec").co_filename == source_index.rel(path)


def test_a_module_that_imports_the_index_reads_it():
    import controller_sources as reads

    assert source_index.reads_the_index(reads)
    assert not source_index.reads_the_index(types.ModuleType("empty"))


ROUTE_CENSUS, STRUCTURAL_SCANS = census_warm_up.CENSUSES


def test_a_module_reads_the_route_census_by_the_index_rule():
    """A module that holds ``route_census``, or imports it in a helper, reads the route census; one
    that holds only the structural script, or nothing, does not."""
    route_at_module_level = _planted(
        "planted_census_route_at_module_level",
        """
        import route_census

        def test_reads():
            return route_census.routes
        """,
    )
    route_in_a_helper = _planted(
        "planted_census_route_in_a_helper",
        """
        def _registered():
            import route_census
            return route_census.routes()

        def test_reads():
            return _registered()
        """,
    )
    scans_the_tree = _planted(
        "planted_census_scans_the_tree",
        """
        from scripts import generate_structural_baseline as gen

        def test_vacuity():
            assert gen.vacuity_failures() == []
        """,
    )
    reads_nothing = _planted("planted_census_reads_nothing", "def test_nothing():\n    pass\n")
    assert census_warm_up.reads(route_at_module_level, ROUTE_CENSUS)
    assert census_warm_up.reads(route_in_a_helper, ROUTE_CENSUS)
    assert not census_warm_up.reads(scans_the_tree, ROUTE_CENSUS)
    assert not census_warm_up.reads(reads_nothing, ROUTE_CENSUS)


def _planted_file(tmp_path: Path, name: str, source: str) -> types.ModuleType:
    """A planted test module with a source file, since the structural rule reads a module's
    source."""
    path = tmp_path / f"{name}.py"
    path.write_text(textwrap.dedent(source), encoding="utf-8")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_module_reads_the_structural_scans_when_it_calls_a_parse_through_the_script(tmp_path):
    """A module reads the scans when it calls, through the script, a function that parses and that
    it does not replace: by the script's alias, by a name imported off it, or by its dotted path.
    One that takes the ratchets' keys, replaces each parse it reaches, or calls another module's
    ``main`` pays for no scan."""
    readers = {
        "by its alias": """
            from scripts import generate_structural_baseline as gen

            def test_vacuity():
                assert gen.vacuity_failures() == []
            """,
        "by a name": """
            from scripts.generate_structural_baseline import scan

            def test_scan():
                return scan
            """,
        "by the dotted path": """
            import scripts.generate_structural_baseline

            def test_inventory():
                return scripts.generate_structural_baseline.build_inventory()
            """,
        "past a stub of another name": """
            from scripts import generate_structural_baseline as gen

            def test_vacuity(monkeypatch):
                monkeypatch.setattr(gen, "baseline_path", lambda: None)
                assert gen.vacuity_failures() == []
            """,
    }
    others = {
        "takes the keys": """
            from scripts import generate_structural_baseline as gen

            def test_a_stub_report():
                return {gen.RATCHET_SIZE: {}}
            """,
        "replaces each parse it reaches": """
            from scripts import generate_structural_baseline as gen

            def test_a_stub_inventory(monkeypatch):
                monkeypatch.setattr(gen, "build_inventory", lambda: {})
                monkeypatch.setattr(
                    "scripts.generate_structural_baseline.vacuity_failures", lambda: []
                )
                return gen.build_inventory(), gen.vacuity_failures()
            """,
        "calls another module's main": """
            from scripts import generate_structural_baseline as gen
            from scripts.gate_report import main

            def test_the_report():
                return main, gen.RATCHETS
            """,
        "reads nothing": "def test_nothing():\n    pass\n",
    }

    def reads(shape: str, source: str) -> bool:
        name = "planted_scans_" + re.sub(r"\W", "_", shape)
        return census_warm_up.reads(_planted_file(tmp_path, name, source), STRUCTURAL_SCANS)

    assert [shape for shape, source in readers.items() if not reads(shape, source)] == []
    assert [shape for shape, source in others.items() if reads(shape, source)] == []


def test_the_structural_functions_that_parse_are_read_off_the_script():
    """Every scan and every real-tree entry point parses, through the calls the script makes;
    the readers of a block or a baseline file that parse nothing are left out."""
    from scripts import generate_structural_baseline as gen

    parsing = census_warm_up.parsing_functions(gen)
    assert {
        "_parse",
        "_facts",
        "scan",
        "scan_upward_edges",
        "scan_duplicates",
        "scan_import_cycle",
        "vacuity_failures",
        "build_inventory",
        "build_baseline",
        "ratchet_failures",
        "_unit_graph",
    } <= parsing
    assert not {"size_block_from", "baseline_path", "biggest_cycle", "regressions_size"} & parsing


def test_the_readers_that_carried_a_cap_are_warmed_and_the_gate_report_is_not():
    """The route test and the structural vacuity rail, which carried 70 s marks for a cold first
    read, each read their census by the rule; ``tests/test_gate_report.py``, which takes the
    ratchets' keys and stubs each scan it reaches, reads none of the scans."""
    route_test = _loaded(TESTS / "test_every_internal_call_names_an_operation_that_takes_it.py")
    vacuity_rail = _loaded(TESTS / "rails" / "test_structural_baseline_tree.py")
    gate_report = _loaded(TESTS / "test_gate_report.py")
    assert census_warm_up.reads(route_test, ROUTE_CENSUS)
    assert census_warm_up.reads(vacuity_rail, STRUCTURAL_SCANS)
    assert not census_warm_up.reads(gate_report, STRUCTURAL_SCANS)


# ── The warm-up runs outside the timeout ─────────────────────────────────────────────────────

#: A conftest that stands a slow warm-up in for the real one. With the plugin registered it runs
#: before the timer; without it the test warms the index itself, inside its own limit.
_SLOW_WARM_UP = """
import sys, time
sys.path.insert(0, {tests!r})
import source_index

def _slow():
    if "seconds" not in source_index.WARMED:
        time.sleep(2.5)
        source_index.WARMED["seconds"] = 2.5
    return source_index.WARMED["seconds"]

source_index.warm = _slow

def pytest_configure(config):
    if {registered!r}:
        config.pluginmanager.register(source_index.WarmUp(), "source-index-warm-up")
"""

_A_RAIL = """
import source_index

def test_a_rail():
    source_index.warm()
"""

#: The same for a census (tests/census_warm_up.py): a planted census whose first read is slow,
#: and a test module that reads it.
_SLOW_CENSUS = """
import sys
sys.path.insert(0, {tests!r})
import census_warm_up
import planted_census

def pytest_configure(config):
    if {registered!r}:
        census = census_warm_up.Census("planted census", "planted_census", planted_census.read)
        config.pluginmanager.register(census_warm_up.WarmUp((census,)), "census-warm-up")
"""

_PLANTED_CENSUS = """
import time

READ = []

def read():
    if not READ:
        time.sleep(2.5)
        READ.append(2.5)
    return READ
"""

_A_CENSUS_READER = """
import planted_census

def test_a_reader():
    planted_census.read()
"""


def _run_with_one_second_limit(
    tmp_path: Path, registered: bool, warm_up: str = "source index"
) -> subprocess.CompletedProcess:
    _write(tmp_path, "pytest.ini", "[pytest]\n")
    if warm_up == "source index":
        conftest = _SLOW_WARM_UP.format(tests=str(TESTS), registered=registered)
        _write(tmp_path, "test_rail.py", _A_RAIL)
    else:
        conftest = _SLOW_CENSUS.format(tests=str(TESTS), registered=registered)
        _write(tmp_path, "planted_census.py", _PLANTED_CENSUS)
        _write(tmp_path, "test_reader.py", _A_CENSUS_READER)
    _write(tmp_path, "conftest.py", conftest)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    return subprocess.run(
        [
            *nested_pytest.argv(tmp_path),
            "-q",
            "-p",
            "no:cacheprovider",
            "--timeout=1",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=100,
    )


@pytest.mark.parametrize("warm_up", ["source index", "census"])
def test_a_slow_warm_up_lands_outside_a_one_second_limit(tmp_path, warm_up):
    done = _run_with_one_second_limit(tmp_path, registered=True, warm_up=warm_up)
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    assert "1 passed" in done.stdout


@pytest.mark.parametrize("warm_up", ["source index", "census"])
def test_the_same_warm_up_inside_the_test_times_out(tmp_path, warm_up):
    """The control: without the hook, the first rail pays the warm-up inside its own limit."""
    done = _run_with_one_second_limit(tmp_path, registered=False, warm_up=warm_up)
    assert done.returncode != 0
    assert "Timeout" in done.stdout + done.stderr


# ── Nothing in the test tree parses the tree at collection ───────────────────────────────────

#: Counts the parses made by code under tests/ until collection ends. pytest's assertion rewrite
#: parses each test module itself, and Hypothesis's plugin reads the constants of every loaded
#: module; neither is a rail, so only a calling frame in a test-tree file counts.
_COUNT_PARSES = """
import ast, sys, traceback

TESTS = {tests!r}
_real = ast.parse
SEEN = []
ON = [True]

def _counting(*args, **kwargs):
    if ON[0]:
        stack = traceback.extract_stack()[:-1]
        top = stack[-1].filename
        if "_pytest/assertion/rewrite" not in top and top.startswith(TESTS):
            SEEN.append(top)
    return _real(*args, **kwargs)

ast.parse = _counting

def pytest_collection_finish(session):
    ON[0] = False
    print("PARSED-BY-TESTS", len(SEEN), sorted(set(SEEN)))
"""


def test_collecting_the_copy_rail_parses_nothing_from_test_code(tmp_path):
    """It used to build its table at import and parse the whole package to name its ids."""
    _write(tmp_path, "count_parses.py", _COUNT_PARSES.format(tests=str(TESTS)))
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    env["PYTHONPATH"] = os.pathsep.join([str(tmp_path), env.get("PYTHONPATH", "")])
    done = subprocess.run(
        [
            *nested_pytest.argv(tmp_path),
            "--collect-only",
            "-qq",
            "--no-cov",
            "-n0",
        ]
        + [
            "-p",
            "count_parses",
            "-p",
            "no:cacheprovider",
            "tests/test_cli_commands_in_copy_parse.py",
        ],
        cwd=TESTS.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=280,
    )
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
    line = next(x for x in done.stdout.splitlines() if x.startswith("PARSED-BY-TESTS"))
    parsed_by = line.split(" ", 2)[2]
    assert "test_cli_commands_in_copy_parse.py" not in parsed_by
    assert "source_index.py" not in parsed_by, line
