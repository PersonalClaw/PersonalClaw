"""``python -m tools.ci tier``: the test suite's two tiers, quick and deep.

Every Python test module has exactly one tier, by exactly one source: its own top-level
``pytestmark`` names ``pytest.mark.quick`` or ``pytest.mark.deep`` (alone or in a list beside
another mark), or ``tests/tiers.txt`` (:data:`TIER_LIST`) holds one line for it. Never both, never
neither, and no default. The list classifies the modules the suite held when the tiers came in; a
new test names its tier in its own ``pytestmark``, so the list only shrinks. It lists a
security-marked module only as quick: a deep one names ``pytest.mark.deep`` beside
``pytest.mark.security`` in its own ``pytestmark``, so a security test leaves the quick tier only by
an edit to its own file. ``tests/conftest.py``
adds each listed module's mark at collection, so ``-m quick`` and ``-m deep`` read it as they read
a module's own mark, and :func:`census` reads both (:func:`listed_tiers`).

- **quick** runs on every change. A quick test is hermetic (no network, no shared state),
  deterministic (no fixed sleep, no assertion on how long something took) and tests behaviour at a
  module's public seam. The whole tier fits in :data:`QUICK_BUDGET_S` of wall time on one slot.
- **deep** is the rest: child-process gateways, timing and budget benches, long censuses, large
  property runs. A change runs the deep tests of the modules it touches once, before it is
  called done (``tier deep --changed``), and a release cut runs them for every module changed
  since the last release. The routine pull-request and queue runs leave them out: the
  catalogue's ``python-suite`` jobs run ``-m quick``, and ``security-deep`` runs the deep
  security-marked modules (below) on Linux in two shards, each ``python-suite-macos`` shard its
  part of them.

:func:`violations` is the rule, and ``tests/rails/test_every_test_module_names_its_tier_tree.py``
(quick: it reads each module's text, never the import graph) holds the tree to it;
:func:`closure_violations`, :func:`src_child_problems` and :func:`untested` read the graph, and
``tests/rails/test_every_security_closure_is_complete_tree.py`` (deep) holds those. A module
fails when it has no tier or two, the list holds a line for a module that is gone, a module
twice or a line it cannot read, and a quick module fails when it does what only a deep one
may (:func:`deep_reasons`):

- a test in it waits on a fixed sleep, which ``SLEEPS_THAT_STAY`` in
  ``tests/rails/test_ci_contract.py`` lists (that row keeps the list complete);
- it sets a timeout longer than the suite's own (``tests/timeout-marks.toml``);
- a test in it is quarantined (``tests/quarantine.toml``);
- it asserts on a duration read off the wall clock (``time.monotonic() - start < 2``);
- it runs a property test of :data:`LARGE_PROPERTY_RUN` examples or more;
- it starts a nested pytest (``tests/nested_pytest.py``).

A security-marked deep module runs on any change its import closure reaches (below), so that
closure has to be complete. A ``src/`` module that starts a child says in
``tools/ci/security_gaps.py``'s ``SRC_CHILDREN`` which of the package's modules the child runs,
and the closure follows that as an import; neither the module nor a module under ``tests/`` its
closure reaches may start a child the graph cannot follow (:func:`child_gaps`: a nested pytest,
a fork, a Python, pytest or PersonalClaw child, a command it builds at run time). One whose
closure has a gap is quick; or,
when it also does what only a deep module may, it is listed in ``tools/ci/security_gaps.py``'s
``GAPS`` with why, and runs on every pull request's and queue run, until it is rewritten to fit
the quick tier or ``REACHES`` names what its children run.

**Which deep tests a change runs.**

- The deep modules of each module the change touches, by the module map below, every deep test
  module the change touches itself, and every deep module that names a changed path in a path
  literal.
- Every security-marked deep module the change reaches through ``tools.ci select``'s import graph,
  at any depth; one ``GAPS`` lists, for any change under ``src/`` or ``tests/``; one ``REACHES``
  names, for a change under a path it names.
- The deep rails ``rails select`` names for the changed paths, from what each rail read on main;
  every deep rail when it has no record to read.
- For a :data:`WHOLE_TREE` path (a manifest or lock file, a toolchain pin, the CI config and
  hooks, the Makefile, the image inputs), or what ``tools.ci select`` takes the whole suite for
  (a conftest, a module that cannot be parsed), every deep test, rails and all.

:func:`path_class` maps every path: a whole-tree trigger, a module's file, a test or helper, or
named only (:data:`NAMED_ONLY`). A deep run over a diff refuses a path no half maps
(:data:`MAPS`), naming it, and a named-only path no test reads (:func:`untested`) unless it is
:data:`INERT`; the tier rail holds every tracked path mapped and read. ``--why`` prints
each file the ``py`` half takes, and why.

``deep <module>`` runs as a diff that changed every file of that module would.

**The module map**, for reading and for a module's name: a changed path belongs to a module by
where it lives (:func:`module_of_path`: ``src/personalclaw/<module>/...`` or ``<module>.py``,
``tools/ci`` is ``ci``, ``harness`` and ``scripts`` are themselves). A test module's module is the
``personalclaw`` top-level name it imports most often (``tools.ci select``'s reading of its
imports, so a name in a string is none), a name its file name spells first and the hubs
(:data:`HUBS`, which nearly every test imports) last; a test that imports ``tools.ci`` is ``ci``,
and a module under ``tests/rails/`` is ``rails`` (:data:`MODULE_OVERRIDES` names one the rule
misreads). ``tier map`` prints it.

**Commands** (``quick`` and ``deep`` are also top-level: ``python -m tools.ci quick``).

- ``tier quick``: every quick test module under ``tests/``, in one pytest run.
- ``tier deep <module> [<module> ...]``: those modules' deep tests.
- ``tier deep --changed [--base REV]``: the deep tests of what the diff against *REV* touches
  (default ``origin/main``; the commits since the two meet, the working tree and untracked files).
- ``tier deep --since TAG``: the deep tests of what the commits since *TAG* touch, the checkout's
  own changes left out, and every deep rail: the release cut's run, ``deep --since v0.4.3`` for
  0.4.4.
- ``tier check``: :func:`violations`, without running a test.
- ``tier list quick|deep`` and ``tier map``: the files, for a shard list or a read; ``tier list
  security --base REV --out FILE [--shard K/N]``, the files the ``security-deep`` job runs
  (:func:`security_pick`), or one shard's part of them (:func:`security_shard`): each of
  ``security-deep``'s two Linux shards, and each macOS suite shard.

**Halves.** :data:`HALVES` names, for each test runner, what plans its steps for an ask; this
module holds ``py``, the repository's pytest modules. Each step ends with one line,
``tier: <verb> <half> files=<n> wall=<s> rc=<rc>``, and the run exits with the worst step's code.
``--workers`` (default 4, what one slot takes, or ``TIER_WORKERS``) and ``--dry-run`` apply to the
verbs that run tests. This command is not ``plan-tier``, which reads the CI plan's merge and entry
tiers.

Standard library only, like every file in ``tools/ci``. Modules are read, never imported.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import os
import posixpath
import re
import subprocess
import sys
import time
import tomllib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import rails_census, security_gaps
from . import select as selector
from . import tier_desktop, tier_e2e, tier_web

ROOT = Path(__file__).resolve().parents[2]
TIERS = ("quick", "deep")
#: The quick tier's wall-time budget on one slot of the Mac, in seconds.
QUICK_BUDGET_S = 300
#: A property test of this many examples or more is deep.
LARGE_PROPERTY_RUN = 100
#: The packages whose own ``tests/`` folders hold test modules too (each has its own pytest
#: settings, so ``quick`` and ``deep`` run only the repository's ``tests/``).
PACKAGES = "packages"
RAILS = rails_census.RAILS
#: Modules nearly every test imports, counted after every other name when a module's is read.
HUBS = frozenset(
    {"config", "cli", "errors", "sdk", "constants", "paths", "atomic_write", "logging_setup"}
)
#: A test module whose module the import rule misreads: path -> module.
MODULE_OVERRIDES: dict[str, str] = {}

CONTRACT = "tests/rails/test_ci_contract.py"
TIMEOUT_MARKS = "tests/timeout-marks.toml"
#: The tier of each module that does not name one in its own ``pytestmark``: one line a module,
#: ``<quick|deep> <path from the repository root>``, sorted by path (:func:`read_tier_list`).
TIER_LIST = "tests/tiers.txt"
#: The folder the list may name modules under: tests/conftest.py, which applies it, reaches no
#: other (a package's tests name their tier in their own ``pytestmark``).
TIER_LIST_SCOPE = "tests/"
QUARANTINE = "tests/quarantine.toml"
_WAITS = "SLEEPS_THAT_STAY"
_CLOCKS = frozenset(
    {"monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "time", "time_ns"}
)
_ORDERED = (ast.Lt, ast.LtE, ast.Gt, ast.GtE)

_MARK_LINE = re.compile(r"^pytestmark\b[^=\n]*=", re.M)
_NESTED = re.compile(
    r"^[ \t]*(?:import[ \t]+nested_pytest|from[ \t]+nested_pytest[ \t]+import)", re.M
)
#: Text a module must hold for :func:`timing_asserts` to read it: one without any of these reads
#: no wall clock, and is not parsed for it.
_CLOCK_WORDS = ("monotonic", "perf_counter", ".time(", "from time import")


@dataclass(frozen=True)
class Facts:
    """What the tree's lists say of its test modules, each by repository path."""

    waits: frozenset[str]
    caps: Mapping[str, float]
    quarantined: frozenset[str]
    default_cap: int
    problems: tuple[str, ...] = ()


