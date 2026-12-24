"""A breadth run's job lists as the Actions API gives them, and what a rerun may and may not fill.

The record's tests and the release gate's tests read the same ones:
``tests/test_ci_breadth_evidence.py`` and ``tests/test_ci_release_tag.py``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tools.ci import breadth_evidence

#: A shard of the macOS leg, the collection that waits for the leg, and the union check, which
#: reads the ids of both.
MAC = "macos-26-3.12/3"
PLANNED = "planned-ids-macos/1"
UNION = "shard-union/1"

Job = Mapping[str, Any]
#: How one attempt's jobs ended, by key: a shard it does not name was green, on this attempt or
#: on the one it last ran on.
Attempt = Mapping[str, Job]

#: A field the list leaves out.
UNLISTED = object()
#: How a shard's job ended, where it was not green on a runner. No runner took it:
NO_RUNNER: Job = {"conclusion": "cancelled", "steps": [], "runner_name": "", "runner_id": 0}
SKIPPED: Job = {
    "conclusion": "skipped",
    "steps": [],
    "runner_name": None,
    "runner_id": None,
}
FAILED: Job = {"conclusion": "failure"}
#: Cancelled too, but the list does not say that no runner took it. Each wrote no entry.
ON_A_RUNNER: Job = {**NO_RUNNER, "runner_name": "GitHub Actions 7", "runner_id": 7}
AFTER_A_STEP: Job = {**NO_RUNNER, "steps": [{"name": "Set up job", "conclusion": "success"}]}
NO_RUNNER_ID: Job = {**NO_RUNNER, "runner_id": UNLISTED}

#: An attempt on which no runner took the macOS shard, so the union check was skipped.
UNTAKEN: Attempt = {MAC: NO_RUNNER, UNION: SKIPPED}

#: The runs a rerun makes green, by how each attempt's jobs ended.
FILLED: Mapping[str, tuple[Attempt, ...]] = {
    "untaken once": (UNTAKEN, {}),
    "untaken twice": (UNTAKEN, UNTAKEN, {}),
    "green, then untaken": ({}, UNTAKEN, {}),
    "untaken, green, untaken": (UNTAKEN, {}, UNTAKEN, {}),
    "what waits on the lost shard is untaken next": (
        UNTAKEN,
        {PLANNED: NO_RUNNER, UNION: SKIPPED},
        {},
    ),
}

#: The runs a rerun does not make green: the shard that stays red, and how each attempt's jobs
#: ended.
NOT_FILLED: Mapping[str, tuple[str, tuple[Attempt, ...]]] = {
    "red on the first attempt a runner took it": (MAC, (UNTAKEN, {MAC: FAILED})),
    "untaken, red, green": (MAC, (UNTAKEN, {MAC: FAILED}, {})),
    "untaken, red, untaken, green": (MAC, (UNTAKEN, {MAC: FAILED}, UNTAKEN, {})),
    "red, green": (MAC, ({MAC: FAILED}, {})),
    "red, untaken, green": (MAC, ({MAC: FAILED}, UNTAKEN, {})),
    "green, red, green": (MAC, ({}, {MAC: FAILED}, {})),
    "green, untaken, red, green": (MAC, ({}, UNTAKEN, {MAC: FAILED}, {})),
    "lost on a runner": (MAC, ({MAC: ON_A_RUNNER, UNION: SKIPPED}, {})),
    "green, lost on a runner, green": (MAC, ({}, {MAC: ON_A_RUNNER, UNION: SKIPPED}, {})),
    "lost after a step": (MAC, ({MAC: AFTER_A_STEP, UNION: SKIPPED}, {})),
    "no runner id listed": (MAC, ({MAC: NO_RUNNER_ID, UNION: SKIPPED}, {})),
    "a shard skipped": (MAC, ({MAC: SKIPPED, UNION: SKIPPED}, {})),
    "the union red on a runner": (UNION, ({MAC: NO_RUNNER, UNION: FAILED}, {})),
    "the union skipped with every shard taken": (UNION, ({UNION: SKIPPED}, {})),
    "the union skipped for a leg it does not read": (
        UNION,
        ({"audit/1": NO_RUNNER, UNION: SKIPPED}, {}),
    ),
    "untaken on the newest attempt": (MAC, (UNTAKEN, UNTAKEN)),
    "green, then untaken on the newest attempt": (MAC, ({}, UNTAKEN)),
}


def job_list(run_id: int, attempt: int, ended: Attempt) -> dict[str, Any]:
    """The one page of *attempt*'s jobs: each shard's green on a runner, but as *ended* says."""
    jobs = []
    for key in sorted(breadth_evidence.expected_keys()):
        job = {
            "name": breadth_evidence.job_name(key),
            "run_id": run_id,
            "run_attempt": attempt,
            "status": "completed",
            "conclusion": "success",
            "steps": [{"name": "Set up job", "conclusion": "success"}],
            "runner_name": "GitHub Actions 1",
            "runner_id": 1,
            **ended.get(key, {}),
        }
        jobs.append({field: value for field, value in job.items() if value is not UNLISTED})
    return {"total_count": len(jobs), "jobs": jobs}


#: What is wrong with each list :func:`bad_list` makes.
BAD_LISTS = ("short", "another run's", "another attempt's", "the shard twice")


def bad_list(what: str, run_id: int, attempt: int) -> dict[str, Any]:
    """A list that shows no runner took the macOS shard, but cannot be relied on."""
    whole = job_list(run_id, attempt, UNTAKEN)
    if what == "short":
        return {**whole, "total_count": whole["total_count"] + 1}
    if what == "another run's":
        return job_list(run_id + 1, attempt, UNTAKEN)
    if what == "another attempt's":
        return job_list(run_id, attempt + 1, UNTAKEN)
    name = breadth_evidence.job_name(MAC)
    again = [job for job in whole["jobs"] if job["name"] == name]
    return {"total_count": whole["total_count"] + 1, "jobs": [*whole["jobs"], *again]}
