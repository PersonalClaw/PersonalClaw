"""Shrink-only STRUCTURAL ratchets over the committed baseline.

``structural-baseline.json`` is a GENERATED census (by
``scripts/generate_structural_baseline.py``) of three structural properties of production
``src/personalclaw`` — the shape of the tree rather than its behaviour:

  * **per-file size ceiling + a shrink-only band population** — no file may reach 6000 lines
    (one 1000-line step above the measured max of 5447), and the COUNT of files at or above the
    3000-line watch band (7) may only shrink. Growth WITHIN the band, below the ceiling, is
    deliberately not a violation: decay is a new 2,500-line module appearing, not three lines
    added to the file that by construction gets maintained most.
  * **module-boundary / import direction** — a declared layer order (the ledger is a leaf;
    core must not import the HTTP surface; core must not import its own published SDK facade).
    Each file's upward-edge count may only shrink.
  * **duplicate-implementation counter** — the families this codebase has repeatedly
    re-derived: the HTTP error envelope (13 clones deleted; 12 survive), verdict types
    (four dialects reconciled; 24 verdict-shaped types remain outside the canonical
    module), and durable write (the mkstemp+rename bypass; 5 sites).

None of those three defects fails a unit test — the code works. Only a census of the tree's
shape sees them, and only a ratchet makes the next one expensive.

This suite is the ratchet that keeps the census honest. It regenerates in-memory and asserts
every counter **may only shrink**:

  * A counter that ROSE — a new giant, a new upward import, a new re-derivation — reds CI,
    naming the file and the specific violation.
  * A DECREASE is welcome (a split, an inversion, a deletion). The ratchets do NOT demand
    equality and do NOT require the numbers to go down — only that they never go up. This is
    why they shipped at the MEASURED population and NOT at zero: a never-run gate given teeth
    at zero reds every pre-existing giant, upward import and clone at once (an outage). That
    has happened before, and this change exists partly to avoid repeating it.
  * And a ratchet that reds ORDINARY MAINTENANCE is an outage too, in slow motion — it teaches
    everyone to regenerate baselines, which kills every rail in the file. Hence
    ``test_an_ordinary_config_field_addition_to_the_largest_file_stays_green``: a real config
    round-trip edit to the repo's biggest module must stay PASS.

⚠️  FORBIDDEN-TO-RAISE RULE (do not weaken it): when a ratchet
    reds because a counter ROSE, the fix is to FIX THE CODE — split the file, invert the
    import, reuse the existing implementation — NEVER to regenerate
    ``structural-baseline.json`` to bless the higher number. Raising a committed count to make
    CI green re-hides exactly the decay this census exists to surface.

Every ratchet also carries a VACUITY assertion, because a rail that matches nothing looks
clean and is the most common way our gates die. All three are keyed on the census (file count
and package coverage), and the count comes from the ratchet's OWN scan rather than a parallel
re-walk — see ``vacuity_failures`` and the falsification tests at the bottom of this file.

# how to update
    Regenerate the committed baseline ONLY when a counter LEGITIMATELY SHRANK, and do it in
    that SAME commit::

        python scripts/generate_structural_baseline.py

    Each such commit should be able to point at the split, the inversion, or the deletion.
"""

from __future__ import annotations

import json
import tempfile
import textwrap
from pathlib import Path
from unittest import mock

import pytest

from scripts import gate_report
from scripts import generate_structural_baseline as gen

# The forbidden-to-raise sentence, asserted present in both the generator and this test so the
# forbidden-to-raise doc line cannot silently be dropped.
_FORBIDDEN_TO_RAISE = "never to regenerate"


def _committed() -> dict:
    path = gen.baseline_path()
    assert path.is_file(), (
        "structural-baseline.json is missing — generate it with "
        "`python scripts/generate_structural_baseline.py`"
    )
    return json.loads(path.read_text(encoding="utf-8"))


# ── The three ratchets ───────────────────────────────────────────────────────


def test_the_render_is_deterministic(tmp_path):
    """Two renders in the same process are byte-identical: sorted keys, sorted site lists, no
    timestamps, no absolute paths, no line numbers.

    Rendered over a small tree of this test's own; the real tree's render is the rails job's
    (``scripts/gate_report.py``). The fixture's findings are asserted too, so a render that
    ignored *root* (or was served this checkout's memoized scan) cannot pass, and this
    checkout's scan must not be served the fixture's afterwards.
    """
    files = {
        "src/personalclaw/__init__.py": "",
        "src/personalclaw/dashboard/app.py": "X = 1\n",
        "src/personalclaw/ledger/store.py": "from personalclaw.dashboard import app\n",
        "src/personalclaw/handlers.py": (
            'def _err(m):\n    return {"error": {"code": "bad", "message": m}}\n'
        ),
    }
    for rel, body in files.items():
        _module(tmp_path, rel, body)
    first = gen.build_baseline(tmp_path)
    assert first == gen.build_baseline(tmp_path)
    inv = json.loads(first)
    assert list(inv[gen.RATCHET_IMPORT_DIRECTION]["per_file"]) == [
        "src/personalclaw/ledger/store.py"
    ]
    assert inv[gen.RATCHET_DUPLICATION]["per_file"] == {
        "src/personalclaw/handlers.py": {
            "count": 1,
            "sites": ["http-error-envelope-helper:_err"],
        }
    }
    assert str(tmp_path) not in first
    assert gen._repo_root() == gen._REPO_ROOT
    # Each ratchet's memo now holds the fixture's scan, keyed on the fixture's root, so a call
    # with no root (this checkout) misses it and walks its own tree. Read off the key, never by
    # scanning this checkout: the suite does not read the real tree.
    assert sorted(gen._SCAN_CACHE) == sorted(gen.RATCHETS)
    for ratchet, (key, _) in gen._SCAN_CACHE.items():
        assert key[2] == tmp_path.resolve() != gen._REPO_ROOT, (ratchet, key)


# ── Never at zero (the rule, restated as a rail) ─────────────────────────────


def test_every_threshold_shipped_at_the_measured_population_not_at_zero():
    """Enforced shrink-only, NEVER at zero, because a never-run gate given
    teeth at zero reds the whole tree at once.

    Asserted on the committed numbers themselves, so a future change cannot quietly "clean
    up" a baseline to zero and hand the next contributor a tree-wide red.
    """
    committed = _committed()
    size = committed[gen.RATCHET_SIZE]
    assert size["ceiling_lines"] > 0, "the size ceiling is 0 — that reds every file at once"
    assert size["totals"]["watched_files"] > 0, "the watch band is empty — nothing is ratcheted"
    assert committed[gen.RATCHET_IMPORT_DIRECTION]["totals"]["edges"] > 0, (
        "the import-direction baseline is 0 edges. If that is real, record why — "
        "but check first that the walk did not break, because a broken walk also reports 0."
    )
    assert (
        committed[gen.RATCHET_DUPLICATION]["totals"]["sites"] > 0
    ), "the duplication baseline is 0 sites — same warning: a broken detector reports 0 too."


