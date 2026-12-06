from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

from . import tier_lists, tier_web

HALF = "desktop"
DESKTOP = "desktop"
TESTS = "desktop/test"
BUILT = "desktop/test/built"
JOB = "desktop-unit"
REQUIRE_ELECTRON = "PCLAW_REQUIRE_ELECTRON=1"

TIER_LIST = "desktop/test/tiers.txt"
# why: docs/architecture/tooling.md#javascript-deep-runs
PIN = "source pin"
DEEP_REASONS = ("electron", "gateway", "security per pr", PIN)


def module_of_path(path: str) -> str | None:
    from .plan import reaches

    if path.startswith(f"{DESKTOP}/") or tier_web.whole_tree(path):
        return DESKTOP
    specs = _outside()
    return DESKTOP if specs and reaches(specs, path) else None


@functools.lru_cache(maxsize=1)
def _outside() -> tuple[str, ...]:
    return outside_inputs(tier_web.ROOT)


def desktop_test_files(root: Path) -> dict[str, str | None]:
    return {rel: tier for rel, (tier, _) in _tiers_and_notes(root).items()}


def _tiers_and_notes(root: Path) -> dict[str, tuple[str | None, str]]:
    entries = tier_lists.listed(Path(root) / TIER_LIST)
    out: dict[str, tuple[str | None, str]] = {}
    for folder, built in ((TESTS, False), (BUILT, True)):
        for path in sorted((Path(root) / folder).glob("*.test.js")):
            rel = path.relative_to(root).as_posix()
            tier, note = tier_lists.tier_of(
                entries, rel[len(f"{DESKTOP}/") :], path.read_text("utf-8")
            )
            out[rel] = ("deep", note) if built else (tier, note)
    return out


def is_pin(note: str) -> bool:
    said = note.lower()
    return PIN in said or not any(reason in said for reason in DEEP_REASONS)


def tree_pins(root: Path) -> list[str]:
    return sorted(
        rel
        for rel, (tier, note) in _tiers_and_notes(root).items()
        if tier == "deep" and not rel.startswith(f"{BUILT}/") and is_pin(note)
    )


def outside_inputs(root: Path) -> tuple[str, ...]:
    from . import catalogue

    cat = catalogue.load((Path(root) / catalogue.CATALOGUE).read_text(encoding="utf-8"))
    return tuple(spec for spec in cat.job(JOB).inputs if not spec.startswith(f"{DESKTOP}/"))


def takes_deep(modules: list[str], changed_paths: list[str], specs: tuple[str, ...]) -> bool:
    from .plan import reaches

    if DESKTOP in modules or any(module_of_path(p) for p in changed_paths):
        return True
    return bool(specs) and any(reaches(specs, p) for p in changed_paths)


def _step(label: str, argv: list[str], cwd: str, files: list[str], named: bool = True) -> Any:
    from .tier import Step

    return Step(HALF, label, tuple(argv), cwd, len(files), paths=tuple(files) if named else ())


def known_modules(root: Path) -> list[str]:
    return [DESKTOP]


def plan(
    verb: str, modules: list[str], changed_paths: list[str], root: Path, cut: bool = False
) -> list[Any]:

    files = desktop_test_files(Path(root))
    cwd = f"{Path(root) / DESKTOP}"
    if verb == "quick":
        quick = sorted(p for p, tier in files.items() if tier == "quick")
        argv = ["node", "test/tierRun.js", "quick"]
        return [_step("node --test quick", argv, cwd, quick, named=False)]
    if not takes_deep(modules, changed_paths, outside_inputs(Path(root))):
        if not changed_paths:
            return []
        pins = tree_pins(Path(root))
        rel = [p[len(DESKTOP) + 1 :] for p in pins]
        argv = ["env", REQUIRE_ELECTRON, "node", "test/tierRun.js", "deep", *rel]
        return [_step("node --test deep source pins (any change takes them)", argv, cwd, pins)]
    deep = sorted(p for p, tier in files.items() if tier == "deep")
    top = [p for p in deep if not p.startswith(f"{BUILT}/")]
    argv = ["env", REQUIRE_ELECTRON, "node", "test/tierRun.js", "deep"]
    return [_step("node --test deep", argv, cwd, top, named=False)]
