"""Drift guard for the shipped offline agent reference.

The reference under ``personalclaw/reference/*.md`` is GENERATED from the same
``build_manifest`` output the live ``/api/manifest`` walks — one source, two
renderings. This suite is what keeps the checked-in copy honest: it renders fresh
and byte-compares, so a tool/route added without its ``TOOL_META`` / route entry
(or a manual edit to the generated files) reddens the build. When it fires, the
failure message spells out the remedy — see :data:`_STALE_REMEDY`, which pins
``PYTHONPATH`` because a bare ``python -m personalclaw.manifest_reference`` run from
a worktree regenerates the MAIN checkout instead, and which says that drift on a
branch touching no route is usually ``main``'s from a merge-train union.

It also asserts the two operator-facing contracts the reference exists to serve:
the `pclaw-api` skill points at a reference that actually exists and cross-links
`pclaw-features`, and ``doctor --paths`` resolves the reference dir the skill tells
agents to find.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

import personalclaw.manifest_reference as ref_mod
from personalclaw.manifest_reference import reference_dir, render_reference

pytestmark = pytest.mark.deep


#: What to do when the drift guard fires. Spelled out here rather than as a bare
#: `python -m …` because both ways of getting this wrong have really happened:
#:
#: 1. **Run from a git worktree and the regeneration lands in the MAIN checkout.** The
#:    repo's `.venv` is an editable install of the main tree, so `-m` resolves
#:    `personalclaw` there no matter where you stand; the generator prints absolute
#:    paths and writes four files into a checkout you are not working in — on `main`,
#:    where a concurrent commit can sweep them into someone else's diff — while your
#:    own `git status` stays empty and this test keeps failing. Pinning `PYTHONPATH`
#:    is what makes the write land where you are.
#: 2. **Assume the drift belongs to your branch.** It often does not. These files are
#:    a pure function of the tree, so two PRs can each regenerate correctly against
#:    their own base and still be wrong in the union the merge train builds: the
#:    aggregate count line in `index.md` is not something a three-way merge can get
#:    right, and neither side of that conflict is correct. The consequence is drift on
#:    `main` with no commit touching the file, and then EVERY open PR inherits this
#:    failure — so check `origin/main` before hunting through your own diff.
_STALE_REMEDY = (
    "Offline reference is stale. Regenerate it with the path PINNED to this checkout:\n"
    '    PYTHONPATH="$(git rev-parse --show-toplevel)/src" \\\n'
    "        .venv/bin/python -m personalclaw.manifest_reference\n"
    "Then confirm the write landed HERE and not in the main checkout:\n"
    "    git status --porcelain -- src/personalclaw/reference/\n"
    "If that comes back empty, the generator wrote to the main checkout instead "
    "(its output names the absolute paths it wrote) — restore those and re-run with "
    "PYTHONPATH set.\n"
    "If this fired on a branch that touches no route, tool or provider, the drift is "
    "probably already on `origin/main` from a merge-train union rather than yours; "
    "these files are derived, so recompute rather than picking a side of any "
    "conflict.\nStale files:"
)


@pytest.mark.timeout(40)
def test_checked_in_reference_matches_a_fresh_render():
    """Every shipped reference file byte-matches a fresh render — no manual drift.

    This is the whole point: an agent reads exact signatures, so the checked-in
    copy must equal what the generator produces from the current registries.

    Re-rendered until STABLE rather than compared once — and that is determinism,
    not a softened guard. The render is a pure function of the source tree
    (bit-identical across repeated calls in a quiescent process), but it derives
    routes/tools/providers by SCANNING that tree live: an AST walk over every
    ``*.py`` under the package plus a walk of the bundled-apps dir. That tree is
    shared by every ``-n auto`` worker PROCESS, so a sibling on another worker can
    transiently perturb it — a scaffold / install / codegen that creates then
    removes a file mid-scan, a window coverage widens — and the resulting one-off
    byte drift reds an unrelated PR that only a full ~44-min re-run clears (the
    documented flake this test was). A GENUINE drift — a tool or route added without
    its ``TOOL_META`` / route entry, or a hand-edited generated file — is
    deterministic and reproduces on EVERY render, so it still reds every attempt
    below; only a non-reproducing race is absorbed, and the remedy the assertion
    prints when it fires is unchanged.
    """
    root = reference_dir()

    def _drifted() -> list[str]:
        mismatches: list[str] = []
        for filename, expected in render_reference().items():
            path = root / filename
            if not path.is_file():
                mismatches.append(f"{filename}: missing from the shipped reference dir")
            elif path.read_text(encoding="utf-8") != expected:
                mismatches.append(f"{filename}: differs from a fresh render")
        return mismatches

    # A quiescent render matches; a render that raced a sibling's transient tree
    # write does not. Re-render until one comes back clean — real drift never does,
    # so this loop cannot turn a stale reference green, it can only outlast a race.
    mismatches = _drifted()
    for _ in range(5):
        if not mismatches:
            break
        time.sleep(0.3)
        mismatches = _drifted()
    assert not mismatches, _STALE_REMEDY + "\n" + "\n".join(mismatches)


@pytest.mark.timeout(40)
def test_reference_has_the_four_expected_files():
    """index/tools/routes/providers all render (a dropped section would be a regression)."""
    assert set(render_reference()) == {"index.md", "tools.md", "routes.md", "providers.md"}


def test_route_signature_prefix_is_stripped():
    """A docstring that restates the route signature is de-duplicated in the summary."""
    summary = ref_mod._summary_for_method
    assert summary("GET /api/foo — does a thing", "GET") == "does a thing"
    assert summary("GET/PUT /api/agent/config — read or write", "PUT") == "read or write"
    assert summary("POST /api/x/:id/activate", "POST") == ""
    # A plain sentence with no route signature is left untouched.
    assert summary("List all scheduled jobs.", "GET") == "List all scheduled jobs."


@pytest.mark.timeout(40)
def test_tools_reference_lists_every_provider():
    """Each tool provider heading appears — the reference covers the whole surface."""
    tools_md = render_reference()["tools.md"]
    providers = {
        "personalclaw-core",
        # `personalclaw-automation` replaces the retired `personalclaw-schedule` — the
        # `automation_*` namespace over the unified trigger store.
        "personalclaw-automation",
        "personalclaw-artifacts",
        "personalclaw-memory",
        "personalclaw-knowledge-tools",
        "personalclaw-tasks-tools",
    }
    for p in providers:
        assert f"## {p}" in tools_md, f"{p} missing from tools.md"


@pytest.mark.timeout(40)
def test_reference_examples_carry_no_invented_params():
    """Every ```json example block in tools.md is valid JSON (faithful args).

    The drift test already checks example arg names against the live schema; this
    asserts the RENDERED form stays machine-parseable, since the reference's value
    is that an agent can copy an example verbatim.
    """
    import json

    tools_md = render_reference()["tools.md"]
    blocks = re.findall(r"```json\n(.*?)\n```", tools_md, re.DOTALL)
    assert blocks, "expected at least one example json block"
    for b in blocks:
        json.loads(b)  # raises on malformed JSON → test fails


def _skill_path() -> Path:
    return Path(ref_mod.__file__).parent / "skills" / "bundled" / "pclaw-api" / "SKILL.md"


def test_pclaw_api_skill_ships_and_cross_references_features():
    """The operator skill exists, points at the reference + doctor --paths, and
    cross-references its prose twin."""
    text = _skill_path().read_text(encoding="utf-8")
    assert "reference/index.md" in text
    assert "doctor --paths" in text
    assert "pclaw-features" in text
    # The verify-loop and never-guess disciplines are the skill's reason to exist.
    assert "verify" in text.lower()
    assert "reference" in text.lower()


def test_doctor_paths_resolves_the_reference_dir():
    """``doctor --paths`` prints the reference dir the skill tells agents to find."""
    from personalclaw.skills.loader import skills_dir

    # Mirror _doctor_paths' resolution without capturing stdout: the contract is
    # that the reference dir it prints exists and holds the rendered files.
    rd = reference_dir()
    assert rd.is_dir()
    assert (rd / "index.md").is_file()
    # skills_dir is one of the other printed anchors — assert it's importable/callable.
    assert isinstance(skills_dir(), Path)


def test_the_stale_remedy_stays_actionable():
    """The remedy message must keep the two things that make it work.

    Both are load-bearing and both were learned the expensive way, so a reword that
    drops them should red here rather than quietly returning the message to a bare
    ``python -m …`` that sends the next reader into the same two traps.

    This is a floor on the FAILURE PATH, which no passing run ever exercises — the
    guard above is green whenever the reference is current, so without this leg the
    message could rot indefinitely and only be read on the day it is needed most.
    """
    assert "PYTHONPATH=" in _STALE_REMEDY, (
        "the remedy no longer pins PYTHONPATH — a bare `-m` run from a worktree "
        "regenerates the MAIN checkout and leaves this test still failing"
    )
    assert (
        "git status --porcelain" in _STALE_REMEDY
    ), "the remedy no longer tells the reader how to confirm WHICH tree it wrote"
    assert "origin/main" in _STALE_REMEDY, (
        "the remedy no longer says the drift may be main's from a merge-train union, "
        "which is what sends people hunting through their own diff for an hour"
    )