def test_the_watch_band_is_not_sitting_on_a_cliff():
    """The band was chosen at a real gap in the measured distribution, not at a round number.

    With POPULATION counting the band boundary is the whole trigger, so this matters more than it
    did when each member's length was pinned: a band placed 12 lines above the next-largest file
    would drag an innocent module in on an unrelated commit, and the first thing that teaches
    everyone is to regenerate the baseline — which kills every other ratchet in the file.
    Measured LIVE (168 lines at the 3000 band) rather than read from the baseline, because a
    stored headroom moves whenever any sub-band file grows and would itself demand a
    regeneration. This rail has already earned its keep: ``builtin_tools.py`` grew ~233
    lines in three days to 2467, cut the original 2500 band's headroom from 206 to 33, and
    forced the boundary to move to 2800 (see ``SIZE_WATCH_BAND_LINES``). Three files grown to 2700
    later held the 2800 band at exactly the floor, and it moved to 2900 (#5855). ``sandbox.py``
    grown to 2832 left the 2900 band 68 lines, and it moved to 3000.
    """
    headroom = gen.watch_band_headroom()
    assert headroom >= 100, (
        f"only {headroom} lines of headroom below the {gen.SIZE_WATCH_BAND_LINES}-line watch "
        "band — a file is about to be dragged in by an unrelated commit. Split that file now, "
        "or (if the band is genuinely mis-placed) move the band to a gap in the distribution and "
        "record why. Do NOT silently widen it."
    )
    size = _committed()[gen.RATCHET_SIZE]
    assert (
        size["watch_band_lines"] < size["ceiling_lines"]
    ), "the watch band is at or above the ceiling, so the band ratchets nothing"


def test_the_ceiling_leaves_the_biggest_file_room_for_ordinary_maintenance():
    """The ceiling must sit ABOVE the current max, not on it.

    A ceiling pinned at the measured maximum gives the ceiling-HOLDER zero headroom, and the
    holder here is ``config/loader.py`` — the file the config round-trip contract touches on every
    new field (dataclass + ``_meta`` + ``load()`` all live there). Pinned at the max, adding one
    boolean toggle would red CI and demand a 5,427-line split as its price. This rail is what
    stops a future "tighten the ceiling down to the max" cleanup from shipping that outage.
    """
    counts = gen.scan(gen.RATCHET_SIZE).rows
    biggest_file = max(counts, key=lambda rel: counts[rel])
    headroom = gen.SIZE_CEILING_LINES - counts[biggest_file]
    assert headroom >= 100, (
        f"only {headroom} lines of headroom on {biggest_file} ({counts[biggest_file]} lines vs a "
        f"{gen.SIZE_CEILING_LINES}-line ceiling) — a routine config-field addition would red the "
        "gate. Read the SIZE_CEILING_LINES comment before tightening this."
    )
    assert gen.SIZE_CEILING_LINES % gen.SIZE_CEILING_STEP_LINES == 0, (
        "the ceiling must be a whole step, so its rendered value stays stable while the max "
        "drifts by a few lines — otherwise the byte-compare test demands a regeneration on "
        "routine commits"
    )


def test_every_threshold_records_its_rationale():
    """Each threshold records its RATIONALE — what defect it exists to catch —
    so a future reader can tell a load-bearing limit from an arbitrary one.

    Asserted on the committed JSON, not on the generator's docstring: the rationale has to
    travel WITH the number to wherever the next reader lands (a CI failure sends them to the
    baseline file first).
    """
    committed = _committed()
    size_rationale = committed[gen.RATCHET_SIZE]["rationale"]
    assert len(size_rationale) > 200, "the size ceiling's rationale is a stub"
    for rule in committed[gen.RATCHET_IMPORT_DIRECTION]["rules"]:
        assert len(rule["rationale"]) > 200, f"{rule['name']} has no real rationale"
        assert rule["upper"], f"{rule['name']} names no upper layer — it ratchets nothing"
    foundation = committed[gen.RATCHET_IMPORT_DIRECTION]["foundation"]
    assert foundation, "the foundation names no unit"
    for unit, reason in foundation.items():
        # Each membership says which claim a reviewer can check: a role, or a measurement.
        assert reason.startswith(("role: ", "measured: ")) and len(reason) > 40, (unit, reason)
    for family in committed[gen.RATCHET_DUPLICATION]["families"]:
        assert len(family["rationale"]) > 200, f"{family['name']} has no real rationale"


def test_the_deliberate_non_ratchets_are_recorded_as_decisions():
    """The change states what it deliberately does NOT ratchet, so the omissions
    read as decisions rather than gaps. Pinned so a later reader cannot mistake a choice for
    an oversight — or delete the reasoning and leave the list."""
    doc = gen.__doc__ or ""
    assert "what this deliberately does NOT ratchet" in doc
    for omission in ("tests/", "complexity", "web/", "apps", "Total line count", "cycle's SIZE"):
        assert omission in doc, f"the deliberate-omission list lost {omission!r}"


def test_forbidden_to_raise_doc_line_is_present():
    """Every ratchet carries the forbidden-to-raise rule, and that phrase is
    asserted present by the rail itself so it cannot be quietly dropped — in BOTH the
    generator and this test, so neither can drop it unnoticed."""
    assert "FORBIDDEN-TO-RAISE" in (gen.__doc__ or "")
    assert _FORBIDDEN_TO_RAISE in (gen.__doc__ or "").lower()
    assert "FORBIDDEN-TO-RAISE" in (__doc__ or "")
    assert _FORBIDDEN_TO_RAISE in (__doc__ or "").lower()
    # And in the message a failing developer actually reads — a doc line nobody sees when the
    # gate reds is a doc line that will be dropped.
    source = Path(__file__).read_text(encoding="utf-8")
    assert "FORBIDDEN: do NOT regenerate structural-baseline.json" in source, (
        "the ratchet's own failure message lost the forbidden-to-raise instruction — a "
        "developer reading only the red would regenerate"
    )


# ── Reporting through the aggregate ──────────────────────────────────────────


def _clean_structural() -> dict:
    """A structural inventory and committed baseline in one: no file over the ceiling, no band
    member, no upward edge, no re-derivation. Each ratchet's real comparison reads it clean."""
    return {
        gen.RATCHET_SIZE: {
            "ceiling_lines": 1000,
            "watch_band_lines": 800,
            "watch_band_members": [],
            "over_ceiling": {},
        },
        gen.RATCHET_IMPORT_DIRECTION: {"per_file": {}},
        gen.RATCHET_DUPLICATION: {"per_file": {}},
        gen.RATCHET_IMPORT_CYCLE: {
            "outside": [],
            "_live": {"members": [], "units": 0, "startup_units": 0, "ties": {}},
        },
    }


