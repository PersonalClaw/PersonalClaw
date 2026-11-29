"""Where a session works is resolved in one place, ``place.place_of`` (shared contracts §13.2), and
the place stays outside the package's biggest import cycle. The rail checks both directions.

**Nothing reaches into the cycle from the place.** ``place.py`` imports nothing from the package:
the units that keep the records it reads are inside the cycle, whose size is held release by
release (the structural baseline's ``structural-import-cycle``), and they hand their lookups over
instead (``place.wire_lookups``, ``place.wire_calling``). Every import counts, wherever it is
written.

**Nothing looks a session's place up around it.** No module but ``place.py`` and
``memory_locality.py`` calls ``memory_locality.chat_folder`` or ``memory_locality.project_folder``,
and every read of a ``.workspace_dir`` is one the baseline (``place_readers_baseline.json``)
classifies, file by file and function by function: a session's folder (``session``, which only
shrinks as its readers move onto the place), a project's bound folder (``project``) or another
record's own (``other``: a loop's, a sandbox's, an agent profile's). A new read, or one of a kind
the baseline does not name, fails until it reads the place or is classified.

Each check is a function proven red on planted sources.
"""

from __future__ import annotations

import ast
import json
from collections import Counter
from pathlib import Path

import source_index
from rails_repo import REPO
from test_readiness_imports_no_dashboard_tree import imported

PACKAGE = REPO / "src" / "personalclaw"
BASELINE = Path(__file__).with_name("place_readers_baseline.json")

#: The modules that may look a session's folder up: the resolver, and the records it is wired from.
RESOLVER = ("place.py", "memory_locality.py")
#: The lookups only those modules call.
LOOKUPS = frozenset({"chat_folder", "project_folder"})
#: The turn's own readers, which move onto the place in the change's last step.
NOT_YET_MOVED = frozenset(
    {
        "src/personalclaw/dashboard/chat_runner.py",
        "src/personalclaw/dashboard/turn_learning.py",
        "src/personalclaw/dashboard/turn_prepare.py",
    }
)
#: What a ``.workspace_dir`` read is of.
KINDS = ("session", "project", "other")


def lookup_calls(source: ast.Module) -> list[int]:
    """The lines where *source* calls or imports ``memory_locality``'s folder lookups."""
    found = []
    for node in ast.walk(source):
        if isinstance(node, ast.ImportFrom) and (node.module or "").endswith("memory_locality"):
            found += [node.lineno for a in node.names if a.name in LOOKUPS]
        elif isinstance(node, ast.Attribute) and node.attr in LOOKUPS:
            if isinstance(node.value, ast.Name) and node.value.id == "memory_locality":
                found.append(node.lineno)
    return found


def workspace_dir_reads(source: ast.Module) -> Counter[str]:
    """How many times each function of *source* reads a ``.workspace_dir`` (an attribute load, or
    ``getattr(x, "workspace_dir", ...)``), by its qualified name (``<module>`` at the top)."""
    found: Counter[str] = Counter()
    scope: list[str] = []

    class Reads(ast.NodeVisitor):
        def _within(self, node: ast.AST) -> None:
            scope.append(node.name)  # type: ignore[attr-defined]
            self.generic_visit(node)
            scope.pop()

        visit_FunctionDef = visit_AsyncFunctionDef = visit_ClassDef = _within

        def visit_Attribute(self, node: ast.Attribute) -> None:
            if node.attr == "workspace_dir" and isinstance(node.ctx, ast.Load):
                found[".".join(scope) or "<module>"] += 1
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            named = node.args[1] if len(node.args) >= 2 else None
            if (
                isinstance(node.func, ast.Name)
                and node.func.id == "getattr"
                and isinstance(named, ast.Constant)
                and named.value == "workspace_dir"
            ):
                found[".".join(scope) or "<module>"] += 1
            self.generic_visit(node)

    Reads().visit(source)
    return found


