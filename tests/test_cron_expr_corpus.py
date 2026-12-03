"""The cron corpus the FRONTEND validator is measured against still matches croniter (#687).

`web/src/pages/schedule/cronExprCorpus.json` carries a `valid` column that is croniter's measured
verdict, and `web/src/pages/schedule/cronExpr.test.ts` asserts the frontend validator is SOUND
against it — every expression it refuses is one croniter refuses too.

That only holds while the column is TRUE. So this module is the other half of the rail: it re-asks
`schedule.validate_cron_expr` — the same function `triggers.tools.invalid_cron_refusal` calls, so
this is literally the server's own answer — for every case in the file. A croniter upgrade that
changes an answer, or a hand-edited verdict, reds HERE, where the fix is to regenerate the corpus,
rather than silently leaving the frontend check disagreeing with the refusal the server will issue.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest
from table_rows import row

from personalclaw.schedule import validate_cron_expr

pytestmark = pytest.mark.quick


CORPUS = Path(__file__).resolve().parents[1] / "web/src/pages/schedule/cronExprCorpus.json"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _cases() -> list[dict]:
    return json.loads(CORPUS.read_text(encoding="utf-8"))["cases"]


def test_the_corpus_ships_with_the_frontend_validator_it_constrains():
    assert CORPUS.exists(), f"{CORPUS} is the shared fixture; cronExpr.test.ts reads it too"
    cases = _cases()
    # Both columns have to be populated or the soundness assertion on the other side is vacuous:
    # an all-invalid corpus proves nothing about false refusals, an all-valid one proves nothing
    # about the check catching anything.
    assert len(cases) >= 40
    assert sum(1 for c in cases if c["valid"]) >= 15
    assert sum(1 for c in cases if not c["valid"]) >= 15


def test_the_runtime_and_lock_keep_the_parser_on_the_measured_major():
    """A plain editable install and CI must resolve the parser major this corpus measured.

    CI installs ``uv.lock`` while the documented local setup installs from
    ``pyproject.toml``. A wide direct requirement lets those two paths select
    different parser grammars even while each install is internally valid.
    """
    with (PROJECT_ROOT / "pyproject.toml").open("rb") as fh:
        project = tomllib.load(fh)
    requirement = next(
        dep for dep in project["project"]["dependencies"] if dep.startswith("croniter")
    )
    assert requirement == "croniter>=2.0,<3"

    with (PROJECT_ROOT / "uv.lock").open("rb") as fh:
        lock = tomllib.load(fh)
    croniter_package = next(package for package in lock["package"] if package["name"] == "croniter")
    assert croniter_package["version"].split(".", 1)[0] == "2"
    personalclaw_package = next(
        package for package in lock["package"] if package["name"] == "personalclaw"
    )
    locked_requirement = next(
        requirement
        for requirement in personalclaw_package["metadata"]["requires-dist"]
        if requirement["name"] == "croniter"
    )
    assert locked_requirement["specifier"] == ">=2.0,<3"


def test_croniter_still_agrees_with_the_recorded_verdict(subtests):
    """One table over the corpus (docs/maintainers/testing.md): each case is a subtest named by
    its expression, and the pinned count fails a case dropped from the file."""
    cases = _cases()
    assert len(cases) == 70, "a case was added to or dropped from the corpus: pin the new count"
    for case in cases:
        with row(subtests, expr=case["expr"]):
            assert validate_cron_expr(case["expr"]) is case["valid"], (
                f"{case['expr']!r} ({case['group']}) — croniter now says "
                f"{validate_cron_expr(case['expr'])}, the corpus records {case['valid']}. "
                "Regenerate cronExprCorpus.json rather than editing the verdict."
            )


def test_the_two_expressions_the_old_token_COUNT_got_wrong_are_both_covered():
    """🔴 THE defect, from both sides.

    The frontend counted five whitespace-separated tokens. `'99 99 * * *'` has five and croniter
    rejects it; `'@daily'` has one and croniter accepts it — so the check flagged a working
    expression and cleared a broken one, and neither answer reached the server, which validated
    the expression nowhere at all.
    """
    assert len("99 99 * * *".split()) == 5
    assert validate_cron_expr("99 99 * * *") is False
    assert len("@daily".split()) == 1
    assert validate_cron_expr("@daily") is True
    recorded = {c["expr"]: c["valid"] for c in _cases()}
    assert recorded["99 99 * * *"] is False
    assert recorded["@daily"] is True
