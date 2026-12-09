from __future__ import annotations

import functools
import os
import re
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from . import tier_lists

HALF = "web"
WEB = "web"
SRC = "web/src/"
DEEPER = ("pages", "lib")
WORKERS = 2
NEEDS = ("vitest",)

# why: docs/architecture/tooling.md#javascript-deep-runs
READS_TREE = re.compile(
    r"@module-tag[ \t]+tree-scan\b|from[ \t]+'[^']*/sourceTree'|\breadFileSync\b"
    r"|\breadSource\b|'node:fs(?:/promises)?'|\?raw['\"]"
)
IMPORT = re.compile(
    r"""(?:from\s+|import\s*\(\s*|import\s+|vi\.mock\(\s*)['"](\.{1,2}/[^'"]+)['"]"""
)
SOURCE_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".json")
TIER_LIST = "web/src/test/tiers.txt"
TEST_FILE = re.compile(r"\.(test|spec)\.tsx?$")
JOB = "web-unit"
RAILS = "web/rails"
# why: docs/architecture/tooling.md#javascript-deep-runs
WHOLE_TREE = (
    "package.json",
    "package-lock.json",
    "mobile/package.json",
    ".nvmrc",
    ".github/workflows/",
    ".github/actions/",
    "tools/ci/",
)
ROOT = Path(__file__).resolve().parents[2]


def whole_tree(path: str, extra: tuple[str, ...] = ()) -> bool:
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in (*WHOLE_TREE, *extra))


def module_of_path(path: str) -> str | None:
    if whole_tree(path):
        return WEB
    if path.startswith(f"{WEB}/e2e/"):
        return None
    if not path.startswith(f"{WEB}/"):
        return RAILS if reaches_outside(_outside(), path) else None
    if not path.startswith(SRC):
        return WEB
    parts = path[len(SRC) :].split("/")
    if len(parts) == 1 or parts[0] == "test":
        return WEB
    if parts[0] in DEEPER:
        return f"{WEB}/{parts[0]}/{parts[1]}" if len(parts) > 2 else f"{WEB}/{parts[0]}"
    return f"{WEB}/{parts[0]}"


def web_test_files(
    root: Path,
    paths: Iterable[Path] | None = None,
    read: Callable[[Path], str] | None = None,
) -> dict[str, tuple[str | None, bool]]:
    listed = sorted(paths) if paths is not None else sorted((root / SRC).rglob("*"))
    reader = read or (lambda p: p.read_text(encoding="utf-8"))
    entries = tier_lists.listed(Path(root) / TIER_LIST)
    out: dict[str, tuple[str | None, bool]] = {}
    for path in listed:
        if not TEST_FILE.search(path.name):
            continue
        text = reader(path)
        rel = path.relative_to(root).as_posix()
        tier, _note = tier_lists.tier_of(entries, rel[len(f"{WEB}/") :], text)
        reads = bool(READS_TREE.search(text)) or imports_outside(root, rel, text)
        out[rel] = (tier, reads)
    return out


def held_rail(root: Path, rel: str, text: str) -> bool:
    entries = tier_lists.listed(Path(root) / TIER_LIST)
    tier, note = tier_lists.tier_of(entries, rel[len(f"{WEB}/") :], text)
    return tier == "quick" and tier_lists.is_security_rail(note)


def imports_outside(root: Path, rel: str, text: str) -> bool:
    web = (Path(root) / WEB).resolve()
    here = (Path(root) / rel).parent
    for spec in IMPORT.findall(text):
        target = Path(os.path.normpath(here / spec.split("?")[0]))
        if not target.is_relative_to(web):
            return True
    return False


def outside_inputs(root: Path) -> tuple[str, ...]:
    from . import catalogue

    cat = catalogue.load((Path(root) / catalogue.CATALOGUE).read_text(encoding="utf-8"))
    return tuple(spec for spec in cat.job(JOB).inputs if not spec.startswith(f"{WEB}/"))


@functools.lru_cache(maxsize=1)
def _outside() -> tuple[str, ...]:
    return outside_inputs(ROOT)


def reaches_outside(specs: tuple[str, ...], path: str) -> bool:
    from .plan import reaches

    return bool(specs) and not path.startswith(f"{WEB}/") and reaches(specs, path)


def tree_rails(files: dict[str, tuple[str | None, bool]]) -> list[str]:
    return sorted(p for p, (tier, reads) in files.items() if tier == "deep" and reads)