@dataclass(frozen=True)
class Module:
    path: str
    tiers: frozenset[str]
    module: str
    deep_reasons: tuple[str, ...]
    #: Whether its own ``pytestmark`` holds ``pytest.mark.security``.
    security: bool = False
    #: The tier :data:`TIER_LIST` gives it, if it lists it; :attr:`tiers` holds it too.
    listed: str | None = None
    #: The tiers its own ``pytestmark`` names.
    own: frozenset[str] = frozenset()

    @property
    def tier(self) -> str | None:
        return next(iter(self.tiers)) if len(self.tiers) == 1 else None


def _statement(text: str, start: int) -> str:
    """The statement that starts at *start*, up to the line where its brackets close."""
    depth, i = 0, start
    while i < len(text):
        ch = text[i]
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "\n" and depth <= 0:
            return text[start:i]
        i += 1
    return text[start:]


def _is_mark(node: ast.expr) -> str | None:
    """``pytest.mark.<name>``, spelt exactly, as its name."""
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Attribute)
        and node.value.attr == "mark"
        and isinstance(node.value.value, ast.Name)
        and node.value.value.id == "pytest"
    ):
        return node.attr
    return None


def marks_of(text: str) -> frozenset[str]:
    """The marks a module's own ``pytestmark``, as last assigned at its top level, names.

    Only the assignment is parsed, so reading every module of the suite costs its text alone.
    """
    value: ast.expr | None = None
    for found in _MARK_LINE.finditer(text):
        try:
            stmt = ast.parse(_statement(text, found.start())).body
        except SyntaxError:
            continue
        if stmt and isinstance(stmt[0], (ast.Assign, ast.AnnAssign)):
            value = stmt[0].value
    if value is None:
        return frozenset()
    elements = value.elts if isinstance(value, (ast.List, ast.Tuple)) else [value]
    return frozenset(t for t in map(_is_mark, elements) if t)


def tiers_of(text: str) -> frozenset[str]:
    """The tiers a module's own ``pytestmark`` names (:func:`marks_of`)."""
    return marks_of(text) & frozenset(TIERS)


def read_tier_list(text: str) -> tuple[dict[str, str], list[str]]:
    """:data:`TIER_LIST`'s text as path -> tier, and every line it cannot take: one that is not
    ``<quick|deep> <path>``, a path outside :data:`TIER_LIST_SCOPE` or not a ``.py`` file, a path
    on two lines, and lines out of path order. ``#`` starts a comment, a whole line's or a line's
    tail."""
    listed: dict[str, str] = {}
    problems: list[str] = []
    last = ""
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        where = f"{TIER_LIST}:{number}"
        words = line.split()
        if len(words) != 2 or words[0] not in TIERS:
            problems.append(f"{where}: {raw.strip()!r} is not `<quick|deep> <path>`")
            continue
        tier, path = words
        if not path.startswith(TIER_LIST_SCOPE) or not path.endswith(".py"):
            problems.append(
                f"{where}: {path} is not a module under {TIER_LIST_SCOPE}, which tests/conftest.py"
                " applies the list to; a module elsewhere names its tier in its own pytestmark"
            )
            continue
        if path in listed:
            problems.append(f"{where}: {path} is listed twice; a module has one line")
            continue
        if path < last:
            problems.append(f"{where}: {path} is out of order; the list is sorted by path")
        last = max(last, path)
        listed[path] = tier
    return listed, problems


def listed_tiers(root: Path) -> tuple[dict[str, str], list[str]]:
    """:func:`read_tier_list` of *root*'s :data:`TIER_LIST`; a tree without the list lists none."""
    path = root / TIER_LIST
    if not path.is_file():
        return {}, []
    return read_tier_list(path.read_text(encoding="utf-8"))


def module_of(path: str, imports: Iterable[str], literals: Iterable[str] = ()) -> str:
    """A test module's module (see the module map above), from the names it imports as
    ``tools.ci select`` reads them (a name in a string is no import) and its path literals."""
    if path in MODULE_OVERRIDES:
        return MODULE_OVERRIDES[path]
    if path.startswith(RAILS + "/"):
        return "rails"
    if path.startswith(PACKAGES + "/"):
        return path.split("/")[1]
    names = list(imports)
    if any(n == "tools.ci" or n.startswith("tools.ci.") for n in names):
        return "ci"
    own = Counter(n.split(".")[1] for n in names if n.startswith("personalclaw."))
    if own:
        stem = f"_{Path(path).stem}_"

        def rank(kv: tuple[str, int]) -> tuple[bool, bool, int, str]:
            return (f"_{kv[0]}_" not in stem, kv[0] in HUBS, -kv[1], kv[0])

        return sorted(own.items(), key=rank)[0][0]
    if any(n == "harness" or n.startswith("harness.") for n in names):
        return "harness"
    if any(n.startswith("scripts.") for n in names) or any(
        str(q).startswith("scripts/") for q in literals
    ):
        return "scripts"
    return "(none)"


#: Paths whose change reaches every test that uses them, with no finer map: the manifests and
#: lock files, the toolchain pins (Python's, Nix's), the CI config and hooks, the tier targets, and
#: the image inputs the suite's container tests build. A change to one runs every deep test, rails
#: and all. A folder ends in "/"; every file under ``tools/ci`` but its Python modules is here too.
WHOLE_TREE: tuple[str, ...] = (
    "pyproject.toml",
    "uv.lock",
    "setup.cfg",
    "setup.py",
    "MANIFEST.in",
    ".python-version",
    "flake.nix",
    "flake.lock",
    "nix/",
    "Makefile",
    ".github/",
    ".githooks/",
    "deploy/docker/",
    "packages/personalclaw-client-py/pyproject.toml",
)
#: Paths no test module's module is: a deep test that names one, or a folder holding it, in a
#: path literal runs for its change (the docs, the web and desktop trees, the baselines). Each
#: other runner's half maps its own of these too.
NAMED_ONLY: tuple[str, ...] = (
    "docs/",
    "web/",
    "desktop/",
    "mobile/",
    "schemas/",
    "deploy/",
    "tools/",
    "packages/",
    "README.md",
    "CHANGELOG.md",
    "changelog.d/",
    "AGENTS.md",
    "CLAUDE.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "SECURITY.md",
    "SHOWCASE.md",
    "MAINTAINERS",
    "LICENSE",
    "ASSET_LICENSES.json",
    "config-baseline.json",
    "docs-lint-baseline.json",
    "publication-hygiene-baseline.json",
    "structural-baseline.json",
    "personalclaw-backend.spec",
    "package.json",
    "package-lock.json",
    ".nvmrc",
    ".gitignore",
    ".gitattributes",
    ".env.example",
    ".dockerignore",
    ".wt-build-output",
)