def test_four_simultaneous_structural_violations_report_as_four(monkeypatch, tmp_path):
    """The ratchets report THROUGH the aggregate, so one red does not hide the others — proven,
    not asserted, and registration proven in the same breath (a ratchet that exists only as a
    pytest test is invisible to ``make gates``).

    ONE violation per structural ratchet at the same time (a new band entrant, a new upward
    import, a new re-derivation, a clean unit taken into the import cycle) against a clean
    committed baseline; the real comparison functions do the work. All four gates must come back
    FAIL in a SINGLE ``run_all_gates()`` call, and the rendered table must carry all four. The
    other three gates and the vacuity check are stubbed to pass: the rails job runs every gate on
    the real tree once (``scripts/gate_report.py``), and this test is about how the aggregate
    reports them.
    """
    from scripts import generate_config_baseline as config_gen
    from scripts import generate_docs_lint_baseline as docs_gen
    from scripts import generate_inert_surface_baseline as inert_gen

    render = '[{"path": "stub.field"}]\n'
    (tmp_path / "config.json").write_text(render, encoding="utf-8")
    monkeypatch.setattr(config_gen, "baseline_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(config_gen, "build_baseline", lambda: render)
    (tmp_path / "empty.json").write_text('{"per_file": {}}\n', encoding="utf-8")
    (tmp_path / "empty.sites.jsonl").write_text("", encoding="utf-8")
    monkeypatch.setattr(inert_gen, "sites_path", lambda: tmp_path / "empty.sites.jsonl")
    monkeypatch.setattr(inert_gen, "build_inventory", lambda: {"per_file": {}})
    monkeypatch.setattr(docs_gen, "baseline_path", lambda: tmp_path / "empty.json")
    monkeypatch.setattr(docs_gen, "build_inventory", lambda: {"per_file": {}})

    committed = tmp_path / "structural-baseline.json"
    baseline = _clean_structural()
    baseline[gen.RATCHET_IMPORT_CYCLE]["outside"] = ["synthetic_leaf"]
    committed.write_text(json.dumps(baseline) + "\n", encoding="utf-8")
    victim_size = "src/personalclaw/synthetic_giant.py"
    victim_import = "src/personalclaw/synthetic_edge.py"
    victim_dup = "src/personalclaw/synthetic_copy.py"
    current = _clean_structural()
    current[gen.RATCHET_SIZE]["watch_band_members"] = [victim_size]
    current[gen.RATCHET_IMPORT_DIRECTION]["per_file"] = {
        victim_import: {"edges": 1, "violations": ["up:synthetic"]}
    }
    current[gen.RATCHET_DUPLICATION]["per_file"] = {victim_dup: {"count": 1, "sites": ["s:1"]}}
    current[gen.RATCHET_IMPORT_CYCLE]["_live"]["members"] = ["synthetic_hub", "synthetic_leaf"]
    monkeypatch.setattr(gen, "baseline_path", lambda: committed)
    monkeypatch.setattr(gen, "build_inventory", lambda: json.loads(json.dumps(current)))
    monkeypatch.setattr(gen, "vacuity_failures", lambda ratchet=None: [])

    results = {r.name: r for r in gate_report.run_all_gates()}

    for ratchet in gen.RATCHETS:
        assert ratchet in results, f"{ratchet} is not registered in scripts/gate_report.py"
        assert results[ratchet].ok is False, f"{ratchet} did not fail"
        assert results[ratchet].failures, f"{ratchet} failed with no failure line"
        assert not any(
            "raised" in line for line in results[ratchet].failures
        ), f"{ratchet} failed by RAISING, not by ratcheting: {results[ratchet].failures}"
    assert any(victim_size in ln for ln in results[gen.RATCHET_SIZE].failures)
    assert any(victim_import in ln for ln in results[gen.RATCHET_IMPORT_DIRECTION].failures)
    assert any(victim_dup in ln for ln in results[gen.RATCHET_DUPLICATION].failures)
    assert any("synthetic_leaf" in ln for ln in results[gen.RATCHET_IMPORT_CYCLE].failures)

    # All four appear in the ONE rendered table — the point of reporting through the
    # aggregate, with the three stubbed gates passing beside them.
    report = gate_report.render_report(list(results.values()))
    for ratchet in gen.RATCHETS:
        assert f"{ratchet} FAIL (" in report
    assert "SUMMARY: 4 of 7 gate(s) FAILED" in report, report


# ── Vacuity: a rail that matches nothing looks clean ─────────────────────────


def test_an_empty_walk_fires_the_vacuity_assertion_for_every_ratchet(monkeypatch):
    """FALSIFICATION: make the walk find NOTHING and confirm every ratchet reports VACUITY
    rather than reading clean.

    This is the failure mode that kills gates here: a wrong root, a glob that stopped matching,
    a rename. Without this check all three ratchets would report a spotless tree.
    """
    monkeypatch.setattr(gen, "_src_py_files", lambda: [])
    failures = gen.vacuity_failures()
    assert len(failures) == len(gen.RATCHETS), failures
    for ratchet in gen.RATCHETS:
        assert any(ratchet in line and "VACUITY" in line for line in failures), failures
    # And the ratchet reads CLEAN on that empty walk — which is exactly why vacuity must gate
    # it. Proven, so nobody "simplifies" the vacuity check away as redundant.
    empty = gen.build_inventory()
    assert gen.regressions_size(_committed()[gen.RATCHET_SIZE], empty[gen.RATCHET_SIZE]) == []
    # …and the gate as a whole still FAILS, because vacuity comes first.
    assert gen.ratchet_failures(gen.RATCHET_SIZE, _committed(), empty)


def test_dropping_a_whole_subpackage_fires_vacuity_even_though_the_count_stays_plausible(
    monkeypatch,
):
    """FALSIFICATION, third shape: an exclusion rule that swallows an entire package.

    ``dashboard/`` is where most of the import-direction violations live. Dropping it leaves
    the file count well above the floor, so the count check alone reads clean — and the
    ratchet would report that core no longer imports the HTTP surface. The package-coverage
    check is what catches it.
    """
    real_files = gen._src_py_files()
    kept = [p for p in real_files if "/dashboard/" not in p.as_posix()]
    assert (
        gen.MIN_CENSUS_PY_FILES < len(kept) < len(real_files)
    ), f"the arithmetic this test depends on changed: {len(kept)} kept of {len(real_files)}"

    # census_packages reads the disk directly, so it still knows dashboard/ exists.
    monkeypatch.setattr(gen, "_src_py_files", lambda: kept)
    failures = gen.vacuity_failures(gen.RATCHET_IMPORT_DIRECTION)
    assert failures, "a whole package left the walk and the ratchet read clean"
    assert "dashboard" in failures[0] and "VACUITY" in failures[0], failures


def test_the_walk_cannot_wander_into_a_worktree_or_a_vendor_directory():
    """This repo is routinely checked out as ~200 concurrent worktrees. A census that counted
    another agent's tree is not a measurement of THIS repo, and its number would drift every
    run. Two guarantees: the walk is rooted at ``src/personalclaw`` (never the repo root), and
    the excluded-directory floor names every vendor/worktree dir explicitly.

    🪤 THIS TEST USED TO PASS VACUOUSLY IN THE EXACT CASE IT GUARDS. Its per-path loop ran over
    ``_src_py_files()``, and the bug was that ``_src_py_files()`` returned ``[]`` inside any
    worktree — so the loop body never executed and the assertion held over nothing while the
    census was zero and 18 other tests were red. Hence the floor below: a per-item rail must
    assert it HAD items."""
    for excluded in (".worktrees", "node_modules", ".venv", "build", "__pycache__", ".git"):
        assert excluded in gen._EXCLUDED_DIR_NAMES, f"{excluded} left the exclusion floor"
    root = gen._src_root().as_posix()
    assert root.endswith("/src/personalclaw")
    files = gen._src_py_files()
    assert len(files) >= gen.MIN_CENSUS_PY_FILES, (
        f"the walk produced {len(files)} files, so every per-path assertion below is vacuous. "
        f"This is what a broken exclusion looks like from inside this test."
    )
    for path in files:
        assert path.as_posix().startswith(root + "/"), f"{path} is outside the census root"
        # Relative to the root, NOT absolute: an excluded name in an ANCESTOR (`.worktrees`) is
        # not this repo's business, and matching it was the bug.
        rel = path.relative_to(gen._src_root())
        assert not (gen._EXCLUDED_DIR_NAMES & set(rel.parts)), path


def test_an_excluded_name_in_an_ANCESTOR_directory_does_not_empty_the_census():
    """The regression, reproduced without needing to be in a worktree.

    A tree laid out as ``<tmp>/.worktrees/wt/src/personalclaw/...`` is exactly the shape a git
    worktree gives this repo: `.worktrees` is an ancestor of the census root, so the old
    absolute-path check matched every single file and the census was 0. The files themselves sit
    in perfectly ordinary package directories.
    """
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / ".worktrees" / "wt" / "src" / "personalclaw"
        (root / "workflows").mkdir(parents=True)
        (root / "__init__.py").write_text("", encoding="utf-8")
        (root / "workflows" / "tick.py").write_text("x = 1\n", encoding="utf-8")
        # And one file that SHOULD still be excluded, to prove the filter is not simply off.
        (root / "workflows" / "__pycache__").mkdir()
        (root / "workflows" / "__pycache__" / "tick.cpython-312.py").write_text(
            "", encoding="utf-8"
        )

        with mock.patch.object(gen, "_REPO_ROOT", root.parents[1]):
            assert gen._src_root() == root, "the patch did not take — this test measures nothing"
            found = {p.relative_to(root).as_posix() for p in gen._src_py_files()}

    assert found == {"__init__.py", "workflows/tick.py"}, (
        f"expected the two real files and nothing else, got {sorted(found)}. An empty set is the "
        f"original bug: `.worktrees` matched on the ancestor path."
    )


# ── Detector rails: a false CLEAR passes the ratchet silently ────────────────
#
# A false RED is loud (someone investigates). A false CLEAR lowers a counter and sails through
# the shrink-only comparison, and the ratchet quietly stops watching. These synthetic-tree
# tests pin each detector's shape so a "simplification" cannot blind it.


def _module(tmp_path: Path, name: str, body: str):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body).lstrip(), encoding="utf-8")
    return gen._parse(path)