def deep_files_for(
    modules: set[str],
    files: dict[str, tuple[str | None, bool]],
    reach: dict[str, frozenset[str]] | None = None,
) -> list[str]:
    if not modules:
        return []
    every = WEB in modules
    areas = {"/".join(m.split("/")[:2]) for m in modules if m.count("/") >= 2}
    wanted = set(modules) | areas
    out = []
    for path, (tier, reads) in files.items():
        if tier != "deep":
            continue
        drives = reach is not None and not wanted.isdisjoint(reach.get(path, ()))
        if every or reads or drives or module_of_path(path) in wanted:
            out.append(path)
    return sorted(out)


def _resolve(root: Path, here: Path, spec: str) -> str | None:
    base = Path(os.path.normpath(here / spec.split("?")[0]))
    candidates = [base, *(base.with_name(base.name + s) for s in SOURCE_SUFFIXES)]
    candidates += [base / f"index{s}" for s in SOURCE_SUFFIXES]
    for candidate in candidates:
        if candidate.is_file():
            try:
                return candidate.relative_to(root).as_posix()
            except ValueError:
                return None
    return None


def reached_modules(
    root: Path, tests: Iterable[str], read: Callable[[Path], str] | None = None
) -> dict[str, frozenset[str]]:
    root = Path(root)
    reader = read or (lambda q: q.read_text(encoding="utf-8"))
    edges: dict[str, list[str]] = {}

    def imports(rel: str) -> list[str]:
        if rel not in edges and not rel.startswith(SRC):
            edges[rel] = []
        if rel not in edges:
            path = root / rel
            try:
                text = reader(path) if path.suffix in (".ts", ".tsx", ".js", ".jsx", ".mjs") else ""
            except OSError:
                text = ""
            found = (_resolve(root, path.parent, spec) for spec in IMPORT.findall(text))
            edges[rel] = sorted({q for q in found if q and q.startswith(f"{WEB}/")})
        return edges[rel]

    out: dict[str, frozenset[str]] = {}
    for test in tests:
        seen, todo = {test}, [test]
        while todo:
            for nxt in imports(todo.pop()):
                if nxt not in seen:
                    seen.add(nxt)
                    todo.append(nxt)
        out[test] = frozenset(m for q in seen - {test} if (m := module_of_path(q)))
    return out


# why: docs/architecture/tooling.md#javascript-deep-runs
def select_deep(
    modules: list[str],
    changed_paths: list[str],
    files: dict[str, tuple[str | None, bool]],
    reach: dict[str, frozenset[str]] | None = None,
) -> tuple[set[str], list[str]]:
    wanted = {m for m in modules if m == WEB or m.startswith(f"{WEB}/")}
    wanted |= {m for m in map(module_of_path, changed_paths) if m is not None}
    deep = deep_files_for(wanted, files, reach)
    if changed_paths:
        deep = sorted({*deep, *tree_rails(files)})
    return wanted, deep


def _step(label: str, argv: list[str], cwd: str, files: list[str], named: bool = True) -> Any:
    from .tier import Step

    paths = tuple(files) if named else ()
    return Step(HALF, label, tuple(argv), cwd, len(files), paths=paths, needs=NEEDS)


def known_modules(root: Path) -> list[str]:
    src = Path(root) / SRC
    found = {module_of_path(q.relative_to(root).as_posix()) for q in src.rglob("*") if q.is_file()}
    return sorted({m for m in found if m} | {WEB, RAILS})


def plan(
    verb: str, modules: list[str], changed_paths: list[str], root: Path, cut: bool = False
) -> list[Any]:

    files = web_test_files(Path(root))
    web = f"{Path(root) / WEB}"
    if verb == "quick":
        quick = sorted(p for p, (tier, _) in files.items() if tier == "quick")
        argv = ["npm", "run", "test:quick", "--", f"--maxWorkers={WORKERS}"]
        return [_step("vitest quick", argv, web, quick, named=False)]
    deep_tests = [q for q, (tier, _) in files.items() if tier == "deep"]
    reach = reached_modules(Path(root), deep_tests)
    wanted, deep = select_deep(modules, changed_paths, files, reach)
    if cut:
        deep = sorted({*deep, *tree_rails(files)})
        wanted.add(f"{RAILS} (the cut)")
    if not deep:
        return []
    rel = [p[len(WEB) + 1 :] for p in deep]
    argv = ["npm", "run", "test:deep", "--", f"--maxWorkers={WORKERS}", *rel]
    what = " ".join(sorted(wanted)) or "tree rails (any change takes them)"
    return [_step(f"vitest deep {what}", argv, web, deep)]