#: Changes that need no test of their own: prose (``docs/``, Markdown outside the module trees,
#: the licence), the issue and pull request templates, and the list of regenerable build output,
#: which only a clone's own cleanup reads. A named-only path here may select no test.
INERT: tuple[str, ...] = (
    "docs/",
    "LICENSE",
    "MAINTAINERS",
    ".github/ISSUE_TEMPLATE/",
    ".github/PULL_REQUEST_TEMPLATE.md",
    ".wt-build-output",
)
#: Paths another runner's half maps (vitest, Playwright, the desktop's node tests): whether their
#: change selects a test is that half's to judge.
OTHER_HALVES: tuple[str, ...] = (
    "web/",
    "desktop/",
    "mobile/",
    "package.json",
    "package-lock.json",
    ".nvmrc",
)
#: Named-only paths whose readers ``tools.ci select``'s literal graph cannot see, since a helper or
#: a script builds the path: each with the tests that read it.
READ_BY: dict[str, tuple[str, ...]] = {
    "schemas/": ("tests/test_turns_schema_current.py",),
    "ASSET_LICENSES.json": ("tests/test_asset_licenses.py",),
    "publication-hygiene-baseline.json": ("tests/test_publication_hygiene_baseline.py",),
}


def inert(path: str) -> bool:
    """Whether a change to *path* needs no test of its own (:data:`INERT`, or Markdown outside the
    module trees)."""
    if _under(path, INERT):
        return True
    return path.endswith(".md") and path_class(path)[0] == "named"


def _under(path: str, entries: Iterable[str]) -> str:
    for entry in entries:
        if path == entry or (entry.endswith("/") and path.startswith(entry)):
            return entry
    return ""


def path_class(path: str) -> tuple[str, str]:
    """What a changed repository path is to the suite, as (kind, what):

    - ``("whole", entry)``: it reaches every test (:data:`WHOLE_TREE`, every file under
      ``tools/ci`` but its Python modules, the package's own ``__init__.py`` and top-level data);
    - ``("module", name)``: a module's file (``src/personalclaw/<name>``, ``ci``, ``harness``,
      ``scripts``);
    - ``("tests", "")``: a test module or a helper under ``tests/``;
    - ``("named", entry)``: no module's (:data:`NAMED_ONLY`);
    - ``("", "")``: unmapped, which a deep run refuses.
    """
    parts = path.split("/")
    if _under(path, (".github/ISSUE_TEMPLATE/", ".github/PULL_REQUEST_TEMPLATE.md")):
        return "named", ".github templates"
    entry = _under(path, WHOLE_TREE)
    if entry:
        return "whole", entry
    if parts[:2] == ["tools", "ci"] and not path.endswith(".py"):
        return "whole", "tools/ci/ (CI config)"
    if parts[:2] == ["src", "personalclaw"] and len(parts) >= 3:
        leaf = parts[2]
        if len(parts) == 3 and (leaf == "__init__.py" or not leaf.endswith(".py")):
            return "whole", f"{path} (the package itself)"
        return "module", leaf[:-3] if leaf.endswith(".py") else leaf
    if parts[:2] == ["tools", "ci"]:
        return "module", "ci"
    if parts[0] in ("harness", "scripts") and len(parts) > 1:
        return "module", parts[0]
    if parts[0] == "tests" and len(parts) > 1:
        return "tests", ""
    entry = _under(path, NAMED_ONLY)
    if entry:
        return "named", entry
    return "", ""


def module_of_path(path: str) -> str | None:
    """The module a changed repository path belongs to, or None when it is no module's."""
    kind, what = path_class(path)
    return what if kind == "module" else None


def _clock_calls(tree: ast.Module) -> list[ast.Call]:
    """The module's calls of a wall clock: ``time.monotonic()``, ``time.perf_counter()``,
    ``time.time()`` (the ``_ns`` ones too), under whatever names the module imports them as."""
    modules, functions = {"time"}, set()
    calls: list[ast.Call] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {a.asname for a in node.names if a.name == "time" and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            functions |= {a.asname or a.name for a in node.names if a.name in _CLOCKS}
        elif isinstance(node, ast.Call):
            calls.append(node)

    def clock(call: ast.Call) -> bool:
        f = call.func
        if isinstance(f, ast.Attribute):
            return f.attr in _CLOCKS and isinstance(f.value, ast.Name) and f.value.id in modules
        return isinstance(f, ast.Name) and f.id in functions

    return [c for c in calls if clock(c)]


def _tests(tree: ast.Module) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """The module's test functions: at its top level and in its classes."""
    found = []
    for node in tree.body:
        for fn in node.body if isinstance(node, ast.ClassDef) else [node]:
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith(
                "test"
            ):
                found.append(fn)
    return found


def _asserts_a_duration(fn: ast.FunctionDef | ast.AsyncFunctionDef, clocks: set[int]) -> bool:
    nodes = list(ast.walk(fn))
    readings: set[str] = set()
    durations: set[str] = set()

    def reading(node: ast.AST) -> bool:
        return any(
            id(n) in clocks or (isinstance(n, ast.Name) and n.id in readings)
            for n in ast.walk(node)
        )

    def duration(node: ast.AST) -> bool:
        for n in ast.walk(node):
            if isinstance(n, ast.Name) and n.id in durations:
                return True
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Sub):
                if reading(n.left) or reading(n.right):
                    return True
        return False

    assigns: list[tuple[set[str], ast.expr]] = []
    for n in nodes:
        if isinstance(n, ast.Assign):
            assigns.append(({t.id for t in n.targets if isinstance(t, ast.Name)}, n.value))
        elif isinstance(n, ast.AnnAssign) and n.value is not None:
            assigns.append(({n.target.id} if isinstance(n.target, ast.Name) else set(), n.value))
    for _ in range(3):  # a name bound from a name bound from a reading
        for names, value in assigns:
            if duration(value):
                durations |= names
            elif reading(value):
                readings |= names
    for node in nodes:
        if isinstance(node, ast.Assert):
            for cmp in ast.walk(node.test):
                if isinstance(cmp, ast.Compare) and any(isinstance(o, _ORDERED) for o in cmp.ops):
                    if any(duration(side) for side in [cmp.left, *cmp.comparators]):
                        return True
    return False


def timing_asserts(tree: ast.Module) -> list[str]:
    """The tests that assert an order on a duration read off the wall clock.

    A duration is a subtraction with a clock reading on either side, or a name bound to one; a
    clock reading is a call of a wall clock (:func:`_clock_calls`), or a name bound to one.
    ``assert before <= stamp <= after`` orders readings, not a duration, and passes. Only a test
    that reads the clock in its own body is read.
    """
    calls = _clock_calls(tree)
    if not calls:
        return []
    lines = sorted(c.lineno for c in calls)
    clocks = {id(c) for c in calls}
    found = []
    for fn in _tests(tree):
        end = fn.end_lineno or fn.lineno
        if any(fn.lineno <= line <= end for line in lines) and _asserts_a_duration(fn, clocks):
            found.append(fn.name)
    return found


def large_property_runs(tree: ast.Module) -> list[int]:
    """The ``max_examples`` a module sets at :data:`LARGE_PROPERTY_RUN` or more."""
    return [
        kw.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        for kw in node.keywords
        if kw.arg == "max_examples"
        and isinstance(kw.value, ast.Constant)
        and type(kw.value.value) is int
        and kw.value.value >= LARGE_PROPERTY_RUN
    ]


def deep_reasons(path: str, text: str, facts: Facts) -> tuple[str, ...]:
    """Why the module at *path* may only be deep, from its text and the tree's lists."""
    why: list[str] = []
    if path in facts.waits:
        why.append(f"a test in it waits on a fixed sleep ({_WAITS} in {CONTRACT})")
    cap = facts.caps.get(path, 0)
    if cap > facts.default_cap:
        why.append(f"it sets a {cap:g} s timeout, past the suite's {facts.default_cap} s")
    if path in facts.quarantined:
        why.append(f"a test in it is quarantined ({QUARANTINE})")
    if _NESTED.search(text):
        why.append("it starts a nested pytest")
    clock = any(word in text for word in _CLOCK_WORDS)
    if clock or "max_examples" in text:
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return (*why, "it does not parse")
        for name in timing_asserts(tree) if clock else ():
            why.append(f"{name} asserts on a duration read off the wall clock")
        for n in large_property_runs(tree) if "max_examples" in text else ():
            why.append(f"it runs a property test of {n} examples")
    return tuple(why)


def _setting(config: Mapping[str, object], name: str) -> list[object]:
    """A list setting of pytest's in a ``pyproject.toml``: ``[tool.pytest.ini_options]``."""
    value: object = config
    for key in ("tool", "pytest", "ini_options", name):
        value = value.get(key, {}) if isinstance(value, Mapping) else {}
    return list(value) if isinstance(value, list) else []