def test_the_envelope_detector_is_keyed_on_the_SHAPE_not_the_helper_name(tmp_path):
    """A clone renamed from ``_err`` to something innocent is still a clone. Keying on the
    dict shape (``{"error": {"code": ...}}``) is what makes the counter un-dodgeable."""
    tree = _module(
        tmp_path,
        "handler.py",
        """
        def _oops(code, message, status):
            return web.json_response({"error": {"code": code, "message": message}}, status=status)

        def _unrelated(x):
            return {"data": x}
        """,
    )
    assert gen._envelope_helper_sites(tree) == ["_oops"]


def test_the_envelope_detector_ignores_a_full_route_handler(tmp_path):
    """Bounded to <= 3 statements on purpose. A 40-line handler that returns an envelope inline
    is a much larger population with no sanctioned alternative yet, and counting it would make
    the number un-actionable — see the family's rationale."""
    tree = _module(
        tmp_path,
        "route.py",
        """
        async def api_thing(request):
            body = await request.json()
            name = body.get("name")
            if not name:
                return web.json_response({"error": {"code": "bad", "message": "no name"}})
            result = do(name)
            log(result)
            return web.json_response({"ok": True})
        """,
    )
    assert gen._envelope_helper_sites(tree) == []


def test_the_durable_write_detector_does_not_count_a_delegating_wrapper(tmp_path):
    """Three helpers named ``_atomic_write*`` DELEGATE to ``atomic_write`` — that is the shape
    we want, not a re-derivation. Counting them would inflate the number and, worse, teach the
    next reader that wrapping the canonical helper is the defect."""
    tree = _module(
        tmp_path,
        "writers.py",
        """
        def _atomic_write(path, data):
            atomic_write(path, json.dumps(data), fsync=True)

        def _rolls_its_own(path, data):
            fd, tmp = tempfile.mkstemp(dir=str(path.parent))
            os.write(fd, data)
            os.close(fd)
            os.replace(tmp, path)
        """,
    )
    assert gen._durable_write_sites(tree) == ["_rolls_its_own"]


def test_the_verdict_detector_counts_the_named_family(tmp_path):
    """Name-based on purpose, and the rationale says why: a decision in a genuinely different
    domain is not destined to merge into the canonical algebra — but then it should not be
    NAMED a verdict, and the rename shrinks the counter too."""
    tree = _module(
        tmp_path,
        "d.py",
        """
        class Verdict: pass
        class TrustVerdict: pass
        class VerdictRecord: pass
        class Decision: pass
        """,
    )
    assert sorted(gen._verdict_type_sites(tree)) == ["TrustVerdict", "Verdict"]


