#!/usr/bin/env python3
"""Committed STRUCTURAL ratchet baselines.

Structural decay is invisible until it is expensive. A file grows 300 lines a quarter and
nobody notices; a domain module reaches up into the HTTP layer and the dependency inverts
silently; a family we have already unified once gets re-derived a thirteenth time because
nothing counts. None of those show up in a unit test — the code works. Only a *census of
the shape of the tree* sees them.

This generator IS that census. It measures four structural properties of production
``src/personalclaw`` and commits them to ``structural-baseline.json`` as four INDEPENDENT
shrink-only ratchets:

  * ``structural-size`` — a per-file size ceiling no file may exceed, plus a shrink-only
    POPULATION of files in the watch band. A new giant reds; ordinary maintenance of an
    existing one does not.
  * ``structural-import-direction`` — a declared layer order. A lower layer may not import
    an upper one; each file's upward-edge count may only shrink.
  * ``structural-duplication`` — a duplicate-implementation counter for the families this
    codebase has repeatedly re-derived (HTTP error envelope, verdict types, durable write).
  * ``structural-import-cycle`` — the units outside the biggest import cycle. One of them
    inside it is the red. The cycle's size is held release by release: each release's size is
    recorded once, by its bump, and may not exceed the release before (``_RELEASES_RATIONALE``).

Each ratchet is its own gate in ``scripts/gate_report.py`` (the aggregate), so four
independent structural failures report as FOUR failures in one run — one red never hides
the other three.

⚠️  FORBIDDEN-TO-RAISE RULE (the whole point — do not weaken it): when a ratchet reds
    because a counter ROSE, the fix is to FIX THE CODE — split the file, invert the import,
    reuse the existing implementation — NEVER to regenerate this baseline to bless the
    higher number. Regenerating to make a rising count green re-hides exactly the decay this
    file exists to surface. Regeneration is legitimate ONLY when a counter LEGITIMATELY
    SHRANK, and then it must happen in that same commit.

⚠️  SHIP AT THE MEASURED POPULATION, NEVER AT ZERO. This is its own rule, restated
    here so this change cannot repeat the outage it warns about: a never-run gate given teeth
    at zero reds the whole tree at once. Every threshold below is derived from a MEASUREMENT of
    the tree as it stands (max 5447 lines, 9 files in the watch band; 66 upward import edges in
    33 files; 33 duplicate sites in 29 files), not an aspiration. The ratchets forbid only
    GROWTH.

⚠️  AND A RATCHET THAT REDS ORDINARY MAINTENANCE IS AN OUTAGE, NOT A GATE. The size ratchet
    counts HOW MANY files are giant; it does not freeze each giant's exact length. Decay is a new
    3,000-line module appearing — not three lines added to the module that, by construction, gets
    maintained most (three of the config round-trip's five points live in
    ``config/loader.py``, the largest file in the repo). A ratchet that turned a boolean config
    toggle into "split a 5,447-line file first" is the gate people route around, which is exactly
    why this file does NOT ratchet function length or cyclomatic complexity either.
    ``test_an_ordinary_config_field_addition_to_the_largest_file_stays_green`` is the rail that
    keeps this true.

⚠️  EVERY THRESHOLD RECORDS ITS RATIONALE — the defect it exists to catch — in the
    ``rationale`` field beside the number, so a future session can tell a load-bearing limit
    from an arbitrary one. ``tests/test_structural_baseline.py`` asserts every threshold has
    one.

# what this deliberately does NOT ratchet
    Stated as decisions, so the omissions read as choices rather than gaps:

    * **``tests/`` file length.** A 3,000-line test module is not the comprehension hazard a
      3,000-line production module is: tests are read one function at a time and grow by
      append, by design. Ratcheting them would tax the one activity we want cheapest.
    * **Function/class length and cyclomatic complexity.** flake8 already owns per-line and
      per-import style; a complexity ratchet needs a metric everyone agrees on, and picking
      one badly produces a gate people route around. Deferred, not rejected.
    * **``web/`` (the SPA).** The design-system ratchets already own frontend structure and
      run under vitest; a second, Python-side counter over ``web/src`` would be a duplicate
      gate — exactly the defect ``structural-duplication`` measures.
    * **The apps → core import direction.** ``tests/rails/test_apps_import_boundary.py`` already
      owns it (apps may reach core only via ``personalclaw.sdk.*``). This change deliberately
      picks directions that test does NOT cover: INSIDE core, and the reverse direction
      (core importing its own published facade).
    * **Total line count of ``src/``.** A growing project grows; a total-lines ratchet would
      red on every feature and teach the team to regenerate baselines, which is the habit
      that kills every other ratchet in this file.
    * **The import cycle's SIZE, per pull request.** The cycle is ratcheted
      (``structural-import-cycle``): a unit outside it may not join it. Its size is not held per
      pull request, because a new module the dashboard imports that imports config joins it by
      construction, so a count that may only fall would red ordinary features. It is held
      release by release instead: the release bump records it, and it may not exceed the
      release before.

# how to update
    Regenerate ONLY when a counter LEGITIMATELY SHRANK (a file was split, an upward import
    was inverted, a re-derivation was deleted), and do it in that SAME commit::

        python scripts/generate_structural_baseline.py

    Each such commit should be able to point at the split, the inversion, or the deletion.

# moving SIZE_WATCH_BAND_LINES is a re-authoring, not a regeneration
    The band is a threshold, not a counter, so changing it is not covered by the
    forbidden-to-raise rule — which makes it the one loophole in this file, and it is closed by
    protocol rather than by a rail. The ONLY sanctioned trigger is the cliff rail
    (``test_the_watch_band_is_not_sitting_on_a_cliff``) reporting under 100 lines of headroom,
    which means the boundary has stopped sitting at a gap. When that happens: measure the whole
    distribution, pick the boundary at a real gap, and record the measured table plus the
    reasoning beside SIZE_WATCH_BAND_LINES — 2500 -> 2800 on 2026-08-21 is the
    worked example, 2800 -> 2900 on 2026-11-19 the second, and 2900 -> 3000 on 2026-12-23 the
    third.

    It is FORBIDDEN to move the band in response to a population RISE. That is a counter, the
    forbidden-to-raise rule owns it, and widening the band to make a new giant disappear is the
    same act as regenerating a baseline to bless a higher number. If a red names an entrant, split
    the entrant.

The render is DETERMINISTIC: files, site lists and per-rule totals are all sorted, the
output is ``json.dumps(..., indent=2, sort_keys=True)`` with a trailing newline, and it
carries no timestamps, absolute paths, or line numbers (a line number would churn on every
edit above it). A second run is byte-identical to the first.
"""

from __future__ import annotations