def unlisted(reads: dict[str, int], baseline: dict[str, dict[str, int]]) -> list[str]:
    """Every site whose reads differ from *baseline*'s (``{site: {kind: reads}}``): a new site,
    more reads than listed (read the place, or classify it), fewer (lower the baseline: it only
    shrinks), or a kind it does not name. A site the tree no longer has is listed too."""
    problems = []
    for site in sorted(set(reads) | set(baseline)):
        held, listed = reads.get(site, 0), baseline.get(site)
        if listed is None:
            problems.append(f"{site}: {held} new read(s); read place.place_of, or classify it")
        elif set(listed) - set(KINDS):
            problems.append(f"{site}: kinds {sorted(set(listed) - set(KINDS))} are none of {KINDS}")
        elif held > (n := sum(listed.values())):
            problems.append(f"{site}: {held} reads, {n} listed; read the place")
        elif held < n:
            problems.append(f"{site}: {held} reads, {n} listed; lower the baseline")
    return problems


def _tree_reads() -> dict[str, int]:
    out: dict[str, int] = {}
    for path, tree in source_index.package_trees():
        if path.parent == PACKAGE and path.name in RESOLVER:
            continue
        rel = path.relative_to(PACKAGE).as_posix()
        for function, n in workspace_dir_reads(tree).items():
            out[f"{rel}::{function}"] = n
    return out


def test_the_place_imports_nothing_from_the_package():
    path = PACKAGE / "place.py"
    assert path.is_file(), "place.py is missing: the rail reads nothing"
    assert imported(source_index.tree(path), path) == []


def test_the_place_is_outside_the_import_cycle_on_record():
    baseline = json.loads((REPO / "structural-baseline.json").read_text(encoding="utf-8"))
    assert "place" in baseline["structural-import-cycle"]["outside"]


def test_no_module_looks_a_sessions_folder_up_around_the_place():
    found = {
        source_index.rel(path): lines
        for path, tree in source_index.package_trees()
        if not (path.parent == PACKAGE and path.name in RESOLVER)
        if (lines := lookup_calls(tree))
    }
    assert set(found) <= NOT_YET_MOVED, found


def test_every_workspace_dir_read_is_the_baselines():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))["sites"]
    assert unlisted(_tree_reads(), baseline) == []


def test_the_checks_are_red_on_planted_sources():
    planted = {
        "from personalclaw import memory_locality\n"
        "def f(p):\n    return memory_locality.project_folder(p)\n": [3],
        "def f(s):\n    from personalclaw import memory_locality\n"
        "    return memory_locality.chat_folder(s)\n": [3],
        "from personalclaw.memory_locality import chat_folder, partition_for\n": [1],
        "from .memory_locality import project_folder\n": [1],
        "from personalclaw import memory_locality\n"
        "def f(s):\n    return memory_locality.partition_for(s)\n": [],
    }
    for text, lines in planted.items():
        assert lookup_calls(ast.parse(text)) == lines, text

    reads = workspace_dir_reads(
        ast.parse(
            "class C:\n    def m(self, s):\n        return s.workspace_dir\n"
            "def f(s):\n    s.workspace_dir = '/x'\n    return getattr(s, 'workspace_dir', '')\n"
        )
    )
    assert reads == Counter({"C.m": 1, "f": 1})
    listed = {"a.py::f": {"project": 1, "session": 1}}
    assert unlisted({"a.py::f": 2}, listed) == []
    assert unlisted({"a.py::f": 3}, listed) == ["a.py::f: 3 reads, 2 listed; read the place"]
    assert unlisted({"a.py::f": 1}, listed) == ["a.py::f: 1 reads, 2 listed; lower the baseline"]
    assert unlisted({}, listed) == ["a.py::f: 0 reads, 2 listed; lower the baseline"]
    assert unlisted({"a.py::f": 2, "b.py::g": 1}, listed) == [
        "b.py::g: 1 new read(s); read place.place_of, or classify it"
    ]
    assert unlisted({"a.py::f": 1}, {"a.py::f": {"chat": 1}}) == [
        f"a.py::f: kinds ['chat'] are none of {KINDS}"
    ]

    path = PACKAGE / "place.py"
    cycle = ast.parse("def later():\n    from personalclaw.memory_locality import chat_folder\n")
    assert imported(cycle, path) == ["personalclaw.memory_locality"]