def test_the_content_disposition_detector_counts_only_an_INLINE_header_value(tmp_path):
    """This family's floor is 0, so it is the one detector whose vacuity matters most: a rule that
    matched nothing would read exactly like a clean tree.

    Two discriminations are load-bearing. A site that DELEGATES the value to
    ``attachment_disposition`` is the shape the family wants and must not count — otherwise the
    ratchet reds the fix. And a docstring or an SEL log field that merely contains the text
    ``filename=`` must not count either: the first draft of this detector keyed on that text and
    produced three false positives (``api_outbox_notify``, ``api_outbox_download`` and
    ``export_filename``), none of which emits a header. A ratchet whose first red is a docstring
    gets deleted.
    """
    tree = _module(
        tmp_path,
        "d.py",
        '''
        def dict_form():
            return web.Response(headers={"Content-Disposition": f\'attachment; filename="{n}"\'})

        def rfc_form():
            return {"Content-Disposition": "attachment; filename*=UTF-8\'\'x"}

        def subscript_form():
            resp.headers["Content-Disposition"] = f\'attachment; filename="{n}"\'

        def delegates():
            return {"Content-Disposition": attachment_disposition(n)}

        def only_mentions_it():
            """Emits attachment; filename="x" as the header."""
            _sel().log(resources=f"filename={n}")
        ''',
    )
    assert gen._content_disposition_sites(tree) == ["dict_form", "rfc_form", "subscript_form"]


def test_a_function_counts_what_its_nested_function_does(tmp_path):
    """A function-level family reads the function's whole subtree, its nested functions
    included, as ``ast.walk(function)`` does: a handler whose inner helper composes the header
    inline, or commits the temp file it made, is a site itself. Its inner helper is a site only
    for what it does on its own. The render reads each file in one walk (``_TreeIndex``), and
    this is the reading that walk must keep: no file in the tree nests a site, so a walk that
    marked only the innermost function would still render the committed baseline."""
    tree = _module(
        tmp_path,
        "nested.py",
        """
        def handler():
            def headers():
                return {"Content-Disposition": f'attachment; filename="{n}"'}
            return headers()

        def writer(path, data):
            fd, tmp = tempfile.mkstemp(dir=str(path.parent))

            def commit():
                os.replace(tmp, path)

            os.write(fd, data)
            commit()

        class Store:
            def save(self):
                def inner():
                    return {"Content-Disposition": "inline"}
                return inner()
        """,
    )
    assert sorted(gen._content_disposition_sites(tree)) == ["handler", "headers", "inner", "save"]
    assert gen._durable_write_sites(tree) == ["writer"]


def test_the_content_disposition_family_is_at_its_floor_of_zero():
    """The family ships at 0 rather than at a measured population, which is the OPPOSITE of the
    other three — and legitimate only because the unification that emptied it landed in the same
    commit. Five inline sites existed on ``96691faf8``; all five now delegate to
    ``http_download.attachment_disposition``. Recorded here so a future reader can tell "at the
    floor" from "the detector broke", which the module docstring warns look identical.
    """
    committed = _committed()[gen.RATCHET_DUPLICATION]
    assert committed["totals"]["by_family"]["content-disposition-header"] == 0
    family = next(f for f in committed["families"] if f["name"] == "content-disposition-header")
    assert family["canonical"] == "src/personalclaw/http_download.py"


def test_the_import_direction_rule_resolves_relative_imports(tmp_path, monkeypatch):
    """``from ..dashboard import x`` never contains the string ``personalclaw.dashboard``, so a
    grep-shaped rule would miss the most idiomatic way to write the violation. Resolving
    relative imports is what keeps the rule from being a rail that matches nothing.

    Driven against a SYNTHETIC src root, never by writing a probe into the real tree: a stray
    file under ``src/personalclaw`` would red the byte-compare gate for every other suite
    running concurrently, and a failed teardown would leave it there.
    """
    monkeypatch.setattr(gen, "_src_root", lambda: tmp_path)
    probe = tmp_path / "workflows" / "probe.py"
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text(
        "from ..dashboard import state\nfrom .journal import x\nimport personalclaw.sdk.model\n",
        encoding="utf-8",
    )
    tree = gen._parse(probe)
    assert tree is not None
    modules = gen._imported_personalclaw_modules(probe, tree)
    assert "personalclaw.dashboard" in modules, modules
    assert "personalclaw.workflows.journal" in modules, modules
    assert "personalclaw.sdk.model" in modules, modules


def test_an_import_from_the_package_itself_names_each_module_it_brings(tmp_path, monkeypatch):
    """``from personalclaw import config`` is how most modules here import another, and read as
    plain ``personalclaw`` it named nothing, so no rule could see the HTTP layer imported that
    way. Each module it brings is listed, from the absolute form and from ``from . import`` in a
    top-level module alike."""
    monkeypatch.setattr(gen, "_src_root", lambda: tmp_path)
    probe = tmp_path / "probe.py"
    probe.write_text(
        "from personalclaw import dashboard, config\nfrom . import sdk\n", encoding="utf-8"
    )
    tree = gen._parse(probe)
    assert tree is not None
    modules = gen._imported_personalclaw_modules(probe, tree)
    for name in ("personalclaw.dashboard", "personalclaw.config", "personalclaw.sdk"):
        assert name in modules, modules


def test_a_top_level_module_is_a_unit_a_rule_can_name():
    """A top-level module used to read as the package root, so a rule naming ``atomic_write``
    as its lower layer applied to no file at all. Each top-level module is a unit of its own."""
    assert gen._unit_of("config/loader.py") == "config"
    assert gen._unit_of("atomic_write.py") == "atomic_write"
    assert gen._unit_of("__init__.py") == ""
    rule = gen.DirectionRule(
        name="probe", lower=("atomic_write",), upper=("dashboard",), rationale="probe"
    )
    assert rule.applies_to("atomic_write.py") is True
    assert rule.applies_to("config/loader.py") is False


def test_the_upper_layer_may_import_itself():
    """``dashboard/`` importing ``dashboard/`` is not a violation, and neither is ``sdk/``
    importing ``sdk/``. A rule that flagged intra-layer imports would report hundreds of false
    reds and be deleted within a day."""
    rule = next(r for r in gen.DIRECTION_RULES if r.upper == ("dashboard",))
    assert rule.applies_to("workflows/handlers.py") is True
    assert rule.applies_to("dashboard/handlers/core.py") is False
    assert rule.applies_to("agent.py") is True, "top-level modules are part of core"


def test_an_entry_point_imports_the_http_surface_on_purpose():
    """The gateway and the CLI start the dashboard, so their imports of it point down: they are
    the declared layer above it, not edges the HTTP rule grandfathers. A domain module, and a
    top-level one beside them, is still held to the rule, and so is the published facade."""
    rule = next(r for r in gen.DIRECTION_RULES if r.upper == ("dashboard",))
    for entry in ("gateway.py", "cli_server.py", "cli_doctor.py", "app_cli.py"):
        assert rule.applies_to(entry) is False, entry
    for below in ("agent.py", "workflows/engine.py", "sdk/channel.py", "gateway_services.py"):
        assert rule.applies_to(below) is True, below
    facade = next(r for r in gen.DIRECTION_RULES if r.upper == ("sdk",))
    assert facade.applies_to("app_cli.py") is True, "an entry point may not lean on the facade"