def _toml(root: Path, rel: str, problems: list[str]) -> dict[str, object]:
    try:
        return tomllib.loads((root / rel).read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        problems.append(f"{rel} cannot be read ({type(exc).__name__}), so no quick module is held")
        return {}


def _listed_waits(root: Path, problems: list[str]) -> frozenset[str]:
    """The modules of the tests ``SLEEPS_THAT_STAY`` lists, read off the contract's source."""
    try:
        tree = ast.parse((root / CONTRACT).read_text(encoding="utf-8"))
    except (OSError, SyntaxError) as exc:
        problems.append(f"{CONTRACT} cannot be read ({type(exc).__name__}): its {_WAITS} neither")
        return frozenset()
    for node in tree.body:
        target: ast.expr | None = None
        value: ast.expr | None = None
        if isinstance(node, ast.AnnAssign):
            target, value = node.target, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        if isinstance(target, ast.Name) and target.id == _WAITS and value is not None:
            try:
                listed = ast.literal_eval(value)
            except ValueError:
                break
            return frozenset(site[0] for site in listed)
    problems.append(f"{CONTRACT} holds no literal {_WAITS}, so no quick module's waits are held")
    return frozenset()


def facts(root: Path) -> Facts:
    """What the tree's lists say of its test modules."""
    problems: list[str] = []
    marks = _toml(root, TIMEOUT_MARKS, problems).get("mark", [])
    caps: dict[str, float] = {}
    for mark in marks if isinstance(marks, list) else []:
        site, cap = str(mark.get("site", "")), mark.get("cap", 0)
        rel = site.split("::", 1)[0]
        number = float(cap) if isinstance(cap, (int, float)) and not isinstance(cap, bool) else 0.0
        caps[rel] = max(caps.get(rel, 0.0), number)
    entries = _toml(root, QUARANTINE, problems).get("entry", [])
    quarantined = frozenset(
        str(e.get("nodeid", "")).split("::", 1)[0]
        for e in (entries if isinstance(entries, list) else [])
        if isinstance(e, dict)
    )
    addopts = _setting(_toml(root, "pyproject.toml", problems), "addopts")
    found = [m.group(1) for a in addopts for m in [re.fullmatch(r"--timeout=(\d+)", str(a))] if m]
    if not found:
        problems.append("pyproject.toml's addopts set no --timeout, so no longer one can be told")
    return Facts(
        waits=_listed_waits(root, problems),
        caps=caps,
        quarantined=quarantined,
        default_cap=int(found[0]) if found else 0,
        problems=tuple(problems),
    )


def module_paths(root: Path) -> list[str]:
    """Every test module: the repository's ``tests/``, then each package's, by path."""
    found = [p.relative_to(root).as_posix() for p in rails_census.test_modules(root)]
    for package in sorted((root / PACKAGES).glob("*/tests")):
        found += [p.relative_to(root).as_posix() for p in rails_census.test_modules(package.parent)]
    return found


def census(
    root: Path,
    known: Facts | None = None,
    graph: selector.Graph | None = None,
    modules: bool = True,
) -> list[Module]:
    """Every test module with its tiers, its module and why it may only be deep. *graph* is
    ``tools.ci select``'s import graph of *root* (read from it when not given); with *modules*
    false and no graph given, no graph is read and every module's module is ``""``, which is all
    the tier rule (:func:`violations`) needs."""
    known = facts(root) if known is None else known
    if graph is None and modules:
        graph = graph_of(root)
    listed, _problems = listed_tiers(root)
    out: list[Module] = []
    for rel in module_paths(root):
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
        marks = marks_of(text)
        own = marks & frozenset(TIERS)
        tier = listed.get(rel)
        read = graph.facts.get(rel) if graph is not None else None
        imports = [name for name, _top in read.imports] if read else []
        module = module_of(rel, imports, read.paths if read else ()) if graph is not None else ""
        why = deep_reasons(rel, text, known)
        tiers = own | ({tier} if tier else set())
        out.append(Module(rel, frozenset(tiers), module, why, "security" in marks, tier, own))
    return out


def registered(root: Path) -> list[str]:
    """The pytest settings files that do not register both tiers as markers."""
    bad = []
    for config in [root / "pyproject.toml", *sorted((root / PACKAGES).glob("*/pyproject.toml"))]:
        if not (config.parent / "tests").is_dir():
            continue
        try:
            options: dict[str, object] = tomllib.loads(config.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            options = {}
        names = {str(m).split(":", 1)[0].strip() for m in _setting(options, "markers")}
        for tier in TIERS:
            if tier not in names:
                rel = config.relative_to(root).as_posix()
                bad.append(f"{rel} registers no `{tier}` marker, so pytest cannot select it")
    return bad


# ── a security-marked deep module's closure ───────────────────────────────────────────────────

#: The calls that start a child, by the module they come from.
_SPAWNS: dict[str, frozenset[str]] = {
    "subprocess": frozenset(
        {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}
    ),
    "asyncio": frozenset({"create_subprocess_exec", "create_subprocess_shell"}),
    "os": frozenset(
        {"system", "popen", "fork", "forkpty", "execv", "execve", "execvp", "execvpe"}
        | {"spawnv", "spawnvp", "posix_spawn", "posix_spawnp"}
    ),
    "multiprocessing": frozenset({"Process", "Pool", "get_context"}),
}
#: The calls whose child runs a shell line.
_SHELLS = frozenset(
    {"asyncio.create_subprocess_shell", "os.system", "os.popen"}
    | {"subprocess.getoutput", "subprocess.getstatusoutput"}
)
#: A program whose name starts with one of these may run PersonalClaw's own code.
_PYTHONS = ("python", "pytest", "personalclaw", "uv", "pip")


def _spawn_names(tree: ast.Module) -> dict[str, str]:
    """Each local name a module binds to a spawning module (``import subprocess as sp``), or to
    one of its calls (``from subprocess import run``, as ``subprocess.run``)."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.asname or a.name: a.name for a in node.names if a.name in _SPAWNS}
        elif isinstance(node, ast.ImportFrom) and node.module in _SPAWNS:
            calls = _SPAWNS[node.module]
            out |= {
                a.asname or a.name: f"{node.module}.{a.name}" for a in node.names if a.name in calls
            }
    return out


def _spawn_kind(call: ast.Call, names: Mapping[str, str]) -> str:
    f = call.func
    if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
        module = names.get(f.value.id, "")
        return f"{module}.{f.attr}" if module and f.attr in _SPAWNS[module] else ""
    if isinstance(f, ast.Name) and "." in names.get(f.id, ""):
        return names[f.id]
    return ""


def _may_run_python(text: str) -> bool:
    return any(Path(word).name.startswith(_PYTHONS) for word in text.split())


def child_gaps(text: str) -> list[str]:
    """Each child a module starts that the import graph cannot follow: a nested pytest, a fork or
    ``multiprocessing``, and a command that runs Python, PersonalClaw or pytest, or that the module
    builds at run time. A named program such as ``git`` or ``bash`` runs none of PersonalClaw's
    code, and is no gap."""
    gaps: list[str] = []
    if _NESTED.search(text):
        gaps.append("it starts a nested pytest")
    if not any(word in text for word in _SPAWNS):
        return gaps
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [*gaps, "it does not parse"]
    names = _spawn_names(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        kind = _spawn_kind(node, names)
        if not kind:
            continue
        first = node.args[0] if node.args else None
        if kind.startswith("multiprocessing") or kind in ("os.fork", "os.forkpty"):
            gaps.append(f"line {node.lineno}: {kind} runs Python the import graph does not follow")
            continue
        if kind in _SHELLS:
            if isinstance(first, ast.Constant) and isinstance(first.value, str):
                if not _may_run_python(first.value):
                    continue
            gaps.append(f"line {node.lineno}: {kind} runs a shell line that may start Python")
            continue
        program = first
        if kind != "asyncio.create_subprocess_exec" and isinstance(first, (ast.List, ast.Tuple)):
            program = first.elts[0] if first.elts else None
        if isinstance(program, ast.Constant) and isinstance(program.value, str):
            if not _may_run_python(program.value):
                continue
        shown = ast.unparse(program) if program is not None else "a child"
        gaps.append(f"line {node.lineno}: {kind} starts {shown}")
    return gaps


def graph_of(root: Path) -> selector.Graph:
    """``tools.ci select``'s import graph of *root*: of what git tracks there and its untracked
    files, or, where *root* is no checkout, of every ``.py`` under select's roots; with an edge from
    each ``src/`` spawner to the package's modules its children run (:func:`add_child_edges`)."""
    try:
        graph = selector.load_graph(root, working_tree=True)
    except selector.Refused:
        paths = sorted(
            p.relative_to(root).as_posix()
            for top in selector.ROOTS
            for p in (root / top).rglob("*.py")
            if "__pycache__" not in p.parts
        )
        has_init = {posixpath.dirname(p): True for p in paths if p.endswith("/__init__.py")}
        facts = selector.read_facts(root, paths, has_init)
        tops = frozenset(p.name for p in root.iterdir())
        graph = selector.build(root, paths, facts, tops)
    add_child_edges(graph)
    return graph


def src_children() -> dict[str, tuple[str, ...]]:
    """Every ``src/`` spawner the gap lists name, with the package's modules its children run."""
    return {**security_gaps.SRC_CHILDREN, **security_gaps.SRC_CHILDREN_BY_SEAM}


def add_child_edges(graph: selector.Graph) -> None:
    """Edges from each ``src/`` spawner to the modules its children run, as if it imported them:
    a security test's closure then holds them, and a change to one reaches the test."""
    for spawner, children in src_children().items():
        if spawner not in graph.nodes:
            continue
        for child in children:
            for prefix in selector._prefixes(child):
                graph.importers.setdefault(prefix, set()).add(spawner)


def _child_modules_declared(root: Path) -> list[str]:
    """``_frozen_child.CHILD_MODULES``: every module the gateway starts as ``python -m``."""
    rel = "src/personalclaw/_frozen_child.py"
    try:
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return []
    for node in tree.body:
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "CHILD_MODULES" and node.value is not None:
                return [str(m) for m in ast.literal_eval(node.value)]
    return []


def src_child_problems(root: Path, graph: selector.Graph) -> list[str]:
    """Where ``security_gaps.SRC_CHILDREN`` no longer says what the package's children run."""
    listed = "tools/ci/security_gaps.py"
    bad: list[str] = []
    spawners = set()
    for path in sorted(p for p in graph.nodes if p.startswith("src/")):
        try:
            if child_gaps((root / path).read_text(encoding="utf-8")):
                spawners.add(path)
        except OSError:
            continue
    for path in sorted(spawners - set(security_gaps.SRC_CHILDREN)):
        bad.append(
            f"{path} starts a child the import graph does not follow: say in {listed}'s"
            " SRC_CHILDREN which of the package's modules it runs (none, for another program)"
        )
    for path in sorted(set(security_gaps.SRC_CHILDREN) - spawners):
        bad.append(f"{path} is in {listed}'s SRC_CHILDREN, but starts no such child now")
    for path in sorted(security_gaps.SRC_CHILDREN_BY_SEAM):
        if path not in graph.nodes:
            bad.append(
                f"{path} is in {listed}'s SRC_CHILDREN_BY_SEAM, but is no module the tree has"
            )
    run = {child for children in src_children().values() for child in children}
    for child in sorted(run):
        if child not in graph.by_name:
            bad.append(f"{listed} names {child} as a child's module, which the tree does not have")
    declared = _child_modules_declared(root)
    if not declared:
        bad.append("src/personalclaw/_frozen_child.py's CHILD_MODULES cannot be read")
    for child in declared:
        if child not in run:
            bad.append(
                f"{child} is a child module the gateway starts, and no SRC_CHILDREN entry runs it"
            )
    return bad


def _forward(graph: selector.Graph) -> dict[str, set[str]]:
    """Each node to the nodes it reaches in one step: an import, a fixture, a listed load."""
    out: dict[str, set[str]] = {}
    for name, importers in graph.importers.items():
        targets = graph.by_name.get(name, ())
        for importer in importers:
            out.setdefault(importer, set()).update(targets)
    return out


def closure_gaps(
    found: Sequence[Module], root: Path, graph: selector.Graph
) -> dict[str, list[str]]:
    """For each security-marked deep suite module, why its closure cannot be shown complete: each
    gap :func:`child_gaps` finds in it, or in a module under ``tests/`` its closure reaches, or in
    a ``src/`` spawner no entry declares; and each module of its closure the graph could not read
    (a module that does not parse, a dynamic import ``tools.ci select``'s list does not hold),
    which leaves a closure through it unknown and so fails, never passes."""
    forward = _forward(graph)
    broken = {path: fact.error for path, fact in graph.facts.items() if fact.error}
    loose = {path for path, _call in selector.unlisted(graph, selector.read_listed(root))}
    texts: dict[str, list[str]] = {}

    def gaps_in(path: str) -> list[str]:
        if path not in texts:
            try:
                texts[path] = child_gaps((root / path).read_text(encoding="utf-8"))
            except OSError as exc:
                texts[path] = [f"it cannot be read ({type(exc).__name__})"]
        return texts[path]

    out: dict[str, list[str]] = {}
    for m in found:
        if not (m.security and m.tier == "deep" and m.module != "rails"):
            continue
        if m.path.startswith(PACKAGES + "/"):
            continue
        seen, todo = {m.path}, [m.path]
        while todo:
            for nxt in forward.get(todo.pop(), ()):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        gaps = [f"{m.path}: {g}" for g in gaps_in(m.path)]
        for helper in sorted(p for p in seen if p.startswith("tests/") and p != m.path):
            gaps += [f"{helper}, which it imports: {g}" for g in gaps_in(helper)]
        declared = src_children()
        for spawner in sorted(p for p in seen if p.startswith("src/") and p not in declared):
            gaps += [f"{spawner}, in its closure: {g}" for g in gaps_in(spawner)]
        for path in sorted(seen & set(broken)):
            gaps.append(f"{path}, in its closure, cannot be read ({broken[path]})")
        for path in sorted(seen & loose):
            gaps.append(f"{path}, in its closure, imports by a name select's list does not hold")
        out[m.path] = gaps
    return out


def violations(root: Path, known: Facts | None = None) -> list[str]:
    """Every way the tree breaks the tier rule, one line each; an empty census is one too. It
    reads each module's text and the tree's lists, never the import graph, so the quick rail that
    holds it costs a read of the suite; :func:`closure_violations` holds the rest."""
    known = facts(root) if known is None else known
    found = census(root, known, modules=False)
    listed, problems = listed_tiers(root)
    bad = list(known.problems) + registered(root) + problems
    if not found:
        bad.append(f"{root / 'tests'} holds no test modules, so the census checked nothing")
    paths = {m.path for m in found}
    bad += [
        f"{TIER_LIST} lists {path}, which is no test module: take its line out"
        for path in sorted(set(listed) - paths)
    ]
    for m in found:
        if not m.tiers:
            bad.append(
                f"{m.path} has no tier: add `pytestmark = pytest.mark.quick` (or `deep`), in a"
                " list beside a mark it already has"
            )
        elif m.listed and m.own:
            bad.append(
                f"{m.path} has its tier twice, in its own pytestmark and in {TIER_LIST}: take its"
                " line out of the list"
            )
        elif len(m.tiers) > 1:
            bad.append(f"{m.path} names both tiers; a module is one or the other")
        elif m.security and m.listed == "deep":
            bad.append(
                f"{m.path} is security-marked and {TIER_LIST} lists it deep: a deep security test"
                " names its tier beside pytest.mark.security in its own pytestmark; take its line"
                " out and mark it there"
            )
        elif m.tier == "quick":
            fix = f"make its line in {TIER_LIST} deep" if m.listed else "mark it deep"
            bad += [
                f"{m.path} is quick, but {why}: {fix}, or take that out" for why in m.deep_reasons
            ]
    return bad


def closure_violations(
    root: Path,
    known: Facts | None = None,
    graph: selector.Graph | None = None,
    gaps: Mapping[str, str] | None = None,
    reaches: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """Where a security-marked deep module's import closure cannot be shown complete and no list
    says so, and where ``security_gaps.GAPS`` or ``REACHES`` no longer matches the tree. *gaps*
    and *reaches* stand in for the lists (a planted tree's own); *graph* is read when not given."""
    known = facts(root) if known is None else known
    graph = graph_of(root) if graph is None else graph
    gaps = security_gaps.GAPS if gaps is None else gaps
    reaches = security_gaps.REACHES if reaches is None else reaches
    found = census(root, known, graph)
    bad: list[str] = []
    measured = closure_gaps(found, root, graph)
    listed = "tools/ci/security_gaps.py"
    for path, why in sorted(measured.items()):
        if why and path not in gaps and path not in reaches:
            bad.append(
                f"{path} is security-marked and deep, but its closure cannot be shown complete"
                f" ({why[0]}): mark it quick and make it fit the quick tier, or name what its"
                f" children run in {listed}'s REACHES"
            )
    for name, entries in (("GAPS", gaps), ("REACHES", reaches)):
        for path in sorted(entries):
            if not measured.get(path):
                bad.append(
                    f"{path} is in {listed}'s {name}, but it is no security-marked deep module"
                    " whose closure has a gap: take its entry out"
                )
    for path in sorted(set(gaps) & set(reaches)):
        bad.append(
            f"{path} is in both GAPS and REACHES: a module leaves GAPS when REACHES names it"
        )
    for path, prefixes in sorted(reaches.items()):
        for prefix in prefixes:
            if not (root / prefix).exists():
                bad.append(f"{path}'s REACHES names {prefix}, which is no path in the tree")
    return bad


# ── what a run selects ────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Step:
    """One run a half asks for: its pytest (or vitest, Playwright...) command and its files."""

    half: str
    label: str
    argv: tuple[str, ...]
    cwd: str
    files: int
    #: The files it runs, when the half names them (``--dry-run`` prints them).
    paths: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    gate: bool = False


@dataclass(frozen=True)
class Ask:
    """What a run was asked for: a verb, modules, and the paths a diff touches (None: no diff)."""

    verb: str
    modules: tuple[str, ...] = ()
    changed: tuple[str, ...] | None = None
    workers: int = 4
    #: A release cut's run (``--since``): every deep rail joins it, whatever changed.
    cut: bool = False


def changed_paths(root: Path, base: str, working_tree: bool) -> list[str]:
    """The paths that differ from where *base* and HEAD meet (``tools.ci select``'s reading):
    the commits since, and with *working_tree* the checkout and its untracked files too. When
    :data:`TIER_LIST` is one of them, each module whose line there changed (:func:`retiered`) is
    one too: a module's tier moving in the list changes that module, as its own mark's would."""
    try:
        changed = selector.changed_paths(root, base, working_tree)
        if TIER_LIST not in changed:
            return changed
        meet = selector._git(root, "merge-base", base, "HEAD").strip()
    except selector.Refused as exc:
        raise SystemExit(f"tier: {exc}") from exc
    list_path = root / TIER_LIST
    if working_tree:
        after = list_path.read_text(encoding="utf-8") if list_path.is_file() else ""
    else:
        after = _list_at(root, "HEAD")
    moved = retiered(_list_at(root, meet), after)
    return sorted(set(changed) | {q for q in moved if (root / q).is_file()})


def retiered(before: str, after: str) -> set[str]:
    """The modules whose line in :data:`TIER_LIST` differs between the texts *before* and
    *after*: one added, taken out, or given the other tier."""
    old, new = read_tier_list(before)[0], read_tier_list(after)[0]
    return {q for q in old.keys() | new.keys() if old.get(q) != new.get(q)}


def _list_at(root: Path, rev: str) -> str:
    """:data:`TIER_LIST`'s text at *rev*, empty where *rev* holds no list."""
    try:
        return selector._git(root, "show", f"{rev}:{TIER_LIST}")
    except selector.Refused:
        return ""


def _source_files(module: str, root: Path) -> list[str]:
    """Every file of a module, as a diff that changed all of it would name them."""
    if module == "ci":
        whole = {root / q for q in selector.WHOLE}
        ci = root / "tools" / "ci"
        return sorted(
            q.relative_to(root).as_posix()
            for q in ci.rglob("*")
            if q.is_file() and q not in whole and "__pycache__" not in q.parts
        )
    if module in ("harness", "scripts"):
        bases = [root / module]
    else:
        pkg = root / "src" / "personalclaw"
        bases = [pkg / module, pkg / f"{module}.py"]
    out: list[str] = []
    for base in bases:
        if base.is_file():
            out.append(base.relative_to(root).as_posix())
        elif base.is_dir():
            out += sorted(
                q.relative_to(root).as_posix()
                for q in base.rglob("*")
                if q.is_file() and "__pycache__" not in q.parts
            )
    return out


def known_modules(root: Path) -> list[str]:
    """Every module a changed path can belong to: each top-level name under
    ``src/personalclaw``, and ``ci``, ``harness`` and ``scripts``."""
    pkg = root / "src" / "personalclaw"
    names = {
        q.stem if q.suffix == ".py" else q.name
        for q in (pkg.iterdir() if pkg.is_dir() else ())
        if (q.is_dir() and q.name != "__pycache__") or (q.suffix == ".py" and q.stem != "__init__")
    }
    return sorted(names | {"ci", "harness", "scripts"})


def deep_suite(
    changed: Sequence[str],
    found: Sequence[Module],
    root: Path,
    graph: selector.Graph | None = None,
) -> tuple[dict[str, str], str]:
    """The deep suite modules for a change to *changed*, each with why, and why every deep module
    when that is the answer (a :data:`WHOLE_TREE` path, or what ``tools.ci select`` takes the
    whole suite for: a conftest, a module that cannot be parsed, a dynamic import not listed).

    - the deep modules of each module the change touches (a source file's, or a changed test
      module's own), and every deep test module it touches, a rail among them;
    - every deep module that imports a changed helper under ``tests/``, at any depth;
    - every deep module that names a changed path in a path literal, or, for a path no module
      holds (:data:`NAMED_ONLY`), a folder holding it;
    - every security-marked deep module whose import closure the change reaches (select's
      graph, at any depth); one ``security_gaps.GAPS`` lists, for any change under ``src/`` or
      ``tests/``; one ``security_gaps.REACHES`` names, for a change under a path it names.

    *graph* is select's import graph of *root* (read from it when not given).
    """
    deep = [m for m in found if m.tier == "deep" and not m.path.startswith(PACKAGES + "/")]
    suite = [m for m in deep if m.module != "rails"]
    universe = sorted(m.path for m in suite)
    whole = [
        f"{q} changed ({what})"
        for q in changed
        for kind, what in [path_class(q)]
        if kind == "whole"
    ]
    if graph is None:
        graph = graph_of(root)
    listed = selector.read_listed(root)
    why_whole = whole[0] if whole else selector.select(changed, graph, listed, universe).whole
    if why_whole:
        return {path: why_whole for path in universe}, why_whole
    picked: dict[str, str] = {}

    def take(path: str, why: str) -> None:
        picked.setdefault(path, why)

    by_path = {m.path: m for m in found}
    for q in changed:
        kind, what = path_class(q)
        mine = by_path.get(q)
        if mine is not None and mine.tier == "deep":
            take(q, "it changed")
        name = what if kind == "module" else (mine.module if mine else "")
        if name and name not in ("rails", "(none)"):
            for m in suite:
                if m.module == name:
                    take(m.path, f"a test of {name}, which {q} changed")
        for at in [q, *selector._ancestors(q)] if kind == "named" else [q]:
            for namer in sorted(graph.named.get(at, ())):
                if namer in by_path and by_path[namer] in deep:
                    take(namer, f"it names {at}")
    for q in changed:
        entry = _under(q, READ_BY)
        for reader in READ_BY.get(entry, ()) if entry else ():
            if reader in by_path and by_path[reader] in deep:
                take(reader, f"it reads {entry} (READ_BY)")
    helpers = [q for q in changed if path_class(q)[0] == "tests" and q not in by_path]
    if helpers:
        nodes, names, _ = selector.starts(helpers, graph, listed)
        for path in selector.walk(graph, nodes, names):
            if path in by_path and by_path[path] in suite:
                take(path, f"it imports a changed helper ({', '.join(helpers)})")
    nodes, names, _ = selector.starts(changed, graph, listed)
    reached = selector.walk(graph, nodes, names)
    for m in suite:
        if m.security and m.path in reached:
            take(m.path, "a security test whose import closure the change reaches")
    if any(q.startswith(("src/", "tests/")) for q in changed):
        for m in suite:
            if m.path in security_gaps.GAPS:
                take(m.path, "listed in tools/ci/security_gaps.py's GAPS")
    for path, prefixes in security_gaps.REACHES.items():
        if path in universe and any(q.startswith(tuple(prefixes)) for q in changed):
            take(path, "its REACHES entry names a changed path")
    return dict(sorted(picked.items())), ""


def deep_rails(paths: Sequence[str], found: Sequence[Module], root: Path) -> tuple[list[str], str]:
    """The deep rails ``rails select`` names for *paths*, from what each rail read on main (an
    added path under a folder a rail walks among them), and why every deep rail when it cannot
    say."""
    deep = sorted(m.path for m in found if m.module == "rails" and m.tier == "deep")
    if not paths or not deep:
        return [], ""
    argv = [sys.executable, "-m", "tools.ci", "rails", "select", "--root", str(root)]
    done = subprocess.run([*argv, "--paths", *paths], cwd=root, capture_output=True, text=True)
    if done.returncode != 0:
        said = (done.stderr.strip().splitlines() or ["it gave no reason"])[-1]
        return deep, f"rails select gave no list ({said})"
    named = {line.split("\t", 1)[0].strip() for line in done.stdout.splitlines()}
    return sorted(named.intersection(deep)), ""


#: The file the ``security-deep`` job's first step writes and its pytest run reads.
SECURITY_LIST = "security-deep.txt"


def security_deep(found: Sequence[Module]) -> list[str]:
    """Every security-marked deep suite module: what ``security-deep`` runs when it cannot pick."""
    return sorted(
        m.path
        for m in found
        if m.security
        and m.tier == "deep"
        and m.module != "rails"
        and not m.path.startswith(PACKAGES + "/")
    )


#: The rail that holds every security-marked deep module's closure to the tree: deep, since it
#: reads the import graph, and so run in every security pick, which runs on every pull request.
CLOSURE_RAIL = "tests/rails/test_every_security_closure_is_complete_tree.py"


def security_pick(root: Path, base: str) -> tuple[dict[str, str], str]:
    """The files the ``security-deep`` job runs for the diff from *base*, each with why, and why
    every security-marked deep module when the pick cannot be trusted. :data:`CLOSURE_RAIL` is in
    every pick, so the closure rules guard every change, whatever module it touches.
    """
    picked, why = _security_pick(root, base)
    return {**picked, CLOSURE_RAIL: "the security closure rail: every run"}, why


def _security_pick(root: Path, base: str) -> tuple[dict[str, str], str]:
    """:func:`security_pick` before the closure rail joins it.

    Every run takes each module ``security_gaps.GAPS`` lists, and every other security-marked
    deep module the diff reaches through its import closure (:func:`deep_suite`). It takes them
    all, saying why, when the diff cannot be read (a base the checkout lacks), when a changed path
    maps to no half or reaches every test (a :data:`WHOLE_TREE` path, what ``tools.ci select``
    takes the whole suite for), and on any error: a pick that failed never runs only the listed
    modules.
    """
    found: Sequence[Module] = []
    try:
        found = census(root)
        every = security_deep(found)
        changed = changed_paths(root, base, working_tree=False)
        missing = unmapped(changed)
        if missing:
            raise ValueError(f"{missing[0]} maps to no half")
        picks, whole = deep_suite(changed, found, root)
        if whole:
            return {path: whole for path in every}, whole
        chosen = {path: why for path, why in picks.items() if path in set(every)}
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - any failure runs them all
        every = security_deep(found) if found else []
        why = f"the pick failed ({type(exc).__name__}: {exc})"
        if not every:
            raise
        return {path: why for path in every}, why
    for path in security_gaps.GAPS:
        chosen[path] = "listed in tools/ci/security_gaps.py's GAPS: every run"
    return dict(sorted(chosen.items())), ""


def security_shard(picked: Sequence[str], shard: int, shards: int) -> list[str]:
    """Shard *shard* of *shards* (1-based) of a security pick, for a sharded job that runs it:
    ``security-deep``'s Linux shards, and the macOS suite's beside its own files.

    A module's shard never depends on what else the pick holds, since each shard picks for itself
    and a late one in the merge queue may read a newer base and a shorter pick: the ``GAPS``
    modules, in every pick, are dealt by their place in ``GAPS``, so every shard holds one while
    ``GAPS`` lists as many as there are shards, and every other module goes to the shard a stable
    hash of its path names. So each module of any shard's pick runs in exactly one shard.
    """
    if not 1 <= shard <= shards:
        raise ValueError(f"shard {shard}/{shards} is no shard")
    gaps = sorted(security_gaps.GAPS)

    def owner(path: str) -> int:
        if path in security_gaps.GAPS:
            return gaps.index(path) % shards
        return int(hashlib.sha256(path.encode("utf-8")).hexdigest()[:8], 16) % shards

    return sorted(path for path in picked if owner(path) == shard - 1)


def _pytest(files: Sequence[str], workers: int) -> tuple[str, ...]:
    argv = [sys.executable, "-m", "pytest", "-q"]
    if workers > 1:
        argv += ["-n", str(workers), "--dist", "worksteal"]
    return (*argv, *files)


def explain(ask: Ask, root: Path, found: Sequence[Module] | None = None) -> dict[str, str]:
    """The ``py`` half's files for *ask*, each with why it runs."""
    found = census(root) if found is None else found
    ours = [m for m in found if not m.path.startswith(PACKAGES + "/")]
    if ask.verb == "quick":
        return {m.path: "quick" for m in ours if m.tier == "quick"}
    changed = list(ask.changed or ())
    for name in ask.modules:
        changed += _source_files(name, root)
    changed = sorted(set(changed))
    picked: dict[str, str] = {}
    whole = ""
    if changed:
        picked, whole = deep_suite(changed, ours, root)
        if whole:
            print(f"tier: deep py takes every deep test: {whole}", file=sys.stderr)
    elif not ask.cut:
        return {}
    rails_deep = [m.path for m in ours if m.tier == "deep" and m.module == "rails"]
    if ask.cut or whole:
        for path in rails_deep:
            picked.setdefault(path, "a release cut runs every deep rail" if ask.cut else whole)
    else:
        rails, why = deep_rails(changed, ours, root)
        if why:
            print(f"tier: deep py takes every deep rail: {why}", file=sys.stderr)
        for path in rails:
            picked.setdefault(path, why or "rails select names it for a changed path")
    return dict(sorted(picked.items()))


def py_plan(ask: Ask, root: Path, found: Sequence[Module] | None = None) -> list[Step]:
    """The ``py`` half: the repository's own pytest modules for *ask*."""
    files = list(explain(ask, root, found))
    if not files:
        return []
    return [Step("py", ask.verb, _pytest(files, ask.workers), str(root), len(files), tuple(files))]


def py_modules(root: Path) -> list[tuple[str, str, str]]:
    """The ``py`` half's map: (tier, module, path) for each of its test modules."""
    return [(m.tier or "UNTIERED", m.module, m.path) for m in census(root)]


# why: docs/architecture/tooling.md#javascript-deep-runs
#: The halves a run dispatches to, by name: each plans its own runner's steps for an ask. The
#: web, desktop and e2e halves each plan in their own module of ``tools/ci``.
HALVES: dict[str, Callable[[Ask, Path], list[Step]]] = {
    "py": lambda ask, root: py_plan(ask, root),
    "web": lambda ask, root: _js(tier_web, ask, root),
    "desktop": lambda ask, root: _js(tier_desktop, ask, root),
    "e2e": lambda ask, root: _js(tier_e2e, ask, root),
}


def _js(half: Any, ask: Ask, root: Path) -> list[Step]:
    steps: list[Step] = half.plan(
        ask.verb, list(ask.modules), list(ask.changed or ()), root, ask.cut
    )
    return steps


def js_modules(root: Path) -> list[str]:
    return sorted(
        {m for half in (tier_web, tier_desktop, tier_e2e) for m in half.known_modules(root)}
    )


#: Each half's map of a changed path: whether the path is its to judge. A deep run over a diff
#: refuses a path no half maps, naming it.
MAPS: dict[str, Callable[[str], object]] = {
    "py": lambda path: path_class(path)[0],
    "web": tier_web.module_of_path,
    "desktop": tier_desktop.module_of_path,
    "e2e": tier_e2e.module_of_path,
}


def unmapped(paths: Iterable[str]) -> list[str]:
    """The paths no half maps (:data:`MAPS`), which a deep run over a diff refuses."""
    return [q for q in paths if not any(maps(q) for maps in MAPS.values())]


def untested(paths: Iterable[str], graph: selector.Graph) -> list[str]:
    """The named-only paths no test reads, which a deep run over a diff refuses rather than pass
    quietly: no test module names the path or a folder holding it in a path literal, and
    :data:`READ_BY` names none for it. An :func:`inert` path and one another half maps
    (:data:`OTHER_HALVES`) are left out."""
    out = []
    for q in paths:
        kind, _ = path_class(q)
        if kind != "named" or inert(q) or _under(q, OTHER_HALVES) or _under(q, READ_BY):
            continue
        readers = (n for at in [q, *selector._ancestors(q)] for n in graph.named.get(at, ()))
        if not any(n.startswith("tests/") for n in readers):
            out.append(q)
    return out


def run(ask: Ask, root: Path = ROOT, dry: bool = False) -> int:
    """Every half's steps for *ask*, one after another; the worst exit code is the run's."""
    worst = 0
    for name, plan in HALVES.items():
        steps = plan(ask, root)
        if not steps:
            print(f"tier: {ask.verb} {name} files=0 wall=0 rc=0 (nothing to run)")
        stopped = ""
        for step in steps:
            if dry:
                shown = [a for a in step.argv if a not in set(step.paths)]
                print(
                    f"tier: {ask.verb} {step.half} files={step.files} (dry run): {' '.join(shown)}"
                )
                if step.paths:
                    print("\n".join(step.paths))
                continue
            if stopped:
                print(f"tier: {ask.verb} {step.half} NOT RUN: {step.label} ({stopped})")
                continue
            missing = [tool for tool in step.needs if not installed(tool, Path(step.cwd), root)]
            if missing:
                # why: docs/architecture/tooling.md#only-what-the-clone-has-installed
                print(
                    f"tier: {ask.verb} {step.half} rc=2: {', '.join(missing)} is not installed in"
                    " this clone: run `npm ci` at the repository root first"
                )
                worst = max(worst, 2)
                stopped = f"{missing[0]} is not installed"
                continue
            start = time.monotonic()
            rc = subprocess.run(list(step.argv), cwd=step.cwd).returncode
            if rc < 0:  # ended by a signal: 128 + its number, as a shell reports it
                rc = 128 - rc
            wall = round(time.monotonic() - start)
            over = ""
            if ask.verb == "quick" and wall > QUICK_BUDGET_S:
                over = f" (past the {QUICK_BUDGET_S} s budget)"
            print(f"tier: {ask.verb} {step.half} files={step.files} wall={wall} rc={rc}{over}")
            worst = max(worst, rc)
            if rc and step.gate:
                stopped = f"{step.label} failed"
    return worst


def installed(tool: str, cwd: Path, root: Path) -> bool:
    for folder in (cwd, *cwd.parents):
        if (folder / "node_modules" / ".bin" / tool).exists():
            return True
        if folder == root:
            break
    return False


def _workers() -> int:
    return int(os.environ.get("TIER_WORKERS", "4"))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ci tier", description=(__doc__ or "").splitlines()[0]
    )
    sub = parser.add_subparsers(dest="verb", required=True)
    quick = sub.add_parser("quick", help="every quick test")
    deep = sub.add_parser("deep", help="the deep tests of modules, of a diff, or since a tag")
    deep.add_argument("modules", nargs="*")
    which = deep.add_mutually_exclusive_group()
    which.add_argument(
        "--changed", action="store_true", help="what the diff against --base touches"
    )
    which.add_argument("--since", metavar="TAG", help="what changed since TAG (a release cut)")
    deep.add_argument("--base", default="origin/main", help="--changed's base (origin/main)")
    deep.add_argument(
        "--why", action="store_true", help="print each file the py half runs, and why"
    )
    for p in (quick, deep):
        p.add_argument("--workers", type=int, default=_workers(), help="pytest workers (4)")
        p.add_argument("--dry-run", action="store_true", help="print what would run, run nothing")
    sub.add_parser("check", help="the rule, without running a test")
    lister = sub.add_parser("list", help="the test modules of a tier, one per line")
    lister.add_argument("tier", choices=(*TIERS, "security"))
    lister.add_argument("--base", default="origin/main", help="security: the diff's base")
    lister.add_argument("--out", help="security: write the files here, one per line")
    lister.add_argument("--shard", help="security: K/N, this shard's part of the pick")
    sub.add_parser("map", help="each test module's tier and module")
    args = parser.parse_args(argv)
    if args.verb == "check":
        graph = graph_of(ROOT)
        done = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z"], capture_output=True, text=True, check=False
        )
        tracked = [q for q in done.stdout.split("\0") if q]
        bad = violations(ROOT) + closure_violations(ROOT, graph=graph)
        bad += src_child_problems(ROOT, graph)
        bad += [f"{q} maps to no module of any half" for q in unmapped(tracked)]
        bad += [f"{q} is named only and no test reads it" for q in untested(tracked, graph)]
        for line in bad:
            print(line, file=sys.stderr)
        print(f"tier: check py problems={len(bad)}")
        return 1 if bad else 0
    if args.verb == "list" and args.tier == "security":
        picked, whole = security_pick(ROOT, args.base)
        if args.shard:
            k, _, n = args.shard.partition("/")
            mine = set(security_shard(list(picked), int(k), int(n)))
            picked = {path: why for path, why in picked.items() if path in mine}
        for path, why in picked.items():
            print(f"{path}\t{why}")
        if args.out:
            Path(args.out).write_text("".join(f"{path}\n" for path in picked), encoding="utf-8")
        listed = sum(1 for path in picked if path in security_gaps.GAPS)
        every = f"; every security-marked deep module: {whole}" if whole else ""
        print(f"tier: security py files={len(picked)} (gaps={listed}){every}")
        return 0
    if args.verb in ("list", "map"):
        for tier_name, module, path in py_modules(ROOT):
            if args.verb == "map":
                print(f"{tier_name}\t{module}\t{path}")
            elif tier_name == args.tier and not path.startswith(PACKAGES + "/"):
                print(path)
        return 0
    if args.verb == "deep" and not (args.modules or args.changed or args.since):
        parser.error("deep needs a module, --changed, or --since TAG")
    if args.verb == "deep" and args.modules:
        known = {*known_modules(ROOT), *js_modules(ROOT)}
        unknown = [name for name in args.modules if name not in known]
        if unknown:
            print(
                f"tier: no module named {', '.join(unknown)}: a module is a top-level name under"
                " src/personalclaw, or ci, harness or scripts, or a web, desktop or e2e module"
                " (web/pages/<page>, web/lib/<area>, web/<area>, web, desktop, e2e); a rail runs"
                " by what it reads: deep --changed",
                file=sys.stderr,
            )
            return 2
    untiered = [m.path for m in census(ROOT) if m.tier is None]
    if untiered:
        print(
            f"tier: {len(untiered)} test module(s) name no tier, or both (first {untiered[0]}):"
            " `python -m tools.ci tier check` says how to fix each",
            file=sys.stderr,
        )
        return 2
    if args.verb == "quick":
        return run(Ask("quick", workers=args.workers), ROOT, args.dry_run)
    changed: list[str] | None = None
    if args.since:
        changed = changed_paths(ROOT, args.since, working_tree=False)
    elif args.changed:
        changed = changed_paths(ROOT, args.base, working_tree=True)
    if changed is not None:
        missing = unmapped(changed)
        quiet = untested([q for q in changed if q not in missing], graph_of(ROOT))
        for q in quiet:
            print(
                f"tier: {q} is named only and no test reads it: name it in a test, list its"
                " readers in READ_BY, or list it in INERT (tools/ci/tier.py)",
                file=sys.stderr,
            )
        if quiet and not missing:
            print(f"tier: deep refuses {len(quiet)} path(s) no test reads", file=sys.stderr)
            return 2
        if missing:
            for q in missing:
                print(
                    f"tier: {q} maps to no module of any half (tools/ci/tier.py)", file=sys.stderr
                )
            print(f"tier: deep refuses {len(missing)} unmapped path(s): map each", file=sys.stderr)
            return 2
    ask = Ask(
        "deep",
        tuple(args.modules),
        None if changed is None else tuple(changed),
        args.workers,
        cut=bool(args.since),
    )
    if args.why:
        for path, why in explain(ask, ROOT).items():
            print(f"{path}\t{why}")
        return 0
    return run(ask, ROOT, args.dry_run)


def quick_main(argv: Sequence[str] | None = None) -> int:
    """``python -m tools.ci quick``."""
    return main(["quick", *(sys.argv[1:] if argv is None else argv)])


def deep_main(argv: Sequence[str] | None = None) -> int:
    """``python -m tools.ci deep``."""
    return main(["deep", *(sys.argv[1:] if argv is None else argv)])


if __name__ == "__main__":
    raise SystemExit(main())