import ast
import contextlib
import contextvars
import json
import sys
import tomllib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
for _p in (_REPO_ROOT, _REPO_ROOT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


# ── Census scope ─────────────────────────────────────────────────────────────
#
# The walk is rooted at ``src/personalclaw`` and NEVER at the repo root. That is deliberate
# and load-bearing: this repo is routinely checked out as ~200 concurrent git worktrees, and
# a walk that wandered into ``.worktrees/``, ``node_modules/``, ``.venv/`` or ``build/``
# would census ANOTHER tree — a number that drifts on every run and measures nothing. None
# of those directories can appear under ``src/personalclaw``; ``_EXCLUDED_DIR_NAMES`` is a
# belt-and-suspenders floor asserted by the ratchet's own test.
_EXCLUDED_DIR_NAMES = frozenset(
    {"__pycache__", ".venv", ".venv-client", "node_modules", "build", "dist", ".worktrees", ".git"}
)

# Vacuity floor for the census itself. MEASURED 2026-08-21: 921 production ``.py`` files
# under ``src/personalclaw``. The floor is far below that and far above a broken walk (0, or
# the handful a wrong root yields), so it catches "the rail inspected nothing" without
# churning every time a module is added or deleted. A rail that matches nothing looks clean,
# and that is the most common way a gate in this repo dies — so each ratchet ALSO asserts it
# inspected exactly as many files as the census counted (``vacuity_failures``).
MIN_CENSUS_PY_FILES = 800

RATCHET_SIZE = "structural-size"
RATCHET_IMPORT_DIRECTION = "structural-import-direction"
RATCHET_DUPLICATION = "structural-duplication"
RATCHET_IMPORT_CYCLE = "structural-import-cycle"
RATCHETS = (RATCHET_SIZE, RATCHET_IMPORT_DIRECTION, RATCHET_DUPLICATION, RATCHET_IMPORT_CYCLE)

# A render may be pointed at another tree (a test's fixture) for one call. With no override,
# every reader below sees this checkout exactly as before.
_ROOT_OVERRIDE: contextvars.ContextVar[Path | None] = contextvars.ContextVar(
    "_ROOT_OVERRIDE", default=None
)


@contextlib.contextmanager
def _rooted(root: Path | None) -> Iterator[None]:
    """Render against *root* for the length of the block; ``None`` keeps this checkout."""
    previous = _ROOT_OVERRIDE.set(None if root is None else Path(root).resolve())
    try:
        yield
    finally:
        _ROOT_OVERRIDE.reset(previous)


def _repo_root() -> Path:
    # Returns the constant resolved at import, NOT a fresh ``Path(__file__).resolve()``. This
    # is called once per file per scan (~2,700 times); re-resolving each time made the cold
    # census three times slower for nothing.
    override = _ROOT_OVERRIDE.get()
    return override if override is not None else _REPO_ROOT


def _src_root() -> Path:
    return _repo_root() / "src" / "personalclaw"


def _is_excluded(path: Path) -> bool:
    """Is *path* inside an excluded directory **within the census root**?

    🔴 THE EXCLUSION MUST BE TESTED RELATIVE TO THE ROOT, NEVER ON THE ABSOLUTE PATH. It used to
    be ``_EXCLUDED_DIR_NAMES & set(path.parts)`` on the absolute path, and `.worktrees` is one of
    the excluded names — so every file in a git worktree under ``.worktrees/`` matched on an
    ANCESTOR directory that is not part of this repo at all. The census went to **0**, the vacuity
    floor fired, and all three structural ratchets plus ``test_gate_report`` went red: **18 tests,
    unconditionally, in every worktree** — which is the workflow this repo mandates for
    contributions.

    The exclusion's actual purpose is unchanged and is stated in
    ``test_the_walk_cannot_wander_into_a_worktree_or_a_vendor_directory``: don't count another
    agent's tree. That guarantee comes from rooting the walk at ``src/personalclaw`` (asserted
    there), not from matching ancestor names — and a name outside the root was never something
    this filter could meaningfully judge.
    """
    try:
        rel = path.relative_to(_src_root())
    except ValueError:
        # Outside the census root entirely. The walk cannot produce this, and the rail asserts
        # so; treat it as excluded rather than silently counting it.
        return True
    return bool(_EXCLUDED_DIR_NAMES & set(rel.parts))


def _src_py_files() -> list[Path]:
    """Every production ``.py`` file under ``src/personalclaw`` (sorted, vendor dirs excluded)."""
    out: list[Path] = []
    for path in _src_root().rglob("*.py"):
        if _is_excluded(path):
            continue
        out.append(path)
    return sorted(out)


_REL_CACHE: dict[Path, str] = {}


def _rel(path: Path) -> str:
    """POSIX repo-relative path string (stable across platforms), memoized.

    Three scans ask for the same 915 paths, and ``Path.resolve()`` is a syscall each time.
    """
    hit = _REL_CACHE.get(path)
    if hit is None:
        hit = path.resolve().relative_to(_repo_root()).as_posix()
        _REL_CACHE[path] = hit
    return hit


def _in_src(path: Path) -> str:
    """POSIX path relative to ``src/personalclaw`` (the layer key's namespace)."""
    return path.resolve().relative_to(_src_root()).as_posix()


def _parse(path: Path) -> ast.Module | None:
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None


def census_py_files() -> int:
    """How many production files the census sees. Every ratchet must inspect exactly this
    many; a ratchet that inspects fewer has silently narrowed and is reporting a clean tree
    it never looked at."""
    return len(_src_py_files())


def census_packages() -> set[str]:
    """Every immediate sub-package of ``src/personalclaw`` that holds at least one ``.py``
    file, taken straight from disk. Compared against what the ratchets actually walked: a
    file COUNT alone cannot see a whole package dropping out of the walk (66 packages, so
    losing one still leaves the count above any plausible floor)."""
    packages: set[str] = set()
    for path in _src_root().rglob("*.py"):
        if _is_excluded(path):
            continue
        rel = path.resolve().relative_to(_src_root()).as_posix()
        packages.add(rel.split("/")[0] if "/" in rel else "")
    return packages


@dataclass(frozen=True)
class Scan:
    """One ratchet's walk: the rows it produced AND the set of files it actually inspected.

    The inspected set is returned by the SAME function that builds the rows, on purpose. A
    parallel re-count would go stale the moment someone added a filter inside a scan — the
    vacuity assertion would keep measuring the old walk and keep reading clean. Here a filter
    added inside a scan shrinks ``inspected`` in the same breath, and vacuity fires.
    """

    inspected: frozenset[str]
    rows: dict[str, Any]


# ── Ratchet 1: per-file size ceiling ─────────────────────────────────────────

# Files at or above this length are the WATCH BAND, and the ratchet counts HOW MANY there are
# (shrink-only) rather than pinning each one's length. The boundary must sit at a real GAP in the
# measured distribution, never at a round number, and this repo proved why within three days of
# the band being authored: ``agents/native/builtin_tools.py`` grew ~233 lines (one change added
# 122) to 2467, which left the original 2500 band with **33** lines of headroom — the cliff rail
# caught it, and the band had to move.
#
# MEASURED 2026-08-21 over 921 production files. Only two boundaries in the relevant window clear
# the rail's own >= 100 requirement:
#
#     band   population   largest non-member          headroom
#     2400        11       2294  subagent.py              106
#     2500        10       2467  builtin_tools.py          33   <- the cliff that forced this move
#     2600         9       2583  workflows/engine.py       17
#     2800         9       2583  workflows/engine.py      217   <- CHOSEN
#     2900         8       2808  chat_handlers.py          92
#     3000         7       2992  handlers/files.py          8
#
# 2800 over 2400, and the usual reading of that trade is backwards. The apparent cost is that
# ``engine.py`` (2583) and ``builtin_tools.py`` (2467) are not watched — but a band member's
# growth is deliberately NOT a violation, so at 2400 those two would be GRANDFATHERED and free to
# run to the ceiling unchallenged. At 2800 they are outside, and crossing 2800 REDS. The band at
# 2800 therefore puts MORE pressure on the two fastest-growing large files in the repo, not less.
# On top of that, 2400's 106 lines of headroom is well under one feature's growth for this
# codebase (233 lines in three days, above), so it would be shipping a boundary already known to
# be one merge from redding; 2800 gives 217, 2.17x the rail's floor.
#
# KNOWN COST, stated rather than discovered later: the band's smallest member is
# ``chat_handlers.py`` at 2808, so it has only 8 lines of SHRINK margin — delete nine lines from
# it and the stale-high check asks for a regeneration. That is deliberate. The 225-line gap
# (2583 -> 2808) cannot give 200+ lines of margin in both directions, and the two remedies are not
# equally priced: a stale-high red is one command (re-run this generator) in the same commit and is
# the documented, sanctioned flow for a file leaving the giant population, whereas a cliff red asks
# for the boundary itself to be re-authored. Optimise the
# margin against GROWTH, which is the direction this ratchet exists to measure, and pay the cheap
# remedy on the other side.
#
# RE-MEASURED 2026-11-19 over 1570 production files (#5855). The trigger was the cliff rail at its
# floor: three files had grown to exactly 2700 (``security.py``, ``mcp_artifacts.py`` and
# ``dashboard/state.py``), so the 2800 band's headroom was exactly 100. The rail reds under 100,
# so it had not fired yet; this move lands one line ahead of it. The population had FALLEN, from
# 9 to 8, so the move answers no rise, and the forbidden-to-raise rule does not reach it:
#
#     band   population   largest non-member          headroom
#     2800         8       2700  security.py              100   <- the cliff that forced this move
#     2900         8       2700  security.py              200   <- CHOSEN
#     3000         8       2700  security.py              300
#     3100         8       2700  security.py              400
#     3200         8       2700  security.py              500
#
# (The population is 8 at every boundary from 2800 to 3500; at 3600 it is 7, with 38 lines of
# headroom under ``chat_handlers.py``.) 2900 by the rule that chose 2800: the boundary in a real
# gap that keeps the most pressure on the large files outside the band, at about twice the rail's
# 100-line floor. 2800 had 217 (2.17x); 2900 has 200 (2x). Every 100 lines above it takes pressure
# off the 18 files in [2600, 2800) for nothing, since the band holds the same 8 files all the way
# to 3500. The shrink margin is now wide: the band's smallest member is ``chat_handlers.py`` at
# 3562, 662 lines above the boundary, against 2026-08-21's 8.
#
# RE-MEASURED 2026-12-23 over 1655 production files. The trigger is the cliff rail itself:
# ``sandbox.py`` grew from 2800 to 2832, which leaves the 2900 band 68 lines of headroom, under the
# rail's 100. The population is 7, one fewer than at the move before, so this move answers no rise
# either, and the forbidden-to-raise rule does not reach it:
#
#     band   population   largest non-member          headroom
#     2900         7       2832  sandbox.py                68   <- the cliff that forced this move
#     3000         7       2832  sandbox.py               168   <- CHOSEN
#     3100         7       2832  sandbox.py               268
#     3200         7       2832  sandbox.py               368
#     3300         7       2832  sandbox.py               468
#
# (The population is 7 at every boundary from 2833 to 3798, the length of ``chat_handlers.py``, the
# band's smallest member.) 3000 is the first step that clears the rail, and it keeps the most
# pressure on the 20 files in [2600, 2900): every 100 lines above it takes some off for nothing,
# since the band holds the same 7 files.
#
# KNOWN COST: 168 lines are 1.7x the rail's floor, where the moves before left 2.17x and 2x, so the
# rail is nearer than after either of them. And each of those 20 files may grow 100 lines further
# than before until it reds. ``sandbox.py`` is due to be split, and the band is not moved again for
# it. This is the third move of the band, and the second in five weeks.
SIZE_WATCH_BAND_LINES = 3000

# The absolute per-file ceiling. FORBIDDEN TO RAISE.
#
# The max over 921 production files is 5447 (``config/loader.py``). The
# ceiling is set one 1000-line STEP above that max rather than AT it, and the reason is the
# difference between a ratchet and an outage. ``config/loader.py`` is the ceiling holder AND the
# file the config round-trip contract touches on every new field (dataclass + ``_meta`` +
# ``load()`` — three of the contract's five points live there). A ceiling pinned at 5447 gives
# that file ZERO headroom, so a one-line boolean toggle would red CI and demand a 5,447-line
# split as its price. The rail's job is to stop a STEP CHANGE — a module arriving at 6,000 lines,
# or the worst file gaining a thousand — and the watch-band population already catches every new
# giant at the band. So: 553 lines of ordinary-maintenance headroom, and nothing in the repo may
# reach 6,000.
#
# Deliberately a STEP multiple, not ``max + N``: a step keeps the rendered value STABLE while the
# max drifts by a few lines, so the byte-compare test does not demand a regeneration on every
# routine commit. Lower it one step when the max legitimately drops below the previous step —
# ``stale_high()`` asks for exactly that via ``ceiling_slack_steps``.
#
# RE-MEASURED 2026-08-28 (the decomposition the paragraph above predicted): ``config/
# loader.py`` was split into per-domain sibling modules and went 5652 -> 4285, so the ceiling
# HOLDER is now ``workflows/controller.py`` at 5287 (headroom 713). The ceiling stays at 6000 and
# needs no regeneration: 5287 is still inside the top step, so ``ceiling_slack_steps`` is still 0.
# Note the holder is no longer the config round-trip's file, so the "boolean toggle costs a split"
# argument above now describes a risk that has been paid down rather than one being carried.
SIZE_CEILING_STEP_LINES = 1000
SIZE_CEILING_LINES = 6000

_SIZE_RATIONALE = (
    "A module nobody can hold in their head is where every other kind of decay hides: dead "
    "branches, a second implementation of something three functions above, a config field read "
    "in one place and written in another. Growth is invisible per commit (+40 lines reviews "
    "fine) and irreversible in aggregate. TWO rails, and the split between them is the whole "
    "design. (1) The CEILING is absolute: no file may reach 6000 lines, so no module can arrive "
    "or grow into a step change, and a new worst file reds. It sits one 1000-line step above the "
    "measured max of 5447 on purpose — pinned AT the max it would give the repo's most-"
    "maintained file zero headroom and turn a boolean config toggle into a mandatory 5,447-line "
    "split, which is the gate people route around. (2) The WATCH-BAND POPULATION is the honest "
    "decay signal: how MANY files are giant, shrink-only. A file ENTERING the 3000-line band "
    "reds (7 -> 8); splitting one is how you go green (7 -> 6). Growth WITHIN the band, below "
    "the ceiling, is ordinary maintenance of the files that by construction get maintained most, "
    "and is deliberately NOT a violation. Everything below the band is unconstrained except by "
    "the ceiling: routine work is untaxed, and the count is what has to come down. WHY 3000: the "
    "boundary has to sit at a real gap, not at a round number for its own sake, and this repo has "
    "proved it three times. "
    "Within three days of the first band, agents/native/builtin_tools.py grew ~233 lines (one "
    "change added 122) to 2467, leaving the original 2500 band 33 lines of headroom, and the band "
    "moved to 2800; by 2026-11-19 three files had grown to 2700, leaving 2800 exactly the cliff "
    "rail's 100-line floor (#5855), and it moved to 2900; on 2026-12-23 sandbox.py had grown to "
    "2832, leaving 2900 only 68. 3000 sits in the 966-line gap between sandbox.py (2832) and "
    "chat_handlers.py (3798): 168 lines of headroom, 1.7x the floor. It leaves "
    "the 20 files between 2600 and 2900 OUTSIDE the band, where crossing 3000 reds them; inside "
    "it they would be grandfathered members, free to grow to the ceiling unchallenged. sandbox.py "
    "is due to be split, and the band is not moved again for it. All three "
    "moves' measured distributions are recorded beside SIZE_WATCH_BAND_LINES."
)


def scan_sizes() -> Scan:
    """``{repo-relative path: line count}`` for every censused production file."""
    counts: dict[str, int] = {}
    inspected: set[str] = set()
    for path in _src_py_files():
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        rel = _rel(path)
        inspected.add(rel)
        counts[rel] = len(text.splitlines())
    return Scan(frozenset(inspected), counts)


def watch_band_headroom() -> int:
    """Lines between the largest NON-member and the watch band, measured live.

    With population counting the band boundary is the whole trigger, so this is the number that
    says whether the band sits at a gap in the distribution or on a cliff. Deliberately NOT
    stored in the baseline: it moves whenever any sub-band file grows, and pinning it would make
    the byte-compare test demand a regeneration on routine commits.
    """
    below = [n for n in scan(RATCHET_SIZE).rows.values() if n < SIZE_WATCH_BAND_LINES]
    return SIZE_WATCH_BAND_LINES - max(below) if below else SIZE_WATCH_BAND_LINES


def size_block_from(counts: dict[str, int]) -> dict[str, Any]:
    """The size baseline derived from a supplied ``{path: lines}`` map.

    Split out from ``_size_block`` so a test can drive the REAL derivation over a perturbed copy
    of the real counts — "what if ``config/loader.py`` gained six lines?" — without writing to
    ``src/`` (a stray file there would red the byte-compare gate for every suite running
    concurrently) and without poisoning the scan memo.
    """
    watched = sorted(rel for rel, n in counts.items() if n >= SIZE_WATCH_BAND_LINES)
    over = {rel: n for rel, n in sorted(counts.items()) if n > SIZE_CEILING_LINES}
    biggest = max(counts.values()) if counts else 0
    return {
        "ceiling_lines": SIZE_CEILING_LINES,
        "ceiling_step_lines": SIZE_CEILING_STEP_LINES,
        # How many full steps the ceiling could come down. 0 while the max sits inside the
        # current step; >0 means a split landed and the ceiling is now stale-high.
        "ceiling_slack_steps": max(0, (SIZE_CEILING_LINES - biggest) // SIZE_CEILING_STEP_LINES),
        "over_ceiling": over,
        "watch_band_lines": SIZE_WATCH_BAND_LINES,
        # Identities kept for legibility — a reader can see WHICH files are giant. Their
        # individual lengths are deliberately NOT asserted; only membership is.
        "watch_band_members": watched,
        "rationale": _SIZE_RATIONALE,
        "totals": {"watched_files": len(watched)},
    }


def _size_block() -> dict[str, Any]:
    """The size baseline. Every field here is STABLE under ordinary maintenance.

    Nothing in this block is a raw line count, and that is the point: a stored length would make
    the byte-compare test demand a regeneration every time any large file gained a line, and a
    baseline people regenerate routinely is a baseline nobody reads. What IS stored: the constant
    ceiling, the count and identities of the band members, and ``over_ceiling`` — empty in the
    healthy state, and populated (with the offending lengths) only when the rail is breached.
    """
    return size_block_from(scan(RATCHET_SIZE).rows)


def regressions_size(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Size-ratchet backslides, sorted. TWO shapes, both "a giant appeared":

    1. a file exceeds the committed ceiling — a step change, or a new worst file;
    2. a file that was below the watch band has ENTERED it, so the band population ROSE.

    Explicitly NOT a regression: a band member growing while staying under the ceiling. That is
    ordinary maintenance of the files that by construction get maintained most, and reding it
    would make this an outage rather than a ratchet. A band member LEAVING is a split, which is
    the whole point and is welcome (``stale_high`` then asks for a regeneration).
    """
    lines: list[str] = []
    ceiling = int(baseline["ceiling_lines"])
    band = int(baseline["watch_band_lines"])
    for rel, now in sorted(current["over_ceiling"].items()):
        lines.append(
            f"{rel}: {now} lines EXCEEDS the committed per-file ceiling of {ceiling} "
            "— split the module; do not raise the ceiling"
        )
    committed_members = set(baseline["watch_band_members"])
    current_members = set(current["watch_band_members"])
    entrants = sorted(current_members - committed_members)
    if entrants:
        lines.append(
            f"the {band}-line watch-band population ROSE "
            f"{len(committed_members)} -> {len(current_members)}; new giant(s): {entrants} "
            "— split the new file; the count may only come down"
        )
    return lines


# ── Ratchet 2: module-boundary / import-direction ────────────────────────────


#: Where a BUNDLED APP's own modules live inside the package. A file here ships in the
#: distribution but is not core: it is a removable app that happens to be shipped, and the
#: native capability contract (``apps/native_contract.py``) requires it to reach core ONLY
#: through ``personalclaw.sdk.*``.
_BUNDLED_APP_PREFIX = "apps/native/"


def _is_bundled_app_module(in_src: str) -> bool:
    """Is *in_src* a bundled app's own module rather than a core module?

    🪤 THE LAYER RULES DO NOT APPLY TO THESE FILES, and applying them inverts the tenet they
    exist to protect. ``core-must-not-import-its-own-published-facade`` is correct for core:
    when core imports ``personalclaw.sdk`` the facade becomes load-bearing inside core and can
    no longer be reshaped for apps. But a bundled app is on the OTHER side of that facade —
    importing it is mandatory, and importing anything else is what
    ``tests/test_native_capability_contract.py`` fails on. So for these files the rule scored
    compliance as a violation.

    It was invisible while ``personalclaw-ui-docs`` was the only bundle that owned code: its
    single ``personalclaw.sdk.tool`` edge sat in the baseline as a grandfathered member, which
    reads exactly like real debt someone has not got to yet. The second such bundle
    (``ollama-models``, three SDK edges) made it a REGRESSION and blocked the ratchet on a
    file whose imports are exactly what the contract demands.

    Excluding these files from the DIRECTION ratchet loses no coverage, because the contract
    rail is strictly stronger over the same tree: it forbids every ``personalclaw.*`` import
    that is not ``personalclaw.sdk.*``, where this rail only counted the SDK ones. They stay
    in the size and duplication ratchets, which have no layer opinion.
    """
    return in_src.startswith(_BUNDLED_APP_PREFIX)


def _unit_of(in_src: str) -> str:
    """The unit *in_src* belongs to: its top-level package, or a top-level module's own name.

    ``config/loader.py`` is ``config`` and ``atomic_write.py`` is ``atomic_write``; the package's
    own ``__init__.py`` is ``""``. A top-level module used to read as ``""``, the package root,
    so no rule could name one as its lower layer, and most of the foundation is top-level modules.
    """
    head, _, rest = in_src.partition("/")
    if rest:
        return head
    return "" if head == "__init__.py" else head.removesuffix(".py")


#: The entry points: the outermost layer, which starts the gateway and the CLI and so composes
#: every layer below it, the HTTP surface included. An entry point importing the dashboard points
#: down on purpose, so it is a declared layer rather than a grandfathered edge, and a unit joins
#: it only by a line here. Declared units must exist (``vacuity_failures``), so a rename cannot
#: leave a dead name standing in for a layer.
ENTRY_POINT_UNITS: tuple[str, ...] = (
    "__main__",
    "app_cli",
    "cli",
    "cli_app_new",
    "cli_chat",
    "cli_commands",
    "cli_config",
    "cli_doctor",
    "cli_project",
    "cli_run",
    "cli_server",
    "cli_setup",
    "gateway",
    # The gateway's loops' auto-nudge, a mixin of the gateway moved out of gateway.py to make room
    # (row 87): the same code, in the same layer.
    "gateway_autonudge",
)

#: The foundation: the units every other layer stands on, each with the reason it is one. A unit is
#: here either by ROLE (the plan's four and ``net``: settings, security, the event log, the one
#: atomic write, the egress chokepoint), whose own upward imports are the debt the foundation rule
#: grandfathers, or by MEASUREMENT on 2026-10-31: imported by 5 or more units, importing 3 or fewer,
#: and infrastructure by what it does. Membership changes only by a line here, never on its own: a
#: new unit is a domain unit until someone declares it.
FOUNDATION_UNITS: dict[str, str] = {
    "config": "role: the settings every layer reads (imported by 159; 28 upward imports are debt)",
    "security": "role: the built-in security controls (imported by 123; 13 upward imports: debt)",
    "sel": "role: the security event log (imported by 71 units; 8 upward imports are debt)",
    "atomic_write": "role: the one atomic file write (imported by 81 units; imports only config)",
    "net": "role: the one outbound network chokepoint (imported by 39; 5 upward imports are debt)",
    "session_keys": "measured: every session key kind; imported by 34 units, imports 1",
    "constants": "measured: constants shared by the CLI and the gateway; imported by 24, imports 1",
    "cancellation": "measured: a turn's one stop signal; imported by 27 units, imports 1",
    "record_files": "measured: a JSON record file with one lock; imported by 28 units, imports 3",
    "safety_flags": "measured: strict booleans for safety controls; imported by 28, imports none",
    "notification_kinds": "measured: the notification kind registry; imported by 25, imports none",
    "instants": "measured: stored timestamps with their offset; imported by 21, imports none",
    "env": "measured: environment helpers for child processes; imported by 19, imports none",
    "home_paths": "measured: a path in the user's home, from ~; imported by 15, imports none",
    "record_ids": "measured: an untrusted record id to a path in its store; imported by 15, none",
    "errors": "measured: the what/why/fix error envelope; imported by 10 units, imports none",
    "http_errors": "measured: the one wire error emitter and its codes; imported by 10, none",
    "token_estimate": "measured: the chars-per-token estimates; imported by 10 units, imports none",
    "bounded_log": "measured: logs that keep their newest rows; imported by 20 units, imports 2",
    "sqlite_compat": "measured: the one SQLite binding; imported by 18 units, imports 1",
    "identity": "measured: the owner's attribution name; imported by 15 units, imports 1",
    "timezones": "measured: the one wall-clock timezone resolver; imported by 10 units, imports 1",
    "textfmt": "measured: provider-neutral LLM text helpers; imported by 11 units, imports 1",
    "shell_syntax": "measured: how a shell splits a command line; imported by 9, imports none",
    "process_facts": "measured: read-only facts about processes; imported by 11, imports none",
    "filled_secrets": "measured: what a filled secret keeps, masked; imported by 5, imports 1",
    "address_logins": "measured: the login an address carries, found; imported by 5, imports none",
    "known_value_forms": "role: the forms security's mask by value matches; imports none",
    "password_values": "role: the password value security's mask takes by its name; imports none",
    "private_key_blocks": "role: the whole private key block security's mask takes; imports none",
    "quoted_credentials": (
        "role: the quoted value security's mask takes by its name; imports password_values"
    ),
}


@dataclass(frozen=True)
class DirectionRule:
    """One declared layer-order rule: files in ``lower`` may not import ``upper``.

    ``lower == ("*",)`` means "every unit except the ones named in ``upper``" — the
    whole-core form used for the rules whose lower layer is "all of core". ``beside`` leaves
    units out of that whole-core lower layer: the layers above ``upper``, which may import it.
    ``upper == ("*",)`` means "every unit outside ``lower``": a layer that may import only
    itself.
    """

    name: str
    lower: tuple[str, ...]
    upper: tuple[str, ...]
    rationale: str
    beside: tuple[str, ...] = ()

    def applies_to(self, in_src: str) -> bool:
        if _is_bundled_app_module(in_src):
            return False  # not a core layer at all — see the helper
        top = _unit_of(in_src)
        if top in self.upper:
            return False  # the upper layer may of course import itself
        if top in self.beside:
            return False  # a layer above the upper one, which imports it on purpose
        return self.lower == ("*",) or top in self.lower


# The layer order, lowest first: the foundation (FOUNDATION_UNITS), the domain (every other unit,
# deliberately NOT ordered within itself), the surfaces (``dashboard``, ``sdk``) and the entry
# points (ENTRY_POINT_UNITS). Deliberately SMALL: five rules, each naming the defect it catches.
# This is not a full layering of the 358 units — a map that large would be a design document
# masquerading as a lint, and its first false red would get the whole gate deleted. The domain
# is pulled apart by the import-cycle ratchet, not by an ordering.
DIRECTION_RULES: tuple[DirectionRule, ...] = (
    DirectionRule(
        name="ledger-is-a-leaf",
        lower=("ledger",),
        upper=("dashboard", "sdk", "workflows", "loop", "agents", "knowledge", "learning"),
        rationale=(
            "The run ledger was extracted OUT of workflows as a platform primitive; "
            "workflows/journal.py is now a 685-line facade OVER it. An import back up into a "
            "consumer would silently undo that extraction: the ledger would stop being usable "
            "by loops, tasks or evals (exactly the consumers it was extracted for) and the "
            "extraction would have to be paid for twice. Measured at 0 edges — the extraction "
            "is clean today, and this rule is what keeps it that way for the cost of one line."
        ),
    ),
    DirectionRule(
        name="documents-imports-only-documents",
        lower=("documents",),
        upper=("*",),
        rationale=(
            "The documents package is the first leaf pilot (v0.4.0 B4, #5815): its writers are "
            "pure, and it builds and tests alone, in a clean environment that holds only its own "
            "libraries. An import of any other unit, the foundation's included (security, config "
            "and the rest import into the biggest cycle), would bring the core with it. Its "
            "three such imports were cut on 2026-11-17: the HTML path's sanitizer and credential "
            "mask moved above it (personalclaw.html_documents), and a PDF's text is read by the "
            "caller's reader. Measured at 0 edges, and this rule keeps it there."
        ),
    ),
    DirectionRule(
        name="core-must-not-import-the-http-surface",
        lower=("*",),
        upper=("dashboard",),
        beside=ENTRY_POINT_UNITS,
        rationale=(
            "``dashboard/`` is the aiohttp + SPA surface. Domain code that imports a handler "
            "module inverts the dependency: the domain can no longer be exercised without "
            "standing up the web app, which is how a feature ends up reachable ONLY through "
            "one route and invisible to the CLI, the MCP surface and the harness. Measured 56 "
            "edges across 26 files, most of them entry-point composition (gateway, cli_*) "
            "that is legitimately downward-facing. Shrink-only grandfathered those at first, "
            "because an allowlist rots and a measured floor does not. The entry points are now "
            "a declared layer above the surface (ENTRY_POINT_UNITS), so their 19 edges left "
            "the floor on 2026-10-31: 27 edges remain, all of them below the entry points."
        ),
    ),
    DirectionRule(
        name="core-must-not-import-its-own-published-facade",
        lower=("*",),
        upper=("sdk",),
        rationale=(
            "``personalclaw.sdk`` is the OUTWARD facade that removable app bundles import; "
            "tests/rails/test_apps_import_boundary.py pins the other direction (apps may reach "
            "core only through it) and that test SKIPS in a standalone clone, so this direction "
            "has never been guarded at all. When core imports its own facade, the facade becomes "
            "load-bearing INSIDE core and can no longer be reshaped for apps without breaking "
            "core — the provider-boundary tenet inverted. Measured 10 edges across 7 files."
        ),
    ),
    DirectionRule(
        name="foundation-imports-only-foundation",
        lower=tuple(FOUNDATION_UNITS),
        upper=("*",),
        rationale=(
            "The foundation is what every layer stands on, so it may import only itself. A "
            "foundation unit that imports a domain unit puts the whole domain under everything "
            "that imports it, which is how one import cycle came to hold 268 of the 358 units: "
            "config, imported by 159 units, imports apps, agents, providers and workflows. "
            "Measured 73 edges across 17 files on 2026-10-31, grandfathered as a floor; each one "
            "cut is a cheap first cut of that cycle."
        ),
    ),
    DirectionRule(
        name="nothing-below-the-entry-points-imports-them",
        lower=("*",),
        upper=ENTRY_POINT_UNITS,
        rationale=(
            "The entry points compose every layer below them, so a unit below that imports one "
            "leans on the whole gateway or CLI, and could reach the HTTP surface through it "
            "without a single edge the HTTP rule would count. Measured 2 edges across 2 files on "
            "2026-10-31."
        ),
    ),
)


def _imported_personalclaw_modules(path: Path, tree: ast.Module) -> list[str]:
    """Absolute ``personalclaw.*`` module paths imported by ``path``, relative imports resolved.

    A relative import is the shape that hides a direction violation from grep (``from
    ..dashboard import x`` never contains the string ``personalclaw.dashboard``), so it is
    resolved here rather than skipped.

    An import from the package itself (``from personalclaw import config``, or ``from . import
    config`` in a top-level module) brings the modules it names, so each of them is listed too:
    read as plain ``personalclaw``, the 778 such imports in the tree on 2026-10-31 named no module.
    """
    return _resolved(path, ast.walk(tree))


def _resolved(path: Path, nodes: Iterable[ast.AST]) -> list[str]:
    """The ``personalclaw.*`` modules the import statements among *nodes* name, resolved."""
    parent = path.resolve().parent
    rel_parent = parent.relative_to(_src_root()).as_posix()
    pkg_parts = [] if rel_parent == "." else rel_parent.split("/")
    out: list[str] = []
    for node in nodes:
        if isinstance(node, ast.Import):
            out.extend(a.name for a in node.names if a.name.startswith("personalclaw"))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                if node.module and node.module.startswith("personalclaw"):
                    out.append(node.module)
                    if node.module == "personalclaw":
                        out.extend(f"personalclaw.{a.name}" for a in node.names if a.name != "*")
                continue
            up = node.level - 1
            base = pkg_parts[: len(pkg_parts) - up] if up else list(pkg_parts)
            tail = [node.module] if node.module else []
            out.append(".".join(["personalclaw", *base, *tail]))
            if not base and not tail:
                out.extend(f"personalclaw.{a.name}" for a in node.names if a.name != "*")
    return out


def scan_upward_edges() -> Scan:
    """``{repo-relative path: {"edges": N, "violations": ["rule -> module", ...]}}``."""
    per_file: dict[str, dict[str, Any]] = {}
    inspected: set[str] = set()
    units = census_units()
    for path in _src_py_files():
        facts = _facts(path)
        if facts is None:
            continue
        inspected.add(_rel(path))
        in_src = _in_src(path)
        found: list[str] = []
        modules = facts.imports()
        for rule in DIRECTION_RULES:
            if not rule.applies_to(in_src):
                continue
            if rule.upper == ("*",):
                # Any unit outside the layer; a name the package exports that is no unit (its
                # ``__version__``) is not an import of one.
                for mod in modules:
                    unit = mod.split(".")[1] if mod.count(".") else ""
                    if unit in units and unit not in rule.lower:
                        found.append(f"{rule.name} -> {mod}")
                continue
            for upper in rule.upper:
                prefix = f"personalclaw.{upper}"
                for mod in modules:
                    if mod == prefix or mod.startswith(prefix + "."):
                        found.append(f"{rule.name} -> {mod}")
        if found:
            per_file[_rel(path)] = {"edges": len(found), "violations": sorted(found)}
    return Scan(frozenset(inspected), dict(sorted(per_file.items())))


def _import_direction_block() -> dict[str, Any]:
    per_file = scan(RATCHET_IMPORT_DIRECTION).rows
    by_rule: dict[str, int] = {rule.name: 0 for rule in DIRECTION_RULES}
    for entry in per_file.values():
        for violation in entry["violations"]:
            by_rule[violation.split(" -> ", 1)[0]] += 1
    return {
        "rules": [
            {
                "name": r.name,
                "lower": list(r.lower),
                "upper": list(r.upper),
                "beside": list(r.beside),
                "rationale": r.rationale,
            }
            for r in DIRECTION_RULES
        ],
        "foundation": dict(sorted(FOUNDATION_UNITS.items())),
        "entry_points": sorted(ENTRY_POINT_UNITS),
        "per_file": per_file,
        "totals": {
            "edges": sum(int(e["edges"]) for e in per_file.values()),
            "files": len(per_file),
            "by_rule": dict(sorted(by_rule.items())),
        },
    }


def regressions_import_direction(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Files whose upward-edge counter ROSE, sorted. A DECREASE is an inversion landing and
    is welcome; the ratchet forbids only a NEW upward edge."""
    base_per_file: dict[str, Any] = baseline["per_file"]
    lines: list[str] = []
    for rel in sorted(current["per_file"]):
        now = int(current["per_file"][rel]["edges"])
        was = int(base_per_file.get(rel, {}).get("edges", 0))
        if now <= was:
            continue
        new = sorted(
            set(current["per_file"][rel]["violations"])
            - set(base_per_file.get(rel, {}).get("violations", []))
        )
        lines.append(
            f"{rel}: upward imports rose {was} -> {now}; new layer violation(s): {new} "
            "— invert the dependency (move the shared piece down), do not raise the count"
            + _foundation_hint(new)
        )
    return lines


def _foundation_hint(violations: list[str]) -> str:
    """For a foundation unit's new import of a unit that itself imports only the foundation: the
    other fix, declaring that unit, which is a reviewed line and never automatic."""
    rule = "foundation-imports-only-foundation -> "
    targets = {v.removeprefix(rule).split(".")[1] for v in violations if v.startswith(rule)}
    if not targets:
        return ""
    graph = unit_imports()
    fits = sorted(t for t in targets if graph.get(t, set()) <= set(FOUNDATION_UNITS))
    if not fits:
        return ""
    return (
        f"; or, if {fits} belong(s) in the foundation (each imports only foundation units), add "
        "it to FOUNDATION_UNITS with its reason in this change"
    )


def unit_imports() -> dict[str, set[str]]:
    """Each unit's imports of the other units: every file's, lazy ones and package imports too."""
    units = census_units()
    graph: dict[str, set[str]] = {unit: set() for unit in units}
    for path in _src_py_files():
        in_src = _in_src(path)
        if _is_bundled_app_module(in_src):
            continue
        facts = _facts(path)
        if facts is None:
            continue
        own = _unit_of(in_src)
        for mod in facts.imports():
            unit = mod.split(".")[1] if mod.count(".") else ""
            if unit in units and unit != own:
                graph.setdefault(own, set()).add(unit)
    return graph


# ── Ratchet 3: duplicate-implementation counter ──────────────────────────────


@dataclass(frozen=True)
class DuplicateFamily:
    """One family this codebase has repeatedly re-derived: its label, the canonical
    implementation (if one exists yet), and the defect a re-derivation causes."""

    name: str
    canonical: str | None
    rationale: str


DUPLICATE_FAMILIES: tuple[DuplicateFamily, ...] = (
    DuplicateFamily(
        name="http-error-envelope-helper",
        canonical=None,
        rationale=(
            "THIRTEEN module-local ``json_error`` clones were deleted, one of which had minted "
            "a third ``WF_UPPER_SNAKE`` code vocabulary inside the HTTP envelope. Twelve "
            "survive under other names (``_err``, ``_bad``, ``_bad_request``, ``_rpc_error``, "
            '``_invalid_path``, …), each a one-statement re-derivation of the ``{"error": '
            '{"code", "message"}}`` wire shape. Every clone is a place the envelope drifts '
            "silently — a wrong status, an UPPER_SNAKE code where the wire wants "
            "lowercase_snake, a missing field — and no round-trip test can see it, because "
            "each handler's test asserts against that handler's own clone. There is "
            "deliberately NO canonical HTTP helper yet: the two-error-envelope rule keeps "
            "``AgentError`` and the wire shape apart, and this counter measures the population "
            "rather than mandating a merge. The fix for a thirteenth is to PROMOTE one shared "
            "helper, never to add another."
        ),
    ),
    DuplicateFamily(
        name="verdict-type",
        canonical="src/personalclaw/workflows/judge_contract.py",
        rationale=(
            "The engine implements verdict semantics several times over because the "
            "primitive was never named. The change that deleted ``CycleVerdict`` into "
            "``judge_contract.JudgeVerdict`` measured that 0 of 4 loop-verdict shapes "
            "satisfied ``validate_verdict`` — four dialects, none interoperable. 23 "
            "verdict-shaped types still live outside the canonical module, each with its own "
            "pass/fail tokens and its own reason field, so no supervisor, ledger or evaluator "
            "can read a verdict without knowing which dialect produced it. This is a COUNTER, "
            "not a ban: a decision in a genuinely different domain (an IP allow/deny result) "
            "is not destined to merge — but then it should not be NAMED a verdict, and that "
            "rename shrinks this number too."
        ),
    ),
    DuplicateFamily(
        name="durable-write",
        canonical="src/personalclaw/atomic_write.py",
        rationale=(
            "A handler rolled its own ``mkstemp`` + ``rename`` and so vanished from the "
            "history seam — the write landed on disk and no post-write hook ever fired, which "
            "is the swallowed-write defect with a green test on both sides. ``atomic_write.py`` "
            "is the ONE implementation that keeps that seam (and fsync durability) intact. "
            "Four functions across three files still pair a temp-file creation with a rename "
            "themselves. Thin wrappers that DELEGATE to ``atomic_write`` are deliberately not "
            "counted — three exist and they are the shape we want, not a re-derivation."
        ),
    ),
    DuplicateFamily(
        name="content-disposition-header",
        canonical="src/personalclaw/http_download.py",
        rationale=(
            "FIVE download routes each composed their own ``Content-Disposition`` value in THREE "
            "incompatible conventions, and the difference between them was a security bug rather "
            "than a style one: ``session_export`` redacted the user's text and folded it to "
            "ASCII, ``handlers/files.py`` used RFC 6266's ``filename*=UTF-8''`` and redacted "
            "nothing, and ``project_archive``'s name went into the plain quoted form with "
            "NEITHER — so a credential typed into a project name reached proxy logs and browser "
            "download history verbatim while the twin thirty lines away was clean. A per-site fix "
            "would have left two conventions and let the sixth route pick whichever neighbour it "
            "read first. ``http_download.py`` is the ONE emitter: it redacts, it emits both "
            "parameter forms, and it closes header injection by rebuilding the ASCII fallback "
            "from an allowlist. Measured at 0 sites outside it, so unlike the three families "
            "above this one is a floor rather than a backlog — a new hand-rolled site raises a "
            "file from absent to 1 and reds the ratchet. The fix for a sixth download is to CALL "
            "``attachment_disposition``, never to format the header again."
        ),
    ),
)

_ENUM_BASES = frozenset({"Enum", "StrEnum", "IntEnum", "Flag", "IntFlag"})
_TEMPFILE_FACTORIES = frozenset({"mkstemp", "NamedTemporaryFile", "mkdtemp"})
_RENAME_CALLS = frozenset({"replace", "rename"})
_CONTENT_DISPOSITION = "Content-Disposition"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _is_inline_value(value: ast.AST | None) -> bool:
    """A header value written in place: a string literal or an f-string."""
    return isinstance(value, ast.JoinedStr) or (
        isinstance(value, ast.Constant) and isinstance(value.value, str)
    )


def _marks_of(node: ast.AST) -> frozenset[str]:
    """What *node* itself is, of what the function-level families look for: ``"inline"``, a
    ``Content-Disposition`` value composed in place (``{"Content-Disposition": f"..."}`` or
    ``headers["Content-Disposition"] = "..."``); ``"temp"``, a temp-file factory called
    (``tempfile.mkstemp(...)``); ``"rename"``, ``os.replace`` or ``os.rename`` called."""
    if isinstance(node, ast.Dict):
        for key, value in zip(node.keys, node.values):
            if (
                isinstance(key, ast.Constant)
                and key.value == _CONTENT_DISPOSITION
                and _is_inline_value(value)
            ):
                return frozenset({"inline"})
        return frozenset()
    if isinstance(node, ast.Assign):
        if _is_inline_value(node.value) and any(
            isinstance(target, ast.Subscript)
            and isinstance(target.slice, ast.Constant)
            and target.slice.value == _CONTENT_DISPOSITION
            for target in node.targets
        ):
            return frozenset({"inline"})
        return frozenset()
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        found = set()
        if node.func.attr in _TEMPFILE_FACTORIES:
            found.add("temp")
        if (
            node.func.attr in _RENAME_CALLS
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "os"
        ):
            found.add("rename")
        return frozenset(found)
    return frozenset()


class _TreeIndex:
    """One file's tree, walked once for every reader of it.

    Each family's finder used to walk the whole tree, and the two function-level ones walked
    each function's subtree again, which was most of a render's time. ``nodes`` is the tree in
    ``ast.walk`` order, so a finder reading it reports in the order its own walk did.
    ``function_marks`` is each function, in that order, with the marks (``_marks_of``) found
    anywhere in its subtree, its nested functions' included, as ``ast.walk(function)`` reads it."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree

    @cached_property
    def nodes(self) -> list[ast.AST]:
        return list(ast.walk(self.tree))

    @cached_property
    def function_marks(self) -> list[tuple[ast.FunctionDef | ast.AsyncFunctionDef, frozenset[str]]]:
        marks: dict[int, set[str]] = {}
        pending: list[tuple[ast.AST, tuple[ast.AST, ...]]] = [(self.tree, ())]
        while pending:
            node, enclosing = pending.pop()
            found = _marks_of(node)
            if found:
                for function in enclosing:
                    marks[id(function)] |= found
            if isinstance(node, _FUNCTIONS):
                marks.setdefault(id(node), set())
                enclosing = (*enclosing, node)
            pending.extend((child, enclosing) for child in ast.iter_child_nodes(node))
        return [
            (node, frozenset(marks[id(node)]))
            for node in self.nodes
            if isinstance(node, _FUNCTIONS)
        ]


def _returns_error_envelope(node: ast.AST) -> bool:
    """True if *node* contains a ``{"error": {"code": ..., ...}}`` dict literal.

    Structural, not name-based: the family is defined by the SHAPE it re-derives, so
    renaming ``_err`` to ``_oops`` cannot dodge the counter.
    """
    for sub in ast.walk(node):
        if not isinstance(sub, ast.Dict):
            continue
        for key, value in zip(sub.keys, sub.values):
            if not (isinstance(key, ast.Constant) and key.value == "error"):
                continue
            if not isinstance(value, ast.Dict):
                continue
            inner = {k.value for k in value.keys if isinstance(k, ast.Constant)}
            if "code" in inner:
                return True
    return False


def _envelope_helper_sites(tree: ast.Module, index: _TreeIndex | None = None) -> list[str]:
    """Module-level functions whose whole body is an error-envelope construction.

    Bounded to <= 3 statements on purpose: the family is "a tiny helper that re-derives the
    envelope", not "a route handler that returns an error". A 400-line handler returning an
    envelope inline is a different (and much larger) population; counting it here would make
    the number un-actionable, because there is no sanctioned alternative for a handler yet.
    """
    sites: list[str] = []
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = [
            s
            for s in node.body
            if not (
                isinstance(s, ast.Expr)
                and isinstance(s.value, ast.Constant)
                and isinstance(s.value.value, str)
            )
        ]
        if len(body) > 3:
            continue
        if any(isinstance(s, ast.Return) and _returns_error_envelope(s) for s in body):
            sites.append(node.name)
    return sites


def _verdict_type_sites(tree: ast.Module, index: _TreeIndex | None = None) -> list[str]:
    """Classes named ``Verdict`` or ``*Verdict`` — the verdict-shaped type population."""
    return [
        node.name
        for node in (index or _TreeIndex(tree)).nodes
        if isinstance(node, ast.ClassDef)
        and (node.name == "Verdict" or node.name.endswith("Verdict"))
    ]


def _content_disposition_sites(tree: ast.Module, index: _TreeIndex | None = None) -> list[str]:
    """Functions that compose a ``Content-Disposition`` header VALUE inline.

    Keyed on the value POSITION, not on the text ``filename=`` appearing somewhere in the file.
    The looser form was tried first and produced three false positives that show why: two SEL log
    fields (``resources=f"filename={filename}"``) and one docstring that merely DESCRIBES the
    header. A ratchet whose first red is a docstring gets deleted, so the match is narrow:

    * ``{"Content-Disposition": <literal or f-string>}`` — the dict form all five original sites
      used; and
    * ``headers["Content-Disposition"] = <literal or f-string>`` — the same defect via subscript.

    A site that names the header and DELEGATES the value
    (``{"Content-Disposition": attachment_disposition(name)}``) is the shape we want, so a
    ``Call`` value does not match. That is the whole discrimination this counter makes.
    """
    return [
        function.name
        for function, marks in (index or _TreeIndex(tree)).function_marks
        if "inline" in marks
    ]


def _durable_write_sites(tree: ast.Module, index: _TreeIndex | None = None) -> list[str]:
    """Functions that BOTH create a temp file and commit it with ``os.replace``/``os.rename``.

    That pair IS the re-derivation. A function that calls ``atomic_write(...)`` — even one
    named ``_atomic_write`` — does not match, because delegating is the shape we want.
    """
    return [
        function.name
        for function, marks in (index or _TreeIndex(tree)).function_marks
        if {"temp", "rename"} <= marks
    ]


def scan_duplicates() -> Scan:
    """``{repo-relative path: {"count": N, "sites": ["family:symbol", ...]}}``."""
    per_file: dict[str, dict[str, Any]] = {}
    inspected: set[str] = set()
    canonical = {f.name: f.canonical for f in DUPLICATE_FAMILIES}
    for path in _src_py_files():
        facts = _facts(path)
        if facts is None:
            continue
        rel = _rel(path)
        inspected.add(rel)
        sites: list[str] = []
        for family, symbol in facts.sites:
            if canonical.get(family) == rel:
                continue  # the canonical implementation is not a duplicate of itself
            sites.append(f"{family}:{symbol}")
        if sites:
            per_file[rel] = {"count": len(sites), "sites": sorted(sites)}
    return Scan(frozenset(inspected), dict(sorted(per_file.items())))


def _duplication_block() -> dict[str, Any]:
    per_file = scan(RATCHET_DUPLICATION).rows
    by_family: dict[str, int] = {f.name: 0 for f in DUPLICATE_FAMILIES}
    for entry in per_file.values():
        for site in entry["sites"]:
            by_family[site.split(":", 1)[0]] += 1
    return {
        "families": [
            {"name": f.name, "canonical": f.canonical, "rationale": f.rationale}
            for f in DUPLICATE_FAMILIES
        ],
        "per_file": per_file,
        "totals": {
            "sites": sum(int(e["count"]) for e in per_file.values()),
            "files": len(per_file),
            "by_family": dict(sorted(by_family.items())),
        },
    }


def regressions_duplication(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Files whose duplicate-implementation counter ROSE, sorted. A DECREASE means a
    re-derivation was deleted or folded into the canonical, and is welcome."""
    base_per_file: dict[str, Any] = baseline["per_file"]
    lines: list[str] = []
    for rel in sorted(current["per_file"]):
        now = int(current["per_file"][rel]["count"])
        was = int(base_per_file.get(rel, {}).get("count", 0))
        if now <= was:
            continue
        new = sorted(
            set(current["per_file"][rel]["sites"])
            - set(base_per_file.get(rel, {}).get("sites", []))
        )
        lines.append(
            f"{rel}: re-derived implementations rose {was} -> {now}; new site(s): {new} "
            "— reuse the canonical implementation, do not raise the count"
        )
    return lines


# ── Ratchet 4: the import cycle may not take in a unit it does not hold ──────

#: Why the cycle ratchet records the units OUTSIDE the biggest cycle, not its size.
_CYCLE_RATIONALE = (
    "One import cycle holds most of core: on 2026-10-31, 268 of the 358 units over every import, "
    "and 71 counting only the imports that run at startup. A unit in it can't be built, tested or "
    "moved without the rest. The size can't be the gated number: a new module the dashboard "
    "imports that imports config joins the cycle by construction, and 3 of the 9 units added in "
    "the week before this ratchet did, so a count that may only fall would red ordinary features "
    "that no change to their own module could fix. What a PR can always do is keep a clean unit "
    "clean, so the baseline records the units outside the cycle, and one of them inside it is the "
    "red. A unit leaving the cycle, and a new unit made outside it, is recorded by running this "
    "generator in that commit. The size and its startup figure are printed in the gate report, "
    "ungated, and read at each release cut."
)


def _is_type_checking(test: ast.expr) -> bool:
    """``if TYPE_CHECKING:`` or ``if typing.TYPE_CHECKING:``, exactly. Any other test that names
    it (``if not TYPE_CHECKING:``) runs its body at startup."""
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    return (
        isinstance(test, ast.Attribute)
        and test.attr == "TYPE_CHECKING"
        and isinstance(test.value, ast.Name)
        and test.value.id == "typing"
    )


def _startup_nodes(tree: ast.Module) -> list[ast.AST]:
    """The import statements that run when the module is imported: module level and class
    bodies, both branches of an ``if`` and every arm of a ``try``, but not a function's body or
    an ``if TYPE_CHECKING`` block."""
    found: list[ast.AST] = []

    def walk(body: list[ast.stmt]) -> None:
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                found.append(node)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            elif isinstance(node, ast.If) and _is_type_checking(node.test):
                walk(node.orelse)
            elif isinstance(node, ast.Try):
                walk(node.body)
                for handler in node.handlers:
                    walk(handler.body)
                walk(node.orelse)
                walk(node.finalbody)
            else:
                for field_name in ("body", "orelse", "finalbody"):
                    inner = getattr(node, field_name, None)
                    if isinstance(inner, list):
                        walk([n for n in inner if isinstance(n, ast.stmt)])

    walk(tree.body)
    return found


@dataclass(frozen=True)
class UnitGraph:
    """Which unit imports which, and the first file that does: over every import, and over the
    imports that run at startup."""

    every: dict[str, set[str]]
    startup: dict[str, set[str]]
    sites: dict[tuple[str, str], str]


def _unit_graph() -> tuple[frozenset[str], UnitGraph]:
    """The unit graph and the files read to build it (every census file, bundled apps' too,
    whose imports are left out the way the direction ratchet leaves them out)."""
    units = census_units()
    every: dict[str, set[str]] = {unit: set() for unit in units}
    startup: dict[str, set[str]] = {unit: set() for unit in units}
    sites: dict[tuple[str, str], str] = {}
    inspected: set[str] = set()
    for path in _src_py_files():
        facts = _facts(path)
        if facts is None:
            continue
        inspected.add(_rel(path))
        in_src = _in_src(path)
        own = _unit_of(in_src)
        if own not in units or _is_bundled_app_module(in_src):
            continue
        for graph, modules in ((every, facts.imports()), (startup, facts.imports(startup=True))):
            for mod in modules:
                unit = mod.split(".")[1] if mod.count(".") else ""
                if unit in units and unit != own:
                    graph[own].add(unit)
                    if graph is every:
                        sites.setdefault((own, unit), _rel(path))
    return frozenset(inspected), UnitGraph(every, startup, sites)


def biggest_cycle(graph: dict[str, set[str]]) -> list[str]:
    """The units of the biggest import cycle, sorted: the biggest strongly connected component of
    two or more units (Tarjan, iterative), or none when the graph has no cycle. A tie goes to the
    component whose first unit sorts first, so the answer never depends on order."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    best: list[str] = []
    counter = 0
    for root in sorted(graph):
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(sorted(graph[root])))]
        while work:
            node, children = work[-1]
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(graph[child]))))
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            else:
                work.pop()
                if work:
                    parent = work[-1][0]
                    low[parent] = min(low[parent], low[node])
                if low[node] == index[node]:
                    component: list[str] = []
                    while True:
                        member = stack.pop()
                        on_stack.discard(member)
                        component.append(member)
                        if member == node:
                            break
                    component.sort()
                    if len(component) < 2:
                        continue
                    if len(component) > len(best) or (
                        len(component) == len(best) and component[0] < best[0]
                    ):
                        best = component
    return best


def scan_import_cycle() -> Scan:
    """``{"members": [...], "outside": [...], "startup_units": N}`` for the unit graph."""
    inspected, graph = _unit_graph()
    members = biggest_cycle(graph.every)
    return Scan(
        inspected,
        {
            "members": members,
            "outside": sorted(set(graph.every) - set(members)),
            "startup_units": len(biggest_cycle(graph.startup)),
            "ties": {unit: _ties(unit, set(members), graph) for unit in members},
        },
    )


def _import_cycle_block() -> dict[str, Any]:
    return cycle_block_from(scan(RATCHET_IMPORT_CYCLE))


#: Why the cycle's size is held release by release, and how.
_RELEASES_RATIONALE = (
    "The biggest import cycle may only shrink, release by release (v0.4.0 B2, #5813). Its size "
    "can't be held per pull request (see the rationale above), so each release's size is "
    "recorded once, by the bump that sets the release's version: a render of a tree whose "
    "version has no record adds one, with the size the tree has, and every record already here "
    "is carried as it is. A release whose cycle holds more units than the release before is the "
    "red: cut its edges before the release, never regenerate to bless it. A record, once on main, "
    "is never changed (the rail compares them with the base's)."
)


def release_of() -> str:
    """The release the tree is: ``pyproject.toml``'s ``[project] version``; ``""`` when it has
    none."""
    path = _repo_root() / "pyproject.toml"
    try:
        version = tomllib.loads(path.read_text(encoding="utf-8"))["project"]["version"]
    except (OSError, KeyError, TypeError, tomllib.TOMLDecodeError):
        return ""
    return version if isinstance(version, str) else ""


def committed_releases() -> list[dict[str, Any]]:
    """The cycle's release records the committed baseline holds, in order; none when it has
    none."""
    try:
        committed = json.loads(baseline_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    block = committed.get(RATCHET_IMPORT_CYCLE) if isinstance(committed, dict) else None
    records = block.get("releases") if isinstance(block, dict) else None
    return [dict(r) for r in records if isinstance(r, dict)] if isinstance(records, list) else []


def release_records(units: int, startup_units: int) -> list[dict[str, Any]]:
    """The committed records, carried as they are, and one for this tree's release when it has
    none, with the size the tree has."""
    records = committed_releases()
    release = release_of()
    if release and all(r.get("release") != release for r in records):
        records.append({"release": release, "units": units, "startup_units": startup_units})
    return records


def cycle_block_from(result: Scan) -> dict[str, Any]:
    """The cycle ratchet's block. ``outside``, the release records and the rationales are the
    baseline; ``_live`` holds the figures the render leaves out (``build_baseline``), so a new
    unit inside the cycle never asks for a regeneration."""
    rows = result.rows
    return {
        "outside": list(rows["outside"]),
        "rationale": _CYCLE_RATIONALE,
        "releases": release_records(len(rows["members"]), int(rows["startup_units"])),
        "releases_rationale": _RELEASES_RATIONALE,
        "_live": {
            "members": list(rows["members"]),
            "units": len(rows["members"]),
            "startup_units": int(rows["startup_units"]),
            "ties": dict(rows["ties"]),
        },
    }


def cycle_information(current: dict[str, Any]) -> str:
    """The gate report's information line for the cycle: its size, gated only at a release, and
    the size the last release recorded."""
    live = current["_live"]
    line = (
        f"the biggest import cycle holds {live['units']} units ({live['startup_units']} counting "
        f"only startup imports); {len(current['outside'])} units are outside it"
    )
    records = current.get("releases") or []
    if records:
        last = records[-1]
        line += f"; release {last['release']} recorded {last['units']}"
    return line


def _ties(unit: str, members: set[str], graph: UnitGraph) -> str:
    """The import edges that tie *unit* into the cycle, each with the file that makes it."""
    out = sorted(v for v in graph.every.get(unit, set()) if v in members)
    into = sorted(u for u in members if unit in graph.every.get(u, set()))
    parts = [f"{graph.sites[(unit, v)]} imports {v}" for v in out[:3]]
    parts += [f"{graph.sites[(u, unit)]} imports {unit}" for u in into[:3]]
    return f" ({'; '.join(parts)})" if parts else ""


def regressions_import_cycle(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Units the baseline records outside the cycle that are inside it now, sorted."""
    members = set(current["_live"]["members"])
    ties = current["_live"].get("ties", {})
    lines: list[str] = []
    for unit in sorted(set(baseline["outside"]) & members):
        lines.append(
            f"{unit}: was outside the import cycle and joined it{ties.get(unit, '')} — cut the "
            "import that pulled it in, do not regenerate to bless it"
        )
    return lines + regressions_release(current.get("releases") or [])


def release_record_problems(
    records: list[dict[str, Any]], base: list[dict[str, Any]] | None, release: str
) -> list[str]:
    """What is wrong with the committed release *records*, against the *base*'s records (``None``
    with no base to read): a record the base has, changed or removed; more than one record added;
    a release with two records; the newest record not this tree's own *release*."""
    problems: list[str] = []
    if not records:
        return ["the committed baseline holds no release record of the import cycle"]
    names = [str(record.get("release")) for record in records]
    if len(names) != len(set(names)):
        problems.append(f"a release has two records: {names}")
    if names[-1] != release:
        problems.append(
            f"the newest record is release {names[-1]}, and this tree is {release}: the bump "
            "records its release (python scripts/generate_structural_baseline.py)"
        )
    if base is not None:
        if records[: len(base)] != base:
            problems.append(
                f"a release record the base has was changed or removed: {base} on the base, "
                f"{records[: len(base)]} here"
            )
        elif len(records) - len(base) > 1:
            problems.append(f"more than one release record added: {records[len(base) :]}")
    return problems


def regressions_release(records: list[dict[str, Any]]) -> list[str]:
    """The newest release whose cycle holds more units than the release before it, if any: the
    size may only shrink, release by release."""
    if len(records) < 2:
        return []
    last, before = records[-1], records[-2]
    if int(last["units"]) <= int(before["units"]):
        return []
    return [
        f"release {last['release']}: the biggest import cycle holds {last['units']} units, more "
        f"than {before['units']} at release {before['release']} — cut its edges before the "
        "release, do not regenerate to bless it"
    ]


# ── One parse a file ─────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _FileFacts:
    """What the import-direction, duplication and import-cycle scans read of one file: the
    ``personalclaw`` modules it imports (all of them, and those that run at startup), and every
    duplicate family's sites in it, the canonical file's own included (the scan leaves those
    out)."""

    modules: tuple[str, ...] | None
    startup: tuple[str, ...] | None
    sites: tuple[tuple[str, str], ...]

    def imports(self, *, startup: bool = False) -> tuple[str, ...]:
        """The modules it imports, or those that run at startup with *startup*. A file outside
        src/personalclaw has none to read: the import scans refuse it (``_in_src``) first."""
        found = self.startup if startup else self.modules
        if found is None:
            raise ValueError("a file outside src/personalclaw has no package to resolve against")
        return found


def _duplicate_finders() -> tuple[tuple[str, Any], ...]:
    """Each duplicate family and its finder, ``finder(tree, index=...)``, read at call time so a
    finder a test patches is the one that runs."""
    return (
        ("http-error-envelope-helper", _envelope_helper_sites),
        ("verdict-type", _verdict_type_sites),
        ("durable-write", _durable_write_sites),
        ("content-disposition-header", _content_disposition_sites),
    )


_FACTS_CACHE: dict[tuple[object, ...], _FileFacts | None] = {}


def _facts(path: Path) -> _FileFacts | None:
    """*path*'s facts, from one parse of it, or ``None`` when it does not parse (``_parse``).

    Three scans read every file, and each used to parse it again, and every family's finder
    walked it again (``_TreeIndex``). Only the facts are kept, not the trees, which would hold
    close to a gigabyte. The key carries ``_parse``, ``_resolved`` and each finder, which a
    falsification test may monkeypatch, so a patched reader never serves a cached fact; and the
    file's size and modification time, so a fixture file rewritten between two renders is read
    again."""
    try:
        stat = path.stat()
    except OSError:
        return None
    finders = _duplicate_finders()
    key = (
        _parse,
        _resolved,
        *(finder for _, finder in finders),
        path,
        stat.st_mtime_ns,
        stat.st_size,
    )
    if key in _FACTS_CACHE:
        return _FACTS_CACHE[key]
    tree = _parse(path)
    facts = None
    if tree is not None:
        index = _TreeIndex(tree)
        try:
            # ``_imported_personalclaw_modules``' answer, from the walk every reader shares.
            modules: tuple[str, ...] | None = tuple(_resolved(path, index.nodes))
            startup: tuple[str, ...] | None = tuple(_resolved(path, _startup_nodes(tree)))
        except ValueError:
            # A file outside src/personalclaw, as a test plants one for the duplication scan:
            # its imports resolve against no package. The import scans refuse it first
            # (``_in_src``), so neither is ever read as no imports.
            modules = startup = None
        facts = _FileFacts(
            modules=modules,
            startup=startup,
            sites=tuple(
                (family, symbol)
                for family, finder in finders
                for symbol in finder(tree, index=index)
            ),
        )
    _FACTS_CACHE[key] = facts
    return facts


# ── Inventory, vacuity, ratchet dispatch ─────────────────────────────────────


def build_inventory(root: Path | None = None) -> dict[str, Any]:
    """Render all four structural ratchet baselines as a deterministic, JSON-safe dict.

    *root* points the census at another tree (a test fixture); with no *root* it reads this
    checkout.

    The live census count is deliberately NOT stored here. It changes whenever any module is
    added or deleted, so pinning it would make the byte-compare test demand a regeneration on
    routine commits — and a baseline people regenerate routinely is a baseline nobody reads.
    Vacuity is enforced at RUN time instead (``vacuity_failures``), against
    ``MIN_CENSUS_PY_FILES`` and against the census the run itself performed.
    """
    with _rooted(root):
        return {
            "generated_from": "scripts/generate_structural_baseline.py",
            "ratchets": list(RATCHETS),
            RATCHET_SIZE: _size_block(),
            RATCHET_IMPORT_DIRECTION: _import_direction_block(),
            RATCHET_DUPLICATION: _duplication_block(),
            RATCHET_IMPORT_CYCLE: _import_cycle_block(),
        }


def build_baseline(root: Path | None = None) -> str:
    """Render the inventory as a deterministic JSON string (sorted, trailing newline). A block's
    ``_live`` figures are left out: they change with every new unit, and only the comparison
    and the gate report read them."""
    inventory = build_inventory(root)
    rendered = {
        name: {k: v for k, v in block.items() if k != "_live"} if isinstance(block, dict) else block
        for name, block in inventory.items()
    }
    return json.dumps(rendered, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


_SCAN_CACHE: dict[str, tuple[tuple[object, object, Path], Scan]] = {}


def scan(ratchet: str) -> Scan:
    """One ratchet's scan, memoized for the life of the process.

    Each scan walks 915 files and costs ~2s; without a memo the six-gate aggregate would
    re-walk the tree a dozen times (three ratchets x inventory + vacuity). The tree does not
    change while a gate runs, so memoizing is safe — but the cache KEY carries the two
    functions a falsification test monkeypatches (``_parse`` and ``_src_py_files``), so a
    narrowed walk invalidates the cache instead of quietly serving a stale clean result. The
    key carries the root as well, so a fixture render never serves this checkout's scan, and
    is never served it. A cache that outlived its inputs would be its own vacuity bug, which
    is the last thing this file should ship.
    """
    builders = {
        RATCHET_SIZE: scan_sizes,
        RATCHET_IMPORT_DIRECTION: scan_upward_edges,
        RATCHET_DUPLICATION: scan_duplicates,
        RATCHET_IMPORT_CYCLE: scan_import_cycle,
    }
    if ratchet not in builders:
        raise ValueError(f"unknown structural ratchet {ratchet!r}; known: {list(RATCHETS)}")
    key = (_parse, _src_py_files, _repo_root())
    cached = _SCAN_CACHE.get(ratchet)
    if cached is not None and cached[0] == key:
        return cached[1]
    result = builders[ratchet]()
    _SCAN_CACHE[ratchet] = (key, result)
    return result


def vacuity_failures(ratchet: str | None = None) -> list[str]:
    """Vacuity assertions, as failure lines (one per broken ratchet).

    A rail that matches nothing looks clean, and that is the most common way a gate in this
    repo dies: a wrong root, a glob that stopped matching, a swallowed parse error, and the
    ratchet reports a spotless tree it never looked at. THREE checks, all keyed on the census:

    1. the census itself must see at least ``MIN_CENSUS_PY_FILES`` files (a broken walk);
    2. each ratchet must have inspected EXACTLY as many files as the census counted — fewer
       means it narrowed silently, and the count comes from the ratchet's OWN scan, not a
       parallel re-walk that could go stale;
    3. each ratchet must have touched every sub-package the census found on disk. A file count
       alone cannot see a whole package leaving the walk: with 66 packages, dropping one still
       leaves the total comfortably above any plausible floor.

    Pass ``ratchet`` to scope the result to one gate — that is how each gate reports its own
    vacuity failure through the aggregate instead of taking the other two down with it.
    """
    census = census_py_files()
    packages = census_packages()
    names = RATCHETS if ratchet is None else (ratchet,)
    failures: list[str] = []
    for name in names:
        if census < MIN_CENSUS_PY_FILES:
            failures.append(
                f"{name}: VACUITY — the census saw only {census} production .py files "
                f"(floor {MIN_CENSUS_PY_FILES}). The walk is broken, so a clean result means "
                "nothing. Fix the walk before trusting this gate."
            )
            continue
        inspected = scan(name).inspected
        if len(inspected) != census:
            failures.append(
                f"{name}: VACUITY — inspected {len(inspected)} of the {census} files the "
                "census counted. The ratchet narrowed silently; a rail that matches nothing "
                "looks clean."
            )
            continue
        # ``src/personalclaw/<pkg>/...`` → ``<pkg>``; ``src/personalclaw/mod.py`` → ``""``.
        seen_packages = {
            (parts[2] if len(parts) > 3 else "") for parts in (rel.split("/") for rel in inspected)
        }
        missed = sorted(packages - seen_packages)
        if missed:
            failures.append(
                f"{name}: VACUITY — inspected no file from {missed}. A whole sub-package left "
                "the walk while the file count stayed plausible."
            )
            continue
        if name == RATCHET_IMPORT_DIRECTION:
            dead = sorted(_declared_units() - census_units())
            if dead:
                failures.append(
                    f"{name}: VACUITY — the layer map names {dead}, and no such unit exists. A "
                    "rule over a dead name guards nothing: rename it in the map, or drop it."
                )
    return failures


def census_units() -> set[str]:
    """Every unit the census holds (:func:`_unit_of`), the package root left out."""
    return {_unit_of(_in_src(path)) for path in _src_py_files()} - {""}


def _declared_units() -> set[str]:
    """Every unit the layer map names: each rule's layers, and each declared layer."""
    named = set(ENTRY_POINT_UNITS) | set(FOUNDATION_UNITS)
    for rule in DIRECTION_RULES:
        named.update(rule.lower, rule.upper, rule.beside)
    return named - {"*"}


def ratchet_failures(ratchet: str, baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Every failure line for ONE ratchet: its vacuity failures first, then its backslides.

    Scoped to a single ratchet on purpose — that is what lets ``scripts/gate_report.py``
    register the four as four INDEPENDENT gates, so four simultaneous structural failures
    report as four rather than the first one hiding the rest.
    """
    if ratchet not in RATCHETS:
        raise ValueError(f"unknown structural ratchet {ratchet!r}; known: {list(RATCHETS)}")
    failures = vacuity_failures(ratchet)
    comparer = {
        RATCHET_SIZE: regressions_size,
        RATCHET_IMPORT_DIRECTION: regressions_import_direction,
        RATCHET_DUPLICATION: regressions_duplication,
        RATCHET_IMPORT_CYCLE: regressions_import_cycle,
    }[ratchet]
    return failures + comparer(baseline[ratchet], current[ratchet])


def stale_high(ratchet: str, baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Counters whose COMMITTED value is above the current one — a legitimate shrink that was
    never regenerated, leaving the ratchet's floor looser than reality. Not a code defect;
    the fix is to regenerate in the commit that did the shrinking."""
    lines: list[str] = []
    base, now = baseline[ratchet], current[ratchet]
    if ratchet == RATCHET_SIZE:
        slack = int(now["ceiling_slack_steps"])
        if slack > 0:
            lower_to = int(base["ceiling_lines"]) - slack * int(base["ceiling_step_lines"])
            lines.append(
                f"ceiling: the largest file dropped {slack} full step(s) below the committed "
                f"ceiling of {base['ceiling_lines']} — lower SIZE_CEILING_LINES to {lower_to}"
            )
        departed = sorted(set(base["watch_band_members"]) - set(now["watch_band_members"]))
        if departed:
            lines.append(
                f"watch band: committed {len(base['watch_band_members'])} members > current "
                f"{len(now['watch_band_members'])}; {departed} left the band (a split landed)"
            )
        return lines
    if ratchet == RATCHET_IMPORT_CYCLE:
        members = set(now["_live"]["members"])
        added = sorted(set(now["outside"]) - set(base["outside"]))
        if added:
            lines.append(
                f"outside the import cycle now, and not recorded: {added} (a unit left the cycle, "
                "or a new one was made outside it) — regenerate to keep them out"
            )
        gone = sorted(set(base["outside"]) - set(now["outside"]) - members)
        if gone:
            lines.append(f"recorded outside the import cycle, and no longer a unit: {gone}")
        return lines
    key = "edges" if ratchet == RATCHET_IMPORT_DIRECTION else "count"
    for rel, entry in sorted(base["per_file"].items()):
        was = int(entry[key])
        has = int(now["per_file"].get(rel, {}).get(key, 0))
        if was > has:
            lines.append(f"{rel}: committed {was} > current {has}")
    return lines


def baseline_path() -> Path:
    """Repo-root location of the committed ``structural-baseline.json``."""
    return _repo_root() / "structural-baseline.json"


def main() -> None:
    path = baseline_path()
    path.write_text(build_baseline(), encoding="utf-8")
    inventory = build_inventory()
    print(f"wrote {path}")
    print(f"  census: {census_py_files()} production .py files (floor {MIN_CENSUS_PY_FILES})")
    size = inventory[RATCHET_SIZE]
    print(
        f"  {RATCHET_SIZE}: ceiling {size['ceiling_lines']} lines "
        f"({len(size['over_ceiling'])} over it, {size['ceiling_slack_steps']} step(s) of slack), "
        f"{size['totals']['watched_files']} files in the {size['watch_band_lines']}-line band "
        f"(live headroom {watch_band_headroom()})"
    )
    imports = inventory[RATCHET_IMPORT_DIRECTION]["totals"]
    print(
        f"  {RATCHET_IMPORT_DIRECTION}: {imports['edges']} upward edges in "
        f"{imports['files']} files {imports['by_rule']}"
    )
    dup = inventory[RATCHET_DUPLICATION]["totals"]
    print(
        f"  {RATCHET_DUPLICATION}: {dup['sites']} re-derived sites in {dup['files']} files "
        f"{dup['by_family']}"
    )
    print(f"  {RATCHET_IMPORT_CYCLE}: {cycle_information(inventory[RATCHET_IMPORT_CYCLE])}")


if __name__ == "__main__":
    main()