def test_a_dead_name_in_the_layer_map_fires_vacuity(monkeypatch):
    """A unit renamed away leaves its old name in the map, guarding nothing while the gate reads
    clean. Every name the layer map declares must be a unit the census holds."""
    assert gen.vacuity_failures(gen.RATCHET_IMPORT_DIRECTION) == []
    monkeypatch.setattr(gen, "ENTRY_POINT_UNITS", (*gen.ENTRY_POINT_UNITS, "cli_long_gone"))
    failures = gen.vacuity_failures(gen.RATCHET_IMPORT_DIRECTION)
    assert len(failures) == 1 and "cli_long_gone" in failures[0], failures


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    """A synthetic ``src/personalclaw`` under *root*, for a render pointed at it."""
    src = root / "src" / "personalclaw"
    for rel, body in files.items():
        path = src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    return src


def test_a_foundation_unit_that_imports_a_domain_unit_reds(tmp_path):
    """The foundation may import only itself. The import here is the shape the census could not
    see before: a top-level module importing through the package itself. Its red names the two
    fixes: move the shared piece down, or declare a unit that imports only the foundation."""
    src = _write_tree(
        tmp_path,
        {
            "__init__.py": "",
            "atomic_write.py": "import os\n",
            "config/__init__.py": "",
            "dashboard/__init__.py": "",
            "workflows/__init__.py": "from personalclaw import dashboard\n",
            "probe_helper.py": "from personalclaw import config\n",
        },
    )
    with gen._rooted(tmp_path):
        before = {"per_file": gen.scan_upward_edges().rows}
        (src / "atomic_write.py").write_text(
            "from personalclaw import probe_helper, workflows\n", encoding="utf-8"
        )
        after = {"per_file": gen.scan_upward_edges().rows}
        failures = gen.regressions_import_direction(before, after)
    assert len(failures) == 1 and failures[0].startswith(
        "src/personalclaw/atomic_write.py"
    ), failures
    assert "foundation-imports-only-foundation -> personalclaw.workflows" in failures[0]
    assert "if ['probe_helper'] belong(s) in the foundation" in failures[0], failures[0]


def test_the_documents_package_that_imports_another_unit_reds(tmp_path):
    """🔴 Red before this: documents imported security, web and doc_parser, so it could not be
    built or tested without core. It is a leaf pilot now (v0.4.0 B4): an import of any other unit,
    a foundation unit's included, is the red; an import inside documents is not."""
    src = _write_tree(
        tmp_path,
        {
            "__init__.py": "",
            "security.py": "",
            "documents/__init__.py": "",
            "documents/model.py": "",
            "documents/from_markup.py": "from personalclaw.documents import model\n",
        },
    )
    with gen._rooted(tmp_path):
        before = {"per_file": gen.scan_upward_edges().rows}
        (src / "documents" / "from_markup.py").write_text(
            "from personalclaw.documents import model\nfrom personalclaw import security\n",
            encoding="utf-8",
        )
        after = {"per_file": gen.scan_upward_edges().rows}
        failures = gen.regressions_import_direction(before, after)
    assert len(failures) == 1, failures
    assert failures[0].startswith("src/personalclaw/documents/from_markup.py"), failures
    assert "documents-imports-only-documents -> personalclaw.security" in failures[0], failures


def test_a_unit_below_the_entry_points_that_imports_one_reds(tmp_path):
    """A unit below the entry points that imports one leans on the whole gateway. An entry point
    importing another is the layer composing itself, and stays green."""
    src = _write_tree(
        tmp_path,
        {"__init__.py": "", "gateway.py": "", "cli_run.py": "", "workflows/__init__.py": ""},
    )
    with gen._rooted(tmp_path):
        before = {"per_file": gen.scan_upward_edges().rows}
        (src / "workflows" / "__init__.py").write_text(
            "from personalclaw import gateway\n", encoding="utf-8"
        )
        (src / "cli_run.py").write_text("from personalclaw import gateway\n", encoding="utf-8")
        after = {"per_file": gen.scan_upward_edges().rows}
        failures = gen.regressions_import_direction(before, after)
    assert len(failures) == 1, failures
    assert failures[0].startswith("src/personalclaw/workflows/__init__.py"), failures
    assert "nothing-below-the-entry-points-imports-them -> personalclaw.gateway" in failures[0]


def _cycle(root: Path) -> dict:
    """The import-cycle block for the synthetic tree under *root*, read afresh."""
    with gen._rooted(root):
        return gen.cycle_block_from(gen.scan_import_cycle())


#: Two units that import each other, the cycle, and one unit outside it that imports into it.
_CYCLE_TREE = {
    "__init__.py": "",
    "hub_a.py": "from personalclaw import hub_b\n",
    "hub_b.py": "from personalclaw import hub_a\n",
    "leaf.py": "from personalclaw import hub_a\n",
}


def test_a_unit_outside_the_cycle_pulled_into_it_reds_naming_the_imports(tmp_path):
    """A clean unit staying clean is what a PR can always do, so a unit the baseline records
    outside the cycle and finds inside it is the red. It names the imports that tie it in, each
    with its file, so the cut is one read away."""
    src = _write_tree(tmp_path, _CYCLE_TREE)
    baseline = _cycle(tmp_path)
    assert baseline["outside"] == ["leaf"] and baseline["_live"]["members"] == ["hub_a", "hub_b"]
    (src / "hub_b.py").write_text("from personalclaw import hub_a, leaf\n", encoding="utf-8")
    current = _cycle(tmp_path)
    failures = gen.regressions_import_cycle(baseline, current)
    assert len(failures) == 1 and failures[0].startswith("leaf: was outside the import cycle")
    assert "src/personalclaw/leaf.py imports hub_a" in failures[0], failures[0]
    assert "src/personalclaw/hub_b.py imports leaf" in failures[0], failures[0]


def test_a_new_unit_made_outside_the_cycle_asks_for_its_generator_run(tmp_path):
    """A new unit made outside the cycle is growth the baseline records, by a generator run in
    that commit. Until it runs, the shrink-side check names the unit, and the comparison stays
    green: nothing joined."""
    src = _write_tree(tmp_path, _CYCLE_TREE)
    baseline = _cycle(tmp_path)
    (src / "fresh.py").write_text("from personalclaw import hub_a\n", encoding="utf-8")
    current = _cycle(tmp_path)
    assert gen.regressions_import_cycle(baseline, current) == []
    stale = gen.stale_high(
        gen.RATCHET_IMPORT_CYCLE,
        {gen.RATCHET_IMPORT_CYCLE: baseline},
        {gen.RATCHET_IMPORT_CYCLE: current},
    )
    assert len(stale) == 1 and "['fresh']" in stale[0], stale


def test_a_new_unit_made_inside_the_cycle_stays_green(tmp_path):
    """A new module the cycle both imports and is imported by joins it by construction, and no
    change to the module alone could keep it out. It reds nothing and asks for no regeneration:
    the baseline records only the units outside, and those did not change."""
    src = _write_tree(tmp_path, _CYCLE_TREE)
    baseline = _cycle(tmp_path)
    (src / "feature.py").write_text("from personalclaw import hub_a\n", encoding="utf-8")
    (src / "hub_b.py").write_text("from personalclaw import hub_a, feature\n", encoding="utf-8")
    current = _cycle(tmp_path)
    assert "feature" in current["_live"]["members"]
    assert gen.regressions_import_cycle(baseline, current) == []
    assert current["outside"] == baseline["outside"]
    inventories = ({gen.RATCHET_IMPORT_CYCLE: baseline}, {gen.RATCHET_IMPORT_CYCLE: current})
    assert gen.stale_high(gen.RATCHET_IMPORT_CYCLE, *inventories) == []


def _released(root: Path, version: str, records: list[dict] | None = None) -> None:
    """*root* is release *version* (its ``pyproject.toml``), with *records* as the committed
    baseline's cycle release records (no committed baseline when ``None``)."""
    (root / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
    if records is not None:
        committed = {gen.RATCHET_IMPORT_CYCLE: {"releases": records}}
        (root / "structural-baseline.json").write_text(json.dumps(committed), encoding="utf-8")


def test_a_release_with_no_record_gets_one_with_its_cycles_size(tmp_path):
    """🔴 Red before this: the cycle's size was printed and never kept. A render of a release
    that has no record now adds one, with the size the tree has: the bump that sets the version
    records it."""
    _write_tree(tmp_path, _CYCLE_TREE)
    _released(tmp_path, "0.4.0")
    block = _cycle(tmp_path)
    assert block["releases"] == [{"release": "0.4.0", "units": 2, "startup_units": 2}]
    assert "release 0.4.0 recorded 2" in gen.cycle_information(block)


def test_a_release_record_is_carried_as_it_is_while_the_cycle_changes(tmp_path):
    """Between releases the size moves with ordinary features, and the record holds the size the
    release had: it is carried as it is, and nothing asks for a regeneration or reds."""
    src = _write_tree(tmp_path, _CYCLE_TREE)
    recorded = [{"release": "0.4.0", "units": 2, "startup_units": 2}]
    _released(tmp_path, "0.4.0", recorded)
    (src / "feature.py").write_text("from personalclaw import hub_a\n", encoding="utf-8")
    (src / "hub_b.py").write_text("from personalclaw import hub_a, feature\n", encoding="utf-8")
    block = _cycle(tmp_path)
    assert block["_live"]["units"] == 3 and block["releases"] == recorded
    assert gen.regressions_import_cycle(block, block) == []


def test_a_release_whose_cycle_grew_past_the_release_before_reds(tmp_path):
    """🔴 Red before this: a release could hold a bigger cycle than the last one and nothing said
    so. The bump's record now holds more units than the release before it, and that is the red,
    naming both releases and both sizes."""
    src = _write_tree(tmp_path, _CYCLE_TREE)
    (src / "feature.py").write_text("from personalclaw import hub_a\n", encoding="utf-8")
    (src / "hub_b.py").write_text("from personalclaw import hub_a, feature\n", encoding="utf-8")
    _released(tmp_path, "0.4.1", [{"release": "0.4.0", "units": 2, "startup_units": 2}])
    block = _cycle(tmp_path)
    assert block["releases"][-1] == {"release": "0.4.1", "units": 3, "startup_units": 3}
    (failure,) = gen.regressions_import_cycle(block, block)
    assert failure.startswith("release 0.4.1: the biggest import cycle holds 3 units"), failure
    assert "more than 2 at release 0.4.0" in failure, failure


@pytest.mark.parametrize("before", [2, 3], ids=["the same size", "a smaller one"])
def test_a_release_whose_cycle_kept_or_cut_its_size_is_green(tmp_path, before):
    """A release whose cycle holds no more units than the release before passes."""
    _write_tree(tmp_path, _CYCLE_TREE)
    _released(tmp_path, "0.4.1", [{"release": "0.4.0", "units": before, "startup_units": 2}])
    block = _cycle(tmp_path)
    assert block["releases"][-1]["units"] == 2
    assert gen.regressions_import_cycle(block, block) == []


_R39 = {"release": "0.3.9", "units": 276, "startup_units": 73}
_R40 = {"release": "0.4.0", "units": 270, "startup_units": 70}
_R41 = {"release": "0.4.1", "units": 260, "startup_units": 69}


@pytest.mark.parametrize(
    ("records", "base", "release", "said"),
    [
        ([], None, "0.3.9", "holds no release record"),
        ([_R39, _R39], None, "0.3.9", "a release has two records"),
        ([_R39], None, "0.4.0", "the newest record is release 0.3.9, and this tree is 0.4.0"),
        ([{**_R39, "units": 300}, _R40], [_R39], "0.4.0", "was changed or removed"),
        ([_R40], [_R39], "0.4.0", "was changed or removed"),
        ([_R39, _R40, _R41], [_R39], "0.4.1", "more than one release record added"),
    ],
    ids=[
        "no record",
        "two records of one release",
        "the bump recorded no release",
        "a base record raised",
        "a base record removed",
        "two records added",
    ],
)
def test_a_release_record_list_that_breaks_its_rule_is_said(records, base, release, said):
    """What the rail reads on the real tree, each way it can fail: the records against the base's,
    and against the tree's own release."""
    problems = gen.release_record_problems(records, base, release)
    assert len(problems) == 1 and said in problems[0], problems


def test_a_release_record_list_that_keeps_its_rule_is_clean():
    """The base's records kept, and the bump's one record added for this tree's own release."""
    assert gen.release_record_problems([_R39], [_R39], "0.3.9") == []
    assert gen.release_record_problems([_R39, _R40], [_R39], "0.4.0") == []
    assert gen.release_record_problems([_R39], None, "0.3.9") == []


def test_the_startup_cycle_leaves_out_lazy_and_type_only_imports(tmp_path):
    """The startup figure counts only the imports that run when a module loads. A lazy import in
    a function and one under ``if TYPE_CHECKING`` close the full cycle, and not that one."""
    _write_tree(
        tmp_path,
        {
            "__init__.py": "",
            "hub_a.py": "from personalclaw import hub_b\n",
            "hub_b.py": (
                "from typing import TYPE_CHECKING\n"
                "if TYPE_CHECKING:\n    from personalclaw import hub_a\n"
                "def later():\n    from personalclaw import hub_a\n"
            ),
        },
    )
    block = _cycle(tmp_path)
    assert block["_live"]["units"] == 2
    assert block["_live"]["startup_units"] == 0, "one unit on its own is not a cycle"


def test_an_import_under_if_not_type_checking_runs_at_startup(tmp_path):
    """Only a bare ``if TYPE_CHECKING:`` (or ``typing.TYPE_CHECKING``) is type-only. A test that
    merely names it, ``if not TYPE_CHECKING:``, runs its body when the module loads."""
    _write_tree(
        tmp_path,
        {
            "__init__.py": "",
            "hub_a.py": (
                "import typing\n"
                "if typing.TYPE_CHECKING:\n    from personalclaw import hub_c\n"
                "from personalclaw import hub_b\n"
            ),
            "hub_b.py": (
                "from typing import TYPE_CHECKING\n"
                "if not TYPE_CHECKING:\n    from personalclaw import hub_a\n"
            ),
            "hub_c.py": "from personalclaw import hub_a\n",
        },
    )
    block = _cycle(tmp_path)
    assert block["_live"]["units"] == 3
    assert block["_live"]["startup_units"] == 2, "hub_c ties in only through a type-only import"


def _real_counts() -> dict[str, int]:
    """The real per-file line counts, as a mutable copy. Perturbing this copy lets a test drive
    the REAL derivation over a hypothetical tree without writing to ``src/``."""
    return dict(gen.scan(gen.RATCHET_SIZE).rows)


def test_an_ordinary_config_field_addition_to_the_largest_file_stays_green():
    """THE rail that keeps this gate a ratchet instead of an outage.

    Simulates the repo's documented config round-trip on the ceiling HOLDER — where headroom is
    scarcest — by adding six lines in the shape of a real field (a dataclass field, a ``_meta``
    row, a ``load()`` mapping, a ``to_dict()`` line). If the size ratchet cannot absorb that,
    every config field addition in the project reds CI and the gate gets deleted.

    The holder is DERIVED, never named. It used to be asserted equal to ``config/loader.py``,
    and splitting the config sections out moved it: that file went from 5652 to ~4285 and
    handed the ceiling to ``workflows/controller.py``. A hard-coded holder turns any legitimate
    split into a red whose only cheap "fix" is editing this line — the same defect the band's own
    docstring records for a hard-coded 2,600-line probe that fell below the 2800 band. The
    band-member assertion below is what keeps the derivation honest: it must still be a giant.

    What it proves: ORDINARY MAINTENANCE OF AN EXISTING LARGE FILE IS NOT A VIOLATION. The
    companion test below proves the other half — a NEW large file is.
    """
    counts = _real_counts()
    biggest = max(counts, key=lambda rel: counts[rel])
    assert (
        biggest in _committed()[gen.RATCHET_SIZE]["watch_band_members"]
    ), "the largest file is not a band member, so this test no longer exercises a giant"
    counts[biggest] += 6

    failures = gen.regressions_size(_committed()[gen.RATCHET_SIZE], gen.size_block_from(counts))
    assert failures == [], (
        f"a six-line config-field addition to the repo's largest file ({biggest}) REDS the size "
        "ratchet. That is an outage, not a gate: it prices a boolean toggle at a whole-file "
        "split. Re-read the SIZE_CEILING_LINES comment.\n  " + "\n  ".join(failures)
    )
    # And the render is unchanged, so the byte-compare gate does not demand a regeneration
    # either — the other half of "ordinary maintenance is untaxed".
    assert gen.size_block_from(counts) == gen.size_block_from(_real_counts())


def test_a_new_giant_file_reds_by_naming_the_band_population():
    """The other half: a NEW module over the band is exactly the decay this ratchet exists to
    catch, and the failure must name the population going N -> N+1 so the fix is obvious.

    The new file's size is derived from ``SIZE_WATCH_BAND_LINES``, never hard-coded. A literal here
    silently stops testing anything the moment the band moves — which is not hypothetical: it
    happened on the 2500 -> 2800 move, where a hard-coded 2,600-line probe fell BELOW the new band
    and this test went green while asserting nothing.
    """
    counts = _real_counts()
    committed = _committed()[gen.RATCHET_SIZE]
    before = len(committed["watch_band_members"])
    counts["src/personalclaw/brand_new_giant.py"] = gen.SIZE_WATCH_BAND_LINES + 100

    failures = gen.regressions_size(committed, gen.size_block_from(counts))
    assert len(failures) == 1, failures
    assert "watch-band population ROSE" in failures[0]
    assert f"{before} -> {before + 1}" in failures[0], failures[0]
    assert "brand_new_giant.py" in failures[0], failures[0]


def test_a_file_pushed_past_the_ceiling_reds_on_the_ceiling():
    """The absolute backstop: a band member (or anything else) reaching the ceiling is a step
    change, and reds by name with its length."""
    counts = _real_counts()
    biggest = max(counts, key=lambda rel: counts[rel])
    counts[biggest] = gen.SIZE_CEILING_LINES + 1

    failures = gen.regressions_size(_committed()[gen.RATCHET_SIZE], gen.size_block_from(counts))
    assert any(
        biggest in ln and "EXCEEDS the committed per-file ceiling" in ln for ln in failures
    ), failures
    assert any(str(gen.SIZE_CEILING_LINES) in ln for ln in failures), failures


def test_a_split_is_never_a_regression_and_asks_for_a_regeneration():
    """Removing a giant is the outcome the ratchet wants: never a failure, and the stale-high
    check asks for the baseline to be regenerated in that same commit."""
    counts = _real_counts()
    committed = _committed()[gen.RATCHET_SIZE]
    departing = sorted(committed["watch_band_members"])[0]
    counts[departing] = 400  # split into smaller modules

    current_block = gen.size_block_from(counts)
    assert gen.regressions_size(committed, current_block) == []
    stale = gen.stale_high(
        gen.RATCHET_SIZE, {gen.RATCHET_SIZE: committed}, {gen.RATCHET_SIZE: current_block}
    )
    assert any(departing in ln and "left the band" in ln for ln in stale), stale


def test_an_unknown_ratchet_name_is_rejected_rather_than_silently_passing():
    """A typo'd ratchet name must raise, not return an empty (clean) failure list. An
    always-green gate is the worst outcome available here."""
    with pytest.raises(ValueError, match="unknown structural ratchet"):
        gen.ratchet_failures("structural-typo", {}, {})
    with pytest.raises(ValueError, match="unknown structural ratchet"):
        gen.scan("structural-typo")
