"""The tier workflows' own steps, run as written (#3915): pr.yml's and merge.yml's read of the
partner head and their plan, merge.yml's tree check and check of the catalogue, the verdict each
run ends with, and the setup action's programs step their stage jobs call. merge.yml's tree check
asks the commit a push replaced, of merge.yml's runs, and anything but a tested push to main is
untested; a tested push plans every_push alone, an untested one the whole tier, and a push plan
the step does not know plans nothing.

Each step's ``run:`` is read out of its workflow and run under ``bash -e``, as GitHub runs a step
with no ``shell:``, with ``gh`` and ``git`` stubbed: ``gh`` lists the changed names as its
``--jq`` prints them, ``git`` hands over main's tools/ci (this checkout's, archived) or main's
``verdict.py`` as one fetched commit's blob, and the planner either answers with a planted text or
is the real one.

What the rows hold. The partner step publishes the apps repository's main as one full object id, and
an answer that is not one (a failed read, an empty one, a ref name, two lines, a short id) publishes
nothing and fails the step. The plan step publishes only the keys, each key's partners and the stage
jobs' matrices, each the planner's own: an answer that is not a plan this workflow can run (no
answer, a planner that fails, keys missing or twice, partners by key missing or for other keys than
the plan's, a stage job the workflow does not run, a stage job's matrix that is not a list of
entries alone, an entry in a container, entries other than the keys) publishes nothing and fails the
step, so the verdict reads an empty plan and a failed job. A main whose tools/ci cannot be fetched
plans nothing either. The planner is main's, run from a folder of its own over this checkout's
catalogue and main's areas file, so a candidate that drops one of main's whole-tier overrides
still plans the whole tier, and a catalogue main refuses plans nothing. Each changed name reaches
it whole, a newline in it included, and a listing the step cannot read, or an enumeration that
fails, plans the whole tier. What the planner writes to stderr goes to the summary, and only its
warnings reach the log. The check step refuses a catalogue main refuses, by main's copy of the
rules and never the candidate's own, is red when main's catalogue is missing, and a run of main
checks nothing. The
verdict step reads main's ``verdict.py``, the plan's keys, the run's records and the partner head
and the partners by key the plan job published: green only with every record, red on a missing
record, an empty plan or a failed job, red on a record of another partner head, on a record of a job
that reads the partner naming none and on one of a job that reads none naming it, and when no
partner head was published, red when main's copy cannot be read, and never green on a malformed
record. It is the results job's last step, held back by nothing but a cancelled run, so the harness
runs it as GitHub does. The programs step is off unless a tier workflow names programs; it refuses
every name outside tmux, shellcheck, dash, ffmpeg and docker before it installs anything, and
installs each one PATH lacks, docker aside, which it only checks for, from apt-get on Linux or brew
on macOS, nothing elsewhere. apt-get retries each fetch and is cut off at 180 s; once a job, one
that times out or fails moves the apt sources off the runner's mirror (any regional host of the
archive, and the security pocket's security.ubuntu.com, to archive.ubuntu.com; any regional ports
host to ports.ubuntu.com), each host whole, with a warning naming every host it left, and tries
again under 300 s, and an install that still fails is an `infrastructure` failure of the step.
"""

from __future__ import annotations

import datetime
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml
from rails_repo import REPO

from tools.ci import catalogue, merge_decision
from tools.ci import plan as planner
from tools.ci import verdict

pytestmark = pytest.mark.deep


_WORKFLOWS = REPO / ".github" / "workflows"
#: Each tier workflow, its tier and the stage jobs it runs.
_TIERS = {
    "pr.yml": ("change", ("test",)),
    "merge.yml": ("merge", ("build", "test", "test-2", "test-3")),
}
_REPO = "o/r"
_HEAD = "a" * 40
#: merge.yml's line its plan and verdict steps read their judge's ref from: on a push to main
#: the commit the push replaced, else nothing, which reads main's tip. pr.yml's is empty.
#: merge.yml's COMPARED: a queue commit's run compares with the commit the queue built it on.
_COMPARED = (
    "${{ github.event_name == 'merge_group' && github.event.merge_group.base_sha || 'main' }}"
)
_JUDGE = (
    "${{ github.event_name == 'push' && github.ref == 'refs/heads/main'"
    " && github.event.before || '' }}"
)
_PARTNER = "c" * 40
_RUN_ID = "4242"


def _workflow(name: str) -> dict:
    return yaml.safe_load((_WORKFLOWS / name).read_text(encoding="utf-8"))


def _step(name: str, job: str, step_id: str) -> dict:
    steps = _workflow(name)["jobs"][job]["steps"]
    return next(s for s in steps if s.get("id") == step_id)


def _verdict_step(name: str) -> dict:
    steps = _workflow(name)["jobs"]["results"]["steps"]
    [step] = [s for s in steps if "--records" in str(s.get("run", ""))]
    return step


def _bash(script: str, tmp: Path, env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    path = tmp / "step.sh"
    path.write_text(script, encoding="utf-8")
    return subprocess.run(
        [shutil.which("bash") or "/bin/bash", "-e", str(path)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )


# ── the harness ──────────────────────────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def judge_tar(tmp_path_factory) -> Path:
    """This checkout's tools/ci as ``git archive`` hands it over, the stand-in for main's."""
    out = tmp_path_factory.mktemp("judge") / "tools-ci.tar"
    listed = subprocess.run(
        ["git", "ls-files", "-z", "tools/ci"], cwd=REPO, capture_output=True, check=True
    ).stdout.decode()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        for rel in filter(None, listed.split("\0")):
            if (REPO / rel).is_file():
                tar.add(REPO / rel, arcname=rel)
    out.write_bytes(buffer.getvalue())
    return out


#: gh: the enumeration's names as its ``--jq`` prints them; every other call (the rails floor's)
#: fails.
_GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB/gh.log"
[ -f "$STUB/gh-down" ] && exit 1
for a in "$@"; do
  case "$a" in
    */compare/*) cat "$STUB/changed"; exit 0 ;;
    */contents/tools/ci/tree_tested.py?ref=*)
      [ -f "$STUB/tree_tested.py" ] || exit 1
      printf '%s\n' "$a" > "$STUB/tree-check.url"; cat "$STUB/tree_tested.py"; exit 0 ;;
  esac
done
exit 1
"""

_GIT = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB/git.log"
case "$1" in
  init|remote) exit 0 ;;
  fetch) [ -f "$STUB/fetch-fails" ] && exit 128; exit 0 ;;
  archive) cat "$STUB/judge.tar"; exit 0 ;;
  show) [ "$2" = FETCH_HEAD:tools/ci/verdict.py ] || exit 128; cat "$STUB/verdict.py"; exit 0 ;;
  ls-remote) [ -f "$STUB/ls-remote" ] || exit 128; cat "$STUB/ls-remote"; exit 0 ;;
esac
exit 1
"""

_PYTHON = """#!/bin/sh
if [ "$1" = "-m" ] && [ "$2" = "tools.ci" ] && [ "$3" = "plan-tier" ]; then
  for a in "$@"; do printf '%s\\n' "$a"; done > "$STUB/tier.argv"
  if [ -f "$STUB/tier" ]; then
    cat "$STUB/tier"
    exit "$(cat "$STUB/tier-rc")"
  fi
fi
if [ "$1" = "-m" ] && [ "$2" = "tools.ci" ] && [ "$3" = "plan" ]; then
  pwd > "$STUB/planner.cwd"
  for a in "$@"; do printf '%s\\n' "$a"; done > "$STUB/planner.argv"
  if [ -f "$STUB/answer" ]; then
    cat "$STUB/answer"
    [ -f "$STUB/err" ] && cat "$STUB/err" >&2
    exit "$(cat "$STUB/rc")"
  fi
fi
exec {python} "$@"
"""


@dataclass
class Ran:
    rc: int
    lines: list[str]
    log: str
    argv: list[str] | None
    cwd: str | None
    runner_temp: Path
    tier_argv: list[str] | None = None

    @property
    def published(self) -> dict[str, str]:
        return dict(line.partition("=")[::2] for line in self.lines)


def _stubs(tmp: Path) -> tuple[Path, Path, Path]:
    stub, bin_, temp = tmp / "stub", tmp / "bin", tmp / "runner"
    for folder in (stub, bin_, temp):
        folder.mkdir(parents=True)
    for name, body in (
        ("gh", _GH),
        ("git", _GIT),
        ("python3", _PYTHON.format(python=sys.executable)),
    ):
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    return stub, bin_, temp


def _run_plan(
    tmp: Path,
    workflow: str,
    judge_tar: Path,
    *,
    answer: str | None = None,
    rc: int = 0,
    err: str = "",
    changed: tuple[str, ...] = ("docs/a.md",),
    listing: str | None = None,
    gh_down: bool = False,
    fetch_fails: bool = False,
    push_plan: str = "",
    judge: str = "",
    checkout: Path = REPO,
    tier: str | None = None,
    tier_rc: int = 0,
    event: str = "workflow_dispatch",
    queue_live: str = "",
) -> Ran:
    """Run ``workflow``'s plan step once, over ``checkout`` (this one by default). ``gh`` lists
    the ``changed`` names as ``--jq '... | @json'`` prints them, or ``listing`` as it is.
    ``answer`` plants the planner's stdout, ``rc`` and ``err``; without one the real planner runs
    from the archived judge. ``tier`` plants ``plan-tier``'s stdout and ``tier_rc``; without one
    the judge's own answers for ``event`` and ``queue_live``, which read nothing unless the
    variable is ``true``."""
    stub, bin_, temp = _stubs(tmp)
    shutil.copy(judge_tar, stub / "judge.tar")
    if tier is not None:
        (stub / "tier").write_text(tier, encoding="utf-8", newline="")
        (stub / "tier-rc").write_text(str(tier_rc))
    if answer is not None:
        (stub / "answer").write_text(answer, encoding="utf-8", newline="")
        (stub / "rc").write_text(str(rc))
        (stub / "err").write_text(err, encoding="utf-8")
    if listing is None:
        listing = "".join(json.dumps(n) + "\n" for n in changed)
    (stub / "changed").write_text(listing, encoding="utf-8", newline="")
    if gh_down:
        (stub / "gh-down").write_text("")
    if fetch_fails:
        (stub / "fetch-fails").write_text("")
    output, summary = tmp / "GITHUB_OUTPUT", tmp / "GITHUB_STEP_SUMMARY"
    output.write_text("")
    summary.write_text("")
    step = _step(workflow, "changes", "plan")
    env = {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "HOME": str(tmp),
        "STUB": str(stub),
        **{k: str(v) for k, v in step["env"].items()},
        "GH_TOKEN": "a-token",
        "HEAD_SHA": _HEAD,
        # What merge.yml's expression gives: "tested" or "full" on a push, else empty.
        "PUSH_PLAN": push_plan,
        # What the tiers' JUDGE gives: the commit a push to main replaced, else empty.
        "JUDGE": judge,
        # What the tiers' COMPARED gives: main, but for a queue commit.
        "COMPARED": "main",
        # What merge.yml's QUEUE_LIVE gives: the repository's MERGE_QUEUE_LIVE, unset here.
        "QUEUE_LIVE": queue_live,
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REF": "refs/heads/feature",
        "GITHUB_REPOSITORY": _REPO,
        "GITHUB_WORKSPACE": str(checkout),
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
        "RUNNER_TEMP": str(temp),
    }
    done = _bash(step["run"], tmp, env, checkout)
    argv, cwd, tier_argv = stub / "planner.argv", stub / "planner.cwd", stub / "tier.argv"
    return Ran(
        rc=done.returncode,
        lines=output.read_text(encoding="utf-8").split("\n")[:-1],
        log=done.stdout + done.stderr,
        argv=argv.read_text().splitlines() if argv.exists() else None,
        cwd=cwd.read_text().strip() if cwd.exists() else None,
        runner_temp=temp,
        tier_argv=tier_argv.read_text().splitlines() if tier_argv.exists() else None,
    )


def _own_plan(tier: str, changed: tuple[str, ...]) -> dict:
    """This checkout's planner over this checkout's catalogue, as the step runs main's."""
    path = REPO / catalogue.CATALOGUE
    cat = catalogue.load(path.read_text(encoding="utf-8"), str(path))
    overrides = planner.read_beside(path, cat)
    grid = planner.matrix(cat, planner.plan(cat, tier, list(changed), overrides=overrides))
    return grid


def _answer(
    grid: dict, jobs: dict[str, list[dict]] | None = None, key_partners: object = "grid"
) -> str:
    """The planner's answer for ``grid``; ``key_partners`` replaces its partners by key, and
    None leaves the line out."""
    split = jobs if jobs is not None else planner.stage_jobs(grid)
    lines = ["full=false", "jobs=[]", "matrix=" + json.dumps({"include": grid["include"]})]
    lines.append("keys=" + json.dumps(grid["keys"]))
    if key_partners is not None:
        by_key = grid["partners"] if key_partners == "grid" else key_partners
        lines.append("key-partners=" + json.dumps(by_key))
    lines += [f"matrix-{name}=" + json.dumps({"include": e}) for name, e in split.items()]
    return "\n".join(lines) + "\n"


def _no_plan(ran: Ran) -> None:
    assert ran.rc != 0, ran.log
    assert ran.lines == [], ran.lines
    assert "::error title=no plan::" in ran.log, ran.log


# ── the wiring the harness relies on ─────────────────────────────────────────────────────────


def _plan_envs(workflow: str) -> tuple[dict[str, str], ...]:
    """The env a tier workflow's plan step may read: the harness's, and for merge.yml, with the
    repository's MERGE_QUEUE_LIVE as well, for main's plan-tier (0.4.0 A4a), until that change
    lands and holds it to its own env (ci.md: a change that alters a contract row lands in two
    merges, the row first)."""
    tier, jobs = _TIERS[workflow]
    push_plan = (
        "${{ github.event_name == 'push' && (needs.tree-check.outputs.tested == 'true'"
        " && 'tested' || 'full') || '' }}"
    )
    want = {
        "GH_TOKEN": "${{ github.token }}",
        "HEAD_SHA": "${{ github.sha }}",
        "TIER": tier,
        "STAGE_JOBS": " ".join(jobs),
        # pr.yml carries no push stage: its plan step is the same text, given no push plan.
        "PUSH_PLAN": push_plan if workflow == "merge.yml" else "",
        "JUDGE": _JUDGE if workflow == "merge.yml" else "",
        # What the changed paths are compared with (0.4.0 A1): main, but for merge.yml's queue
        # commit, the commit the queue built it on.
        "COMPARED": _COMPARED if workflow == "merge.yml" else "main",
    }
    if workflow != "merge.yml":
        return (want,)
    return want, {**want, "QUEUE_LIVE": "${{ vars.MERGE_QUEUE_LIVE }}"}


@pytest.mark.parametrize("workflow", sorted(_TIERS))
def test_the_plan_step_reads_only_the_env_the_harness_gives_it(workflow: str) -> None:
    step = _step(workflow, "changes", "plan")
    assert step.get("env") in _plan_envs(workflow)
    assert step.get("shell") is None and _workflow(workflow).get("defaults") is None
    assert "${{" not in step["run"], "an expression pasted into the shell"


@pytest.mark.parametrize(
    ("workflow", "extra"),
    [
        ("merge.yml", {"QUEUE_LIVE": "${{ vars.OTHER }}"}),
        ("merge.yml", {"QUEUE_LIVE": "true"}),
        ("merge.yml", {"QUEUE_VAR": "${{ vars.MERGE_QUEUE_LIVE }}"}),
        ("pr.yml", {"QUEUE_LIVE": "${{ vars.MERGE_QUEUE_LIVE }}"}),
    ],
    ids=["another-variable", "a-literal", "another-name", "on-pr-yml"],
)
def test_no_other_queue_env_passes(workflow: str, extra: dict[str, str]) -> None:
    """Planted: the queue variable under another name or value, or on pr.yml, is no env the
    plan step may read."""
    step = _step(workflow, "changes", "plan")
    assert {**step["env"], **extra} not in _plan_envs(workflow)


def test_the_flake_rules_changed_paths_step_reads_only_the_two_commits_it_checks() -> None:
    # The step refuses a checkout that is not the pull request's test merge or the entry's queue
    # commit by these two alone (0.4.0 A1): no other value may reach it.
    assert _step("merge.yml", "changes", "changed").get("env") == {
        "PR_HEAD": "${{ github.event.pull_request.head.sha }}",
        "QUEUE_BASE": "${{ github.event.merge_group.base_sha }}",
    }


def test_both_workflows_plan_with_the_same_step() -> None:
    # One step text, its tier and stage jobs in its env: a fix to one is a fix to both.
    assert _step("pr.yml", "changes", "plan")["run"] == _step("merge.yml", "changes", "plan")["run"]
    pr, merge = _verdict_step("pr.yml"), _verdict_step("merge.yml")
    # The same step but for JUDGE, which only merge.yml's push stage sets.
    assert {**pr, "env": {**pr["env"], "JUDGE": ""}} == {
        **merge,
        "env": {**merge["env"], "JUDGE": ""},
    }


# ── which tier a run plans (0.4.0 A4a) ───────────────────────────────────────────────────────


def _planned_tier(ran: Ran) -> str:
    assert ran.argv is not None, ran.log
    return ran.argv[ran.argv.index("plan") + 1]


@pytest.mark.parametrize("answer", ["entry", "merge"])
def test_merge_yml_plans_the_tier_main_s_plan_tier_names(
    tmp_path: Path, judge_tar: Path, answer: str
) -> None:
    ran = _run_plan(
        tmp_path,
        "merge.yml",
        judge_tar,
        tier=f"{answer}\n",
        event="pull_request",
        queue_live="true",
    )
    assert ran.rc == 0, ran.log
    assert _planned_tier(ran) == answer
    assert ran.tier_argv == [
        "-m",
        "tools.ci",
        "plan-tier",
        "--event",
        "pull_request",
        "--queue-var",
        "true",
        "--repo",
        _REPO,
    ]
    assert f"this run plans the {answer} tier" in ran.log


@pytest.mark.parametrize(
    ("tier", "tier_rc"),
    [("queue\n", 0), ("", 0), ("entry\nmerge\n", 0), ("change\n", 0), ("entry\n", 1)],
    ids=["another-tier", "nothing", "two-answers", "the-change-tier", "a-failed-answer"],
)
def test_an_answer_that_is_no_tier_plans_nothing(
    tmp_path: Path, judge_tar: Path, tier: str, tier_rc: int
) -> None:
    ran = _run_plan(
        tmp_path,
        "merge.yml",
        judge_tar,
        tier=tier,
        tier_rc=tier_rc,
        event="pull_request",
        queue_live="true",
    )
    _no_plan(ran)
    assert ran.argv is None, "the planner ran with no tier"


@pytest.mark.parametrize("event", ["merge_group", "push", "pull_request", "workflow_dispatch"])
def test_main_s_own_plan_tier_plans_the_merge_tier_while_the_variable_is_unset(
    tmp_path: Path, judge_tar: Path, event: str
) -> None:
    """The judge's real plan-tier, as every run plans until the queue is live: the variable
    unset reads nothing and answers the merge tier, whatever the event."""
    ran = _run_plan(
        tmp_path, "merge.yml", judge_tar, event=event, push_plan="full" if event == "push" else ""
    )
    assert ran.rc == 0, ran.log
    assert _planned_tier(ran) == "merge"


def test_pr_yml_plans_its_own_tier_and_never_asks_plan_tier(
    tmp_path: Path, judge_tar: Path
) -> None:
    ran = _run_plan(
        tmp_path, "pr.yml", judge_tar, tier="entry\n", event="pull_request", queue_live="true"
    )
    assert ran.rc == 0, ran.log
    assert _planned_tier(ran) == "change" and ran.tier_argv is None


@pytest.mark.parametrize("workflow", sorted(_TIERS))
def test_a_push_to_main_plans_with_the_planner_of_the_commit_it_replaced(
    tmp_path: Path, judge_tar: Path, workflow: str
) -> None:
    """On a push to main, main's tip is the pushed commit, so the planner is fetched at the
    commit the push replaced (JUDGE); any other run fetches main's branch by its full name."""
    for judge, want in ((_BEFORE, _BEFORE), ("", "refs/heads/main")):
        tmp = tmp_path / (judge or "main")
        ran = _run_plan(tmp, workflow, judge_tar, judge=judge)
        assert ran.rc == 0, ran.log
        fetched = [
            line.split()
            for line in (tmp / "stub" / "git.log").read_text().splitlines()
            if line.startswith("fetch ")
        ]
        assert fetched == [["fetch", "--no-tags", "--depth=1", "origin", want]], fetched


@pytest.mark.parametrize("workflow", sorted(_TIERS))
def test_a_push_to_mains_verdict_is_the_commit_it_replaced(tmp_path: Path, workflow: str) -> None:
    """The verdict's copy is fetched at the commit a push to main replaced (JUDGE), and at main,
    by the branch's full name, on any other run, so a commit never judges its own push. It is
    fetched from the repository itself, and nothing reads it from the API."""
    for judge, want in ((_BEFORE, _BEFORE), ("", "refs/heads/main")):
        tmp = tmp_path / (judge or "main")
        records = {k: _record(k) for k in _KEYS}
        ran = _run_verdict(
            tmp, workflow, keys=_KEYS, records=records, needs=_GREEN_NEEDS, judge=judge
        )
        assert ran.rc == 0, ran.log
        git = (tmp / "stub" / "git.log").read_text().splitlines()
        assert git == [
            "init -q --bare",
            f"remote add origin https://github.com/{_REPO}",
            f"fetch -q --no-tags --depth=1 --filter=blob:none origin {want}",
            "show FETCH_HEAD:tools/ci/verdict.py",
        ], git
        gh = (tmp / "stub" / "gh.log").read_text()
        assert "contents/" not in gh, gh


# ── the plan step ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("workflow", "changed"),
    [
        ("pr.yml", ("docs/a.md",)),
        ("pr.yml", ("src/personalclaw/sdk/x.py",)),
        ("merge.yml", ("docs/a.md",)),
        ("merge.yml", ("src/personalclaw/sdk/x.py",)),
        ("merge.yml", ("web/src/main.ts",)),
    ],
)
def test_the_real_planner_publishes_its_keys_and_each_stage_jobs_matrix(
    tmp_path: Path, judge_tar: Path, workflow: str, changed: tuple[str, ...]
) -> None:
    tier, jobs = _TIERS[workflow]
    ran = _run_plan(tmp_path, workflow, judge_tar, changed=changed)
    assert ran.rc == 0, ran.log
    want = _own_plan(tier, changed)
    published = ran.published
    assert json.loads(published.pop("keys")) == want["keys"]
    assert json.loads(published.pop("key-partners")) == want["partners"]
    split = planner.stage_jobs(want)
    assert set(published) == set(split) <= set(jobs), ran.lines
    for name, entries in split.items():
        assert json.loads(published[name]) == {"include": entries}, name
    # The planner is main's, beside this checkout's catalogue, for the workflow's own tier.
    assert ran.cwd is not None
    assert Path(ran.cwd).resolve() == (ran.runner_temp / "judge").resolve()
    assert (ran.argv or [])[:4] == ["-m", "tools.ci", "plan", tier]
    assert {"--outputs", "--matrix"} <= set(ran.argv or [])
    assert "--full" not in (ran.argv or [])


def _second_leg_problems(second: list[str]) -> list[str]:
    """What is wrong with merge.yml's second leg for a web change. The pinned browser run is
    e2e-stateful or e2e-pinned while #3943's rename lands in two merges (#4584 step 4), this rail
    first: one of the two, once, beside the package, the shards and the desktop smoke."""
    pinned = [i for i in second if i in ("e2e-stateful", "e2e-pinned")]
    bad = [] if len(pinned) == 1 else [f"the pinned browser run is {pinned or 'missing'}"]
    if set(second) - set(pinned) != {"package", "e2e-shard", "desktop-smoke"}:
        bad.append(f"the second leg is {sorted(second)}")
    return bad


@pytest.mark.parametrize(
    "second, says",
    [
        (["package", "e2e-shard", "e2e-pinned", "desktop-smoke"], None),
        (["package", "e2e-shard", "e2e-other", "desktop-smoke"], "is missing"),
        (["package", "e2e-shard", "e2e-stateful", "e2e-pinned", "desktop-smoke"], "is ["),
        (["package", "e2e-stateful", "desktop-smoke"], "the second leg is"),
    ],
    ids=["the new name", "a third name", "both names", "a leg gone"],
)
def test_the_second_leg_takes_the_pinned_run_under_either_name_and_only_one(
    second: list[str], says: str | None
) -> None:
    found = _second_leg_problems(second)
    assert (found == []) if says is None else any(says in f for f in found), found


def test_merge_yml_plans_the_e2e_legs_after_the_build_for_a_web_change(
    tmp_path: Path, judge_tar: Path
) -> None:
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, changed=("web/src/main.ts",))
    published = ran.published

    def ids(name: str) -> list[str]:
        return [e["id"] for e in json.loads(published[name])["include"]]

    assert ids("build") == ["web-build"]
    assert _second_leg_problems(ids("test-2")) == []
    assert ids("test-3") == ["e2e", "ui-quality"]
    assert "python-suite" in ids("test") and "web-build" not in ids("test")


@pytest.mark.parametrize(
    ("answer", "rc"),
    [
        pytest.param("", 2, id="exit 2, nothing printed"),
        pytest.param("", 0, id="nothing printed"),
        pytest.param("full=false\njobs=[]\n", 0, id="no keys"),
        pytest.param("full=false\nkeys=[]\n", 0, id="empty keys"),
        pytest.param('keys=["static"]\nkeys=["static"]\n', 0, id="keys twice"),
        pytest.param('keys="static"\n', 0, id="keys not a list"),
        pytest.param("keys=static\n", 0, id="keys not JSON"),
    ],
)
def test_an_answer_that_is_not_a_plan_publishes_nothing_and_fails(
    tmp_path: Path, judge_tar: Path, answer: str, rc: int
) -> None:
    _no_plan(_run_plan(tmp_path, "pr.yml", judge_tar, answer=answer, rc=rc))


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param(('docs/it\'s "quoted".md',), id="quotes in a name"),
        pytest.param(("docs/${{ github.token }}.md",), id="an expression in a name"),
        pytest.param(("docs/two\nlines.md",), id="a newline in a name"),
        pytest.param(("x.md\ndocs/y.md",), id="a newline between two known names"),
        pytest.param(("docs/a\rb.md",), id="a carriage return in a name"),
    ],
)
def test_each_name_reaches_the_planner_whole(
    tmp_path: Path, judge_tar: Path, changed: tuple[str, ...]
) -> None:
    """A name with a newline in it reaches the planner as one name, never as two it would read
    as two known paths: the step publishes the plan of the names as they are."""
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, changed=changed)
    assert ran.rc == 0, ran.log
    assert json.loads(ran.published["keys"]) == _own_plan("merge", changed)["keys"]


@pytest.mark.parametrize(
    "listing",
    ["docs/a.md\n", '"docs/a.md"\n\n', '"docs/a.md"\n["x"]\n', '"docs/a\\u0000b.md"\n'],
    ids=["a bare name", "a blank line", "a line not a string", "a NUL in a name"],
)
def test_a_listing_it_cannot_read_plans_the_whole_tier(tmp_path, judge_tar, listing) -> None:
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, listing=listing)
    assert ran.rc == 0, ran.log
    assert (ran.runner_temp / "changed.txt").read_bytes() == b""
    assert json.loads(ran.published["keys"]) == _own_plan("merge", ())["keys"]


def test_an_enumeration_that_fails_plans_the_whole_tier(tmp_path, judge_tar) -> None:
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, gh_down=True)
    assert ran.rc == 0, ran.log
    assert json.loads(ran.published["keys"]) == _own_plan("merge", ())["keys"]


#: The whole-tier overrides a planted candidate drops, each by the line that opens its
#: ``paths``, with a path under it the step is handed.
_DROPPED_OVERRIDES = {
    "the workflows'": ('paths = [".github/workflows/"]', ".github/workflows/merge.yml"),
    "tools/ci's": ('paths = ["tools/ci/"]', "tools/ci/plan.py"),
    "deploy/docker's": ('paths = [\n  "deploy/docker/",', "deploy/docker/Dockerfile.backend"),
}


def _without_override(text: str, opening: str) -> str:
    """The areas file with the one ``[[override]]`` whose paths open with ``opening`` removed."""
    blocks = text.split("[[override]]\n")
    kept = [b for b in blocks if not b.startswith(opening)]
    assert len(kept) == len(blocks) - 1, f"no override opens with {opening!r}"
    return "[[override]]\n".join(kept)


@pytest.mark.parametrize("dropped", sorted(_DROPPED_OVERRIDES))
def test_a_candidate_that_drops_a_whole_tier_override_still_plans_the_whole_tier(
    tmp_path: Path, judge_tar: Path, dropped: str
) -> None:
    """The planted candidate: this tree's catalogue, and its areas file without one of main's
    whole-tier overrides. Its own files alone plan the path narrowly, so the plant takes effect;
    through the step, main's areas file, which the judge carries, plans the whole tier."""
    opening, path = _DROPPED_OVERRIDES[dropped]
    checkout = tmp_path / "checkout"
    (checkout / "tools" / "ci").mkdir(parents=True)
    for name in (catalogue.CATALOGUE, catalogue.AREAS):
        text = (REPO / name).read_text(encoding="utf-8")
        if name == catalogue.AREAS:
            text = _without_override(text, opening)
        (checkout / name).write_text(text, encoding="utf-8")
    cat = catalogue.read(checkout)
    alone = planner.plan(cat, "merge", [path], overrides=catalogue.read_areas(checkout, cat))
    assert not alone.full, f"the plant took no effect: {path} is whole-tier on its own"
    (tmp_path / "plan").mkdir()
    ran = _run_plan(tmp_path / "plan", "merge.yml", judge_tar, changed=(path,), checkout=checkout)
    assert ran.rc == 0, ran.log
    assert json.loads(ran.published["keys"]) == _own_plan("merge", (path,))["keys"]
    summary = (tmp_path / "plan" / "GITHUB_STEP_SUMMARY").read_text(encoding="utf-8")
    assert "main's tools/ci/areas.toml" in summary, summary


def test_the_planners_warnings_reach_the_log_and_the_rest_the_summary(tmp_path, judge_tar) -> None:
    """What the planner writes to stderr goes to the summary; only its own warnings reach the
    log, so nothing else it prints is read as a workflow command."""
    warning = "::warning title=rails floor not read::TimeoutError: out of time"
    stray = "::error title=planted::not the planner's warning"
    err = '{\n "full": false\n}\n' + warning + "\n" + stray + "\nan ordinary line\n"
    answer = _answer(_own_plan("change", ("docs/a.md",)))
    ran = _run_plan(tmp_path, "pr.yml", judge_tar, answer=answer, err=err)
    assert ran.rc == 0, ran.log
    assert warning in ran.log.splitlines()
    assert stray not in ran.log and "an ordinary line" not in ran.log
    summary = (tmp_path / "GITHUB_STEP_SUMMARY").read_text(encoding="utf-8")
    assert '"full": false' in summary and warning in summary


def test_a_planner_that_fails_after_a_whole_answer_publishes_nothing(
    tmp_path: Path, judge_tar: Path
) -> None:
    answer = _answer(_own_plan("change", ("docs/a.md",)))
    ran = _run_plan(tmp_path, "pr.yml", judge_tar, answer=answer, rc=1)
    _no_plan(ran)


def test_a_planted_plan_is_published_as_the_planner_printed_it(
    tmp_path: Path, judge_tar: Path
) -> None:
    grid = _own_plan("change", ("docs/a.md",))
    ran = _run_plan(tmp_path, "pr.yml", judge_tar, answer=_answer(grid))
    assert ran.rc == 0, ran.log
    assert json.loads(ran.published["test"]) == {"include": grid["include"]}
    assert json.loads(ran.published["keys"]) == grid["keys"]
    assert json.loads(ran.published["key-partners"]) == grid["partners"]


@pytest.mark.parametrize(
    "key_partners",
    [
        pytest.param(None, id="no partners by key"),
        pytest.param("first key left out", id="a key left out"),
        pytest.param("a key beside", id="a key the plan does not hold"),
        pytest.param("not lists", id="partners that are not a list"),
        pytest.param(["static"], id="not an object"),
    ],
)
def test_partners_by_key_that_are_not_the_plans_publish_nothing(
    tmp_path: Path, judge_tar: Path, key_partners: object
) -> None:
    # The verdict holds each record to its key's partners, so the step publishes none it cannot
    # hold every key to.
    grid = _own_plan("change", ("docs/a.md",))
    by_key = dict(grid["partners"])
    if key_partners == "first key left out":
        key_partners = {k: v for k, v in by_key.items() if k != grid["keys"][0]}
    elif key_partners == "a key beside":
        key_partners = {**by_key, "lint": []}
    elif key_partners == "not lists":
        key_partners = {k: "apps-partner" for k in by_key}
    ran = _run_plan(tmp_path, "pr.yml", judge_tar, answer=_answer(grid, key_partners=key_partners))
    _no_plan(ran)
    assert "no plan: the key partners are not each key's list of partner names" in ran.log, ran.log


def test_a_stage_job_the_workflow_does_not_run_publishes_nothing(
    tmp_path: Path, judge_tar: Path
) -> None:
    # pr.yml runs `test` alone: a plan with a build would leave its entries unrun.
    grid = _own_plan("merge", ("web/src/main.ts",))
    _no_plan(_run_plan(tmp_path, "pr.yml", judge_tar, answer=_answer(grid)))


def test_entries_other_than_the_keys_publish_nothing(tmp_path: Path, judge_tar: Path) -> None:
    grid = _own_plan("change", ("docs/a.md",))
    fewer = {"test": grid["include"][1:]}
    _no_plan(_run_plan(tmp_path, "pr.yml", judge_tar, answer=_answer(grid, fewer)))
    more = {"test": [*grid["include"], grid["include"][0]]}
    _no_plan(_run_plan(tmp_path / "more", "pr.yml", judge_tar, answer=_answer(grid, more)))


def test_an_entry_in_a_container_publishes_nothing(tmp_path: Path, judge_tar: Path) -> None:
    grid = _own_plan("change", ("docs/a.md",))
    boxed = [dict(grid["include"][0], container="ubuntu:26.04"), *grid["include"][1:]]
    _no_plan(_run_plan(tmp_path, "pr.yml", judge_tar, answer=_answer(grid, {"test": boxed})))


def test_an_entry_whose_slug_no_artifact_name_can_hold_publishes_nothing(
    tmp_path: Path, judge_tar: Path
) -> None:
    grid = _own_plan("change", ("docs/a.md",))
    bad = [dict(grid["include"][0], slug="a/b"), *grid["include"][1:]]
    _no_plan(_run_plan(tmp_path, "pr.yml", judge_tar, answer=_answer(grid, {"test": bad})))


@pytest.mark.parametrize(
    "shape",
    [
        pytest.param(lambda entries: {"include": entries, "os": ["a", "b"]}, id="a list beside"),
        pytest.param(lambda entries: {"include": []}, id="no entries"),
        pytest.param(lambda entries: entries, id="a list, not a matrix"),
    ],
)
def test_a_stage_job_matrix_that_is_not_its_entries_alone_publishes_nothing(
    tmp_path: Path, judge_tar: Path, shape: Callable[[list[dict]], object]
) -> None:
    # A matrix GitHub would cross with another list runs each entry more than once, and one with
    # no entries runs nothing: the step refuses either before anything is published.
    grid = _own_plan("change", ("docs/a.md",))
    lines = [line for line in _answer(grid).splitlines() if not line.startswith("matrix-test=")]
    lines.append(f"matrix-test={json.dumps(shape(grid['include']))}")
    ran = _run_plan(tmp_path, "pr.yml", judge_tar, answer="\n".join(lines) + "\n")
    _no_plan(ran)
    assert "test: not a matrix of entries" in ran.log, ran.log


def test_a_tested_push_plans_only_the_jobs_every_push_runs(tmp_path, judge_tar) -> None:
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, changed=("src/x.py",), push_plan="tested")
    assert ran.rc == 0, ran.log
    assert "--tested" in (ran.argv or []) and "--full" not in (ran.argv or [])
    path = REPO / catalogue.CATALOGUE
    cat = catalogue.load(path.read_text(encoding="utf-8"), str(path))
    want = planner.plan(cat, "merge", None, overrides=(), tested=True)
    keys = json.loads(ran.published["keys"])
    assert {k.split(" (")[0] for k in keys} == set(want.jobs)
    assert set(catalogue.EVERY_PUSH_JOBS) <= set(want.jobs)


def test_an_untested_push_plans_the_whole_tier(tmp_path, judge_tar) -> None:
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, push_plan="full")
    assert ran.rc == 0, ran.log
    assert "--full" in (ran.argv or []) and "--tested" not in (ran.argv or [])
    path = REPO / catalogue.CATALOGUE
    cat = catalogue.load(path.read_text(encoding="utf-8"), str(path))
    keys = json.loads(ran.published["keys"])
    assert {k.split(" (")[0] for k in keys} == {j.id for j in cat.tier("merge")}


def test_a_push_plan_it_does_not_know_plans_nothing(tmp_path, judge_tar) -> None:
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, push_plan="true")
    _no_plan(ran)
    assert ran.argv is None, "a planner ran on a push plan the step does not know"


# ── merge.yml's tree check ───────────────────────────────────────────────────────────────────


_BEFORE = "b" * 40
#: A stand-in for the previous main commit's tools/ci/tree_tested.py: it records its argv and
#: writes the answer the row plants (or garbage, or nothing).
_TREE_TESTED = """import os, sys
open(os.environ["STUB_ARGV"], "w").write("\\n".join(sys.argv[1:]))
answer = os.environ.get("STUB_ANSWER", "")
if answer == "crash":
    raise SystemExit(3)
with open(os.environ["GITHUB_OUTPUT"], "a") as out:
    out.write(answer + "\\n")
"""


def _run_tree_check(tmp: Path, *, event: str, ref: str, answer: str | None) -> Ran:
    stub, bin_, temp = _stubs(tmp)
    if answer is not None:
        (stub / "tree_tested.py").write_text(_TREE_TESTED, encoding="utf-8")
    output, summary = tmp / "GITHUB_OUTPUT", tmp / "GITHUB_STEP_SUMMARY"
    output.write_text("")
    summary.write_text("")
    steps = _workflow("merge.yml")["jobs"]["tree-check"]["steps"]
    step = next(s for s in steps if s.get("id") == "answer")
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "BEFORE": "${{ github.event.before }}",
    }
    env = {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "HOME": str(tmp),
        "STUB": str(stub),
        "STUB_ARGV": str(stub / "check.argv"),
        "STUB_ANSWER": answer or "",
        "GH_TOKEN": "a-token",
        "BEFORE": _BEFORE,
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REF": ref,
        "GITHUB_REPOSITORY": _REPO,
        "GITHUB_OUTPUT": str(output),
        "GITHUB_STEP_SUMMARY": str(summary),
        "RUNNER_TEMP": str(temp),
    }
    done = _bash(step["run"], tmp, env, tmp)
    argv = stub / "check.argv"
    return Ran(
        rc=done.returncode,
        lines=output.read_text(encoding="utf-8").split("\n")[:-1],
        log=done.stdout + done.stderr + summary.read_text(),
        argv=argv.read_text().splitlines() if argv.exists() else None,
        cwd=(
            (stub / "tree-check.url").read_text().strip()
            if (stub / "tree-check.url").exists()
            else None
        ),
        runner_temp=temp,
    )


def test_a_push_to_main_asks_the_previous_commits_check_about_merge_yml(tmp_path) -> None:
    ran = _run_tree_check(tmp_path, event="push", ref="refs/heads/main", answer="tested=true")
    assert ran.rc == 0, ran.log
    assert ran.lines == ["tested=true"]
    # The check of the commit the push replaced, over merge.yml's own pull_request runs.
    assert ran.cwd is not None and ran.cwd.endswith(f"tree_tested.py?ref={_BEFORE}")
    assert ran.argv == ["--workflow", "merge.yml"]


@pytest.mark.parametrize(
    ("event", "ref", "answer"),
    [
        pytest.param("workflow_dispatch", "refs/heads/main", "tested=true", id="a dispatch"),
        pytest.param("push", "refs/heads/feature", "tested=true", id="a push off main"),
        pytest.param("push", "refs/heads/main", "crash", id="a check that crashes"),
        pytest.param("push", "refs/heads/main", "tested=yes", id="an answer it does not know"),
        pytest.param("push", "refs/heads/main", "", id="no answer"),
        pytest.param("push", "refs/heads/main", None, id="no check at the commit replaced"),
    ],
)
def test_anything_but_a_tested_push_to_main_is_untested(tmp_path, event, ref, answer) -> None:
    ran = _run_tree_check(tmp_path, event=event, ref=ref, answer=answer)
    assert ran.rc == 0, ran.log
    assert ran.lines == ["tested=false"], ran.log


def test_a_main_whose_tools_ci_cannot_be_fetched_plans_nothing(
    tmp_path: Path, judge_tar: Path
) -> None:
    ran = _run_plan(tmp_path, "merge.yml", judge_tar, fetch_fails=True)
    _no_plan(ran)
    assert ran.argv is None, "a planner ran with no main to take it from"


# ── merge.yml's check of the catalogue (#3909) ───────────────────────────────────────────────


#: What a planted candidate appends to its own copy of the rules, one file at a time: a check
#: that passes, or a reference that objects to nothing, whatever the catalogue.
_ACCEPT_ALL = {
    "catalogue_check.py": "\n\ndef main(argv):\n    return 0\n",
    "catalogue.py": "\n\ndef against(candidate, trusted):\n    return []\n",
}


def _run_check(
    tmp: Path,
    judge_tar: Path,
    *,
    candidate: str | None = None,
    ref: str,
    own_rules: str | None = None,
    without: tuple[str, ...] = (),
) -> Ran:
    """Run merge.yml's check step once: main's tools/ci where the plan step leaves it, less the
    files in ``without``; ``candidate`` as this checkout's catalogue. ``own_rules`` names a file
    of ``_ACCEPT_ALL``: the checkout then carries tools/ci too, that file of it planted to accept
    everything."""
    bin_, temp, workspace = tmp / "bin", tmp / "runner", tmp / "workspace"
    for folder in (bin_, temp / "judge", workspace / "tools" / "ci"):
        folder.mkdir(parents=True)
    with tarfile.open(judge_tar) as tar:
        tar.extractall(temp / "judge", filter="data")
    for rel in without:
        (temp / "judge" / rel).unlink()
    if own_rules is not None:
        with tarfile.open(judge_tar) as tar:
            tar.extractall(workspace, filter="data")
        with (workspace / "tools" / "ci" / own_rules).open("a", encoding="utf-8") as planted:
            planted.write(_ACCEPT_ALL[own_rules])
    own = (REPO / catalogue.CATALOGUE).read_text(encoding="utf-8")
    (workspace / catalogue.CATALOGUE).write_text(candidate or own, encoding="utf-8")
    (bin_ / "python3").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    (bin_ / "python3").chmod(0o755)
    env = {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "HOME": str(tmp),
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": ref,
        "GITHUB_WORKSPACE": str(workspace),
        "RUNNER_TEMP": str(temp),
    }
    done = _bash(_step("merge.yml", "changes", "catalogue-check")["run"], tmp, env, workspace)
    return Ran(done.returncode, [], done.stdout + done.stderr, None, None, temp)


def _drop_entry(text: str, job_id: str) -> str:
    head, *entries = text.split("\n[[job]]\n")
    kept = [e for e in entries if not e.startswith(f'id = "{job_id}"\n')]
    assert len(kept) == len(entries) - 1, job_id
    return "\n[[job]]\n".join([head, *kept])


def test_the_check_passes_a_catalogue_main_accepts(tmp_path: Path, judge_tar: Path) -> None:
    ran = _run_check(tmp_path, judge_tar, ref="refs/heads/feature")
    assert ran.rc == 0, ran.log
    assert "catalogue-check: main's catalogue has no objection to this one" in ran.log


def test_the_check_fails_a_catalogue_main_refuses(tmp_path: Path, judge_tar: Path) -> None:
    # A security job main runs, dropped: main's rules refuse it, and the job is red.
    own = (REPO / catalogue.CATALOGUE).read_text(encoding="utf-8")
    ran = _run_check(
        tmp_path, judge_tar, candidate=_drop_entry(own, "security-macos"), ref="refs/heads/x"
    )
    assert ran.rc == 1, ran.log
    assert "::error title=catalogue refused::" in ran.log


def test_a_run_of_main_checks_main_against_itself_no_further(
    tmp_path: Path, judge_tar: Path
) -> None:
    own = (REPO / catalogue.CATALOGUE).read_text(encoding="utf-8")
    ran = _run_check(
        tmp_path, judge_tar, candidate=_drop_entry(own, "security-macos"), ref="refs/heads/main"
    )
    assert ran.rc == 0, ran.log
    assert "the catalogue under test is main's own" in ran.log


@pytest.mark.parametrize("planted", sorted(_ACCEPT_ALL))
def test_a_candidates_own_rules_never_judge_its_catalogue(tmp_path, judge_tar, planted) -> None:
    """The planted candidate drops a security job main runs and edits its own copy of the rules to
    accept any catalogue. Run from its checkout, that copy passes it; the step runs main's copy,
    so the job is red all the same."""
    own = (REPO / catalogue.CATALOGUE).read_text(encoding="utf-8")
    ran = _run_check(
        tmp_path,
        judge_tar,
        candidate=_drop_entry(own, "security-macos"),
        ref="refs/pull/7/merge",
        own_rules=planted,
    )
    assert ran.rc == 1, ran.log
    assert "security-macos: main's catalogue has this security job" in ran.log, ran.log
    workspace, judge = tmp_path / "workspace", tmp_path / "runner" / "judge"
    theirs = subprocess.run(
        [sys.executable, "-m", "tools.ci", "catalogue-check"]
        + ["--catalogue", str(workspace / catalogue.CATALOGUE)]
        + ["--against", str(judge / catalogue.CATALOGUE)],
        cwd=workspace,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert theirs.returncode == 0, "the plant took no effect: " + theirs.stdout + theirs.stderr


def test_a_main_without_its_catalogue_is_red(tmp_path: Path, judge_tar: Path) -> None:
    ran = _run_check(tmp_path, judge_tar, ref="refs/heads/feature", without=(catalogue.CATALOGUE,))
    assert ran.rc == 1, ran.log
    assert "::error title=catalogue refused::" in ran.log


def test_the_real_planner_plans_nothing_for_a_catalogue_main_refuses(
    tmp_path: Path, judge_tar: Path
) -> None:
    """The planted candidate drops a security job main runs. Its own files alone plan a docs path
    narrowly; through the step, main's planner reads the catalogue against main's and refuses it,
    so nothing is planned and the verdict is red."""
    checkout = tmp_path / "checkout"
    (checkout / "tools" / "ci").mkdir(parents=True)
    own = (REPO / catalogue.CATALOGUE).read_text(encoding="utf-8")
    (checkout / catalogue.CATALOGUE).write_text(
        _drop_entry(own, "security-macos"), encoding="utf-8"
    )
    shutil.copy(REPO / catalogue.AREAS, checkout / catalogue.AREAS)
    cat = catalogue.read(checkout)
    alone = planner.plan(
        cat, "merge", ["docs/guides/x.md"], overrides=catalogue.read_areas(checkout, cat)
    )
    assert not alone.full, "the plant took no effect: the path is whole-tier on its own"
    (tmp_path / "plan").mkdir()
    ran = _run_plan(
        tmp_path / "plan", "merge.yml", judge_tar, changed=("docs/guides/x.md",), checkout=checkout
    )
    _no_plan(ran)
    summary = (tmp_path / "plan" / "GITHUB_STEP_SUMMARY").read_text(encoding="utf-8")
    assert "security-macos: main's catalogue has this security job" in summary, summary


def test_the_check_is_the_last_step_of_the_job_the_merge_decision_requires() -> None:
    steps = _workflow("merge.yml")["jobs"][merge_decision.CATALOGUE_CHECK]["steps"]
    ids = [s.get("id") for s in steps]
    assert ids[-1] == "catalogue-check" and ids.index("plan") < ids.index("catalogue-check")


# ── the partner step ─────────────────────────────────────────────────────────────────────────

_APPS_MAIN = "https://github.com/PersonalClaw/PersonalClawApps refs/heads/main"


def _run_partners(tmp: Path, workflow: str, listed: str | None) -> Ran:
    """Run ``workflow``'s partner step once, ``git ls-remote`` answering ``listed`` (or failing,
    for None)."""
    stub, bin_, temp = _stubs(tmp)
    if listed is not None:
        (stub / "ls-remote").write_text(listed, encoding="utf-8", newline="")
    output = tmp / "GITHUB_OUTPUT"
    output.write_text("")
    step = _step(workflow, "changes", "partners")
    env = {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "HOME": str(tmp),
        "STUB": str(stub),
        "GITHUB_OUTPUT": str(output),
        "RUNNER_TEMP": str(temp),
    }
    done = _bash(step["run"], tmp, env, tmp)
    git_log = stub / "git.log"
    return Ran(
        rc=done.returncode,
        lines=output.read_text(encoding="utf-8").split("\n")[:-1],
        log=done.stdout + done.stderr + (git_log.read_text() if git_log.exists() else ""),
        argv=None,
        cwd=None,
        runner_temp=temp,
    )


def test_both_workflows_read_the_partner_head_with_the_same_step_and_no_env() -> None:
    step = _step("pr.yml", "changes", "partners")
    assert step == _step("merge.yml", "changes", "partners")
    assert "env" not in step and "${{" not in step["run"] and "with" not in step


@pytest.mark.parametrize("workflow", sorted(_TIERS))
def test_the_partner_step_publishes_the_apps_repositorys_main(tmp_path, workflow) -> None:
    ran = _run_partners(tmp_path, workflow, f"{_PARTNER}\trefs/heads/main\n")
    assert ran.rc == 0, ran.log
    assert ran.lines == [f"apps-partner={_PARTNER}"]
    assert f"ls-remote {_APPS_MAIN}" in ran.log


@pytest.mark.parametrize(
    "listed",
    [
        pytest.param(None, id="a read that fails"),
        pytest.param("", id="no ref listed"),
        pytest.param("main\trefs/heads/main\n", id="a ref name"),
        pytest.param(f"{_PARTNER}\trefs/heads/main\n{_HEAD}\trefs/heads/main\n", id="two lines"),
        pytest.param(f"{_PARTNER[:12]}\trefs/heads/main\n", id="a short id"),
        pytest.param(f"{_PARTNER.upper()}\trefs/heads/main\n", id="an id in capitals"),
    ],
)
def test_a_head_that_is_not_one_object_id_publishes_nothing(tmp_path, listed) -> None:
    ran = _run_partners(tmp_path, "merge.yml", listed)
    assert ran.rc != 0, ran.log
    assert ran.lines == []
    assert "::error title=no partner::" in ran.log, ran.log


# ── the verdict step ─────────────────────────────────────────────────────────────────────────


def _record(
    key: str,
    *,
    result: str = "success",
    head: str = _HEAD,
    attempt: int = 1,
    partners: dict[str, str] | None = None,
) -> str:
    return verdict.job_record(
        key=key,
        result=result,
        identity=verdict.Identity(head, partners or {}),
        steps=[(["true"], 0, 0.1)],
        attempt=attempt,
        run_id=int(_RUN_ID),
    )


def _needs(**results: str) -> str:
    return json.dumps({job: {"result": r, "outputs": {}} for job, r in results.items()})


def _run_verdict(
    tmp: Path,
    workflow: str,
    *,
    keys: list[str] | None,
    records: dict[str, str],
    needs: str,
    gh_down: bool = False,
    fetch_fails: bool = False,
    attempt: str = "1",
    plant: Callable[[Path], None] | None = None,
    partner: str = _PARTNER,
    key_partners: object = "none read",
    judge: str = "",
) -> Ran:
    stub, bin_, temp = _stubs(tmp)
    (stub / "verdict.py").write_bytes((REPO / "tools" / "ci" / "verdict.py").read_bytes())
    if gh_down:
        (stub / "gh-down").write_text("")
    if fetch_fails:
        (stub / "fetch-fails").write_text("")
    folder = temp / "records"
    folder.mkdir(parents=True)
    for key, text in records.items():
        artifact = folder / verdict.record_artifact(key, run_id=int(_RUN_ID), attempt=1)
        artifact.mkdir(parents=True)
        (artifact / f"{verdict.record_slug(key)}.json").write_text(text, encoding="utf-8")
    if plant is not None:
        plant(folder)
    summary = tmp / "GITHUB_STEP_SUMMARY"
    summary.write_text("")
    step = _verdict_step(workflow)
    env = {
        "PATH": f"{bin_}:/usr/bin:/bin",
        "HOME": str(tmp),
        "STUB": str(stub),
        "GH_TOKEN": "a-token",
        "NEEDS": needs,
        "KEYS": json.dumps(keys) if keys is not None else "",
        "KEY_PARTNERS": _by_key(keys, key_partners),
        "APPS_PARTNER": partner,
        "HEAD_SHA": _HEAD,
        "JUDGE": judge,
        "GITHUB_REPOSITORY": _REPO,
        "GITHUB_RUN_ID": _RUN_ID,
        "GITHUB_RUN_ATTEMPT": attempt,
        "GITHUB_STEP_SUMMARY": str(summary),
        "RUNNER_TEMP": str(temp),
    }
    done = _bash(step["run"], tmp, env, tmp)
    log = done.stdout + done.stderr + summary.read_text()
    return Ran(done.returncode, [], log, None, None, temp)


def _by_key(keys: list[str] | None, key_partners: object) -> str:
    """``KEY_PARTNERS`` as the plan job publishes it: by default every key reads no partner,
    and with no plan nothing is published."""
    if key_partners == "none read":
        return json.dumps({k: [] for k in keys}) if keys is not None else ""
    return key_partners if isinstance(key_partners, str) else json.dumps(key_partners)


_KEYS = ["static", "rails (1/2)", "rails (2/2)"]
_GREEN_NEEDS = _needs(changes="success", test="success")
#: A merge run whose apps-contract reads the apps checkout and whose other entries read none.
_PARTNER_KEYS = {"static": [], "apps-contract": ["apps-partner"], "rails (1/2)": []}


@pytest.mark.parametrize("workflow", sorted(_TIERS))
def test_the_verdict_step_reads_the_env_the_harness_gives_it(workflow: str) -> None:
    step = _verdict_step(workflow)
    assert step.get("env") == {
        "GH_TOKEN": "${{ github.token }}",
        "NEEDS": "${{ toJSON(needs) }}",
        "KEYS": "${{ needs.changes.outputs.keys }}",
        "KEY_PARTNERS": "${{ needs.changes.outputs.key-partners }}",
        "APPS_PARTNER": "${{ needs.changes.outputs.apps-partner }}",
        "HEAD_SHA": "${{ github.sha }}",
        # pr.yml has no push stage, so it leaves JUDGE empty, as it does PUSH_PLAN.
        "JUDGE": _JUDGE if workflow == "merge.yml" else "",
    }
    assert "${{" not in step["run"]
    # The harness runs the step as if its condition held: it is `!cancelled()` alone, so a run
    # whose `changes` published no plan is still judged, red, and nothing after it runs.
    assert step.get("if") == "${{ !cancelled() }}" and "continue-on-error" not in step
    assert _workflow(workflow)["jobs"]["results"]["steps"][-1] == step


@pytest.mark.parametrize("workflow", sorted(_TIERS))
def test_every_planned_record_green_is_green(tmp_path: Path, workflow: str) -> None:
    ran = _run_verdict(
        tmp_path, workflow, keys=_KEYS, records={k: _record(k) for k in _KEYS}, needs=_GREEN_NEEDS
    )
    assert ran.rc == 0, ran.log
    assert "Verdict: green" in ran.log


def test_a_planned_entry_with_no_record_is_red(tmp_path: Path) -> None:
    records = {k: _record(k) for k in _KEYS[:-1]}
    ran = _run_verdict(tmp_path, "merge.yml", keys=_KEYS, records=records, needs=_GREEN_NEEDS)
    assert ran.rc == 1, ran.log
    assert "`rails (2/2)`: missing" in ran.log


def test_a_red_record_is_red(tmp_path: Path) -> None:
    records = {k: _record(k, result="failure" if k == "static" else "success") for k in _KEYS}
    ran = _run_verdict(tmp_path, "merge.yml", keys=_KEYS, records=records, needs=_GREEN_NEEDS)
    assert ran.rc == 1 and "`static`: failure" in ran.log, ran.log


def test_a_record_of_another_head_is_red(tmp_path: Path) -> None:
    records = {k: _record(k, head="b" * 40 if k == "static" else _HEAD) for k in _KEYS}
    ran = _run_verdict(tmp_path, "merge.yml", keys=_KEYS, records=records, needs=_GREEN_NEEDS)
    assert ran.rc == 1 and "`static`: stale head" in ran.log, ran.log


def test_a_failed_job_of_the_run_is_red_beside_green_records(tmp_path: Path) -> None:
    # The catalogue check failing `changes` after it published a plan: the records are all
    # green, and the run is still red.
    needs = _needs(changes="failure", test="success")
    ran = _run_verdict(
        tmp_path, "merge.yml", keys=_KEYS, records={k: _record(k) for k in _KEYS}, needs=needs
    )
    assert ran.rc == 1 and "`changes`: unplanned failure" in ran.log, ran.log


def test_no_plan_is_an_empty_plan_and_red(tmp_path: Path) -> None:
    needs = _needs(changes="failure", test="skipped")
    ran = _run_verdict(tmp_path, "merge.yml", keys=None, records={}, needs=needs)
    assert ran.rc == 1 and "empty plan" in ran.log, ran.log


def _partner_run(tmp: Path, **changed: dict[str, str]) -> Ran:
    """The merge run of :data:`_PARTNER_KEYS`, each record naming its job's partners, with
    ``changed``'s keys (``apps_contract`` for apps-contract) naming others."""
    named = {"static": {}, "apps-contract": {"apps-partner": _PARTNER}, "rails (1/2)": {}}
    named.update({k.replace("_", "-"): v for k, v in changed.items()})
    records = {k: _record(k, partners=v) for k, v in named.items()}
    keys = list(_PARTNER_KEYS)
    return _run_verdict(
        tmp, "merge.yml", keys=keys, records=records, needs=_GREEN_NEEDS, key_partners=_PARTNER_KEYS
    )


def test_a_record_of_the_runs_partner_head_is_green_beside_records_naming_none(tmp_path) -> None:
    # apps-contract's record names the apps checkout; every other entry's names none.
    ran = _partner_run(tmp_path)
    assert ran.rc == 0, ran.log


def test_a_record_of_another_partner_head_is_red(tmp_path: Path) -> None:
    ran = _partner_run(tmp_path, apps_contract={"apps-partner": "d" * 40})
    assert ran.rc == 1 and "`apps-contract`: stale partner" in ran.log, ran.log


def test_a_partner_reading_record_naming_no_partner_is_red(tmp_path: Path) -> None:
    ran = _partner_run(tmp_path, apps_contract={})
    assert ran.rc == 1, ran.log
    assert "`apps-contract`: stale partner (names no apps-partner, which its job reads)" in ran.log


def test_a_record_of_a_job_that_reads_no_partner_naming_one_is_red(tmp_path: Path) -> None:
    ran = _partner_run(tmp_path, static={"apps-partner": _PARTNER})
    assert ran.rc == 1 and "`static`: stale partner" in ran.log, ran.log
    assert "which its job does not read" in ran.log


def test_partners_by_key_the_verdict_cannot_hold_the_plan_to_are_refused(tmp_path: Path) -> None:
    # The plan job's checks keep this from being published; the verdict refuses it as well.
    keys = list(_PARTNER_KEYS)
    records = {k: _record(k) for k in keys}
    ran = _run_verdict(
        tmp_path, "merge.yml", keys=keys, records=records, needs=_GREEN_NEEDS, key_partners={}
    )
    assert ran.rc == 2 and "name no partners for" in ran.log, ran.log


def test_no_published_partner_head_is_never_green(tmp_path: Path) -> None:
    # The plan job failed before it published one: the verdict cannot name the candidate.
    ran = _run_verdict(
        tmp_path,
        "merge.yml",
        keys=_KEYS,
        records={k: _record(k) for k in _KEYS},
        needs=_GREEN_NEEDS,
        partner="",
    )
    assert ran.rc != 0, ran.log


def test_a_record_of_a_later_attempt_than_the_runs_is_refused(tmp_path: Path) -> None:
    records = {k: _record(k, attempt=2 if k == "static" else 1) for k in _KEYS}
    ran = _run_verdict(tmp_path, "merge.yml", keys=_KEYS, records=records, needs=_GREEN_NEEDS)
    assert ran.rc == 2, ran.log


def test_a_verdict_py_that_cannot_be_fetched_is_red(tmp_path: Path) -> None:
    ran = _run_verdict(
        tmp_path,
        "merge.yml",
        keys=_KEYS,
        records={k: _record(k) for k in _KEYS},
        needs=_GREEN_NEEDS,
        fetch_fails=True,
    )
    assert ran.rc == 1 and "::error title=no verdict::" in ran.log, ran.log


@pytest.mark.parametrize("workflow", sorted(_TIERS))
def test_an_api_that_refuses_every_read_still_judges_the_run(tmp_path: Path, workflow: str) -> None:
    """Main's verdict.py is fetched with git, so the API's refusals (its per-repository budget
    spent) cost only the jobs lists, each a warning, and the run is still judged."""
    ran = _run_verdict(
        tmp_path,
        workflow,
        keys=_KEYS,
        records={k: _record(k) for k in _KEYS},
        needs=_GREEN_NEEDS,
        gh_down=True,
    )
    assert ran.rc == 0, ran.log
    assert "::error title=no verdict::" not in ran.log, ran.log
    assert "::warning title=no attempt 1 jobs::" in ran.log, ran.log


def _write_record(folder: Path, name: str, file: str, text: str) -> None:
    (folder / name).mkdir(exist_ok=True)
    (folder / name / file).write_text(text, encoding="utf-8")


_STATIC = verdict.record_artifact("static", run_id=int(_RUN_ID), attempt=1)


@pytest.mark.parametrize(
    "plant",
    [
        pytest.param(lambda f: _write_record(f, _STATIC, "static.json", ""), id="an empty file"),
        pytest.param(lambda f: _write_record(f, _STATIC, "static.json", "{"), id="not JSON"),
        pytest.param(lambda f: _write_record(f, _STATIC, "static.json", "[]"), id="not an object"),
        pytest.param(
            lambda f: _write_record(f, _STATIC, "static.json", '{"key": "static"}'),
            id="fields missing",
        ),
        pytest.param(
            lambda f: _write_record(f, _STATIC, "static.json", _record("rails (1/2)")),
            id="another key's record under static's name",
        ),
        pytest.param(
            lambda f: _write_record(f, _STATIC, "extra.json", _record("static")),
            id="two files in one artifact",
        ),
        pytest.param(lambda f: (f / _STATIC / "static.json").unlink(), id="an empty artifact"),
        pytest.param(
            lambda f: (f / "stray.json").write_text(_record("static")), id="a file beside them"
        ),
    ],
)
def test_a_malformed_record_is_never_green(tmp_path: Path, plant: Callable[[Path], None]) -> None:
    # Every planned record is there and green, then one is spoiled: the reading stops (exit 2)
    # or reads red, and never green.
    ran = _run_verdict(
        tmp_path,
        "merge.yml",
        keys=_KEYS,
        records={k: _record(k) for k in _KEYS},
        needs=_GREEN_NEEDS,
        plant=plant,
    )
    assert ran.rc in (1, 2) and "Verdict: green" not in ran.log, ran.log


# ── the setup action's programs step ─────────────────────────────────────────────────────────

_SETUP = REPO / ".github" / "actions" / "setup" / "action.yml"

#: Each installer logs its argv and, on an install, puts the program on PATH; `sudo` runs its
#: argv. Only shell builtins and absolute paths, since PATH is the stub folder alone.
_INSTALLER = """#!/bin/sh
printf '%s\\n' "${0##*/} $*" >> "$STUB/installs"
[ -f "$STUB/install-fails" ] && exit 100
case "$*" in *install*) for name; do :; done
  [ -f "$STUB/install-puts-nothing" ] && exit 0
  printf '#!/bin/sh\\n' > "$BIN/$name"; /bin/chmod +x "$BIN/$name" ;;
esac
exit 0
"""


#: `timeout` as the runner has it, logging its bound and command. The calls numbered in
#: "$STUB/hang-at" hang: each is cut off at its bound (exit 124), as the runner's mirror hung.
_TIMEOUT = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB/timeouts"
n=1
[ -f "$STUB/calls" ] && read -r n < "$STUB/calls" && n=$((n + 1))
printf '%s\\n' "$n" > "$STUB/calls"
shift
if [ -f "$STUB/hang-at" ]; then
  read -r at < "$STUB/hang-at"
  case " $at " in *" $n "*) exit 124 ;; esac
fi
exec "$@"
"""

#: The x64 runner's apt sources as GitHub's image writes them: each ubuntu.sources stanza reads its
#: hosts from apt-mirrors.txt, the runner's own mirror first, and sources.list holds only 24.04's
#: comment.
_SOURCES = {
    "sources.list.d/ubuntu.sources": (
        "Types: deb\nURIs: mirror+file:/etc/apt/apt-mirrors.txt\n"
        "Suites: noble noble-updates noble-backports\nComponents: main universe\n\n"
        "Types: deb\nURIs: mirror+file:/etc/apt/apt-mirrors.txt\n"
        "Suites: noble-security\nComponents: main universe\n"
    ),
    "sources.list": "# Ubuntu sources have moved to /etc/apt/sources.list.d/ubuntu.sources\n",
    "apt-mirrors.txt": (
        "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
        "http://archive.ubuntu.com/ubuntu/\tpriority:2\n"
    ),
}

#: Ubuntu's own layout, the hosts in the sources themselves, as 24.04 writes ubuntu.sources and as
#: an older image's sources.list does.
_STOCK_SOURCES = {
    "sources.list.d/ubuntu.sources": (
        "Types: deb\nURIs: http://azure.archive.ubuntu.com/ubuntu/\nSuites: noble noble-updates\n"
        "Components: main universe\n"
    ),
    "sources.list": "deb http://azure.archive.ubuntu.com/ubuntu/ noble main universe\n",
}

#: The arm runner's apt sources: the ports mirror, under a comment that names another host first.
_PORTS_SOURCES = {
    "sources.list.d/ubuntu.sources": (
        "## See http://help.ubuntu.com/community/UpgradeNotes for how to upgrade\n"
        "Types: deb\nURIs: http://azure.ports.ubuntu.com/ubuntu-ports/\n"
        "Suites: noble noble-updates\nComponents: main universe\n"
    ),
}


def _setup_action() -> dict:
    return yaml.safe_load(_SETUP.read_text(encoding="utf-8"))


def _programs_step() -> dict:
    steps = _setup_action()["runs"]["steps"]
    [step] = [s for s in steps if "PROGRAMS" in (s.get("env") or {})]
    return step


def _run_programs(
    tmp: Path,
    programs: str,
    *,
    runner_os: str = "Linux",
    present: tuple[str, ...] = (),
    install_fails: bool = False,
    install_puts_nothing: bool = False,
    hang_at: tuple[int, ...] = (),
    with_timeout: bool = True,
    sources: dict[str, str] = _SOURCES,
) -> tuple[int, list[str], str]:
    """Run the action's programs step as written, under the `shell: bash` GitHub runs it with,
    with PATH the stub folder alone. The working folder holds a file named for each listed
    program, so a name read as a pattern would match one."""
    stub, bin_, cwd = tmp / "stub", tmp / "bin", tmp / "cwd"
    for folder in (stub, bin_, cwd):
        folder.mkdir(parents=True)
    for name in ("apt-get", "brew", "dpkg"):
        (bin_ / name).write_text(_INSTALLER)
        (bin_ / name).chmod(0o755)
    if with_timeout:
        (bin_ / "timeout").write_text(_TIMEOUT)
        (bin_ / "timeout").chmod(0o755)
    tee = shutil.which("tee") or "/usr/bin/tee"
    (bin_ / "tee").symlink_to(tee)
    apt = tmp / "etc" / "apt"
    for rel, text in sources.items():
        (apt / rel).parent.mkdir(parents=True, exist_ok=True)
        (apt / rel).write_text(text)
    (bin_ / "sudo").write_text('#!/bin/sh\nexec "$@"\n')
    (bin_ / "sudo").chmod(0o755)
    for name in present:
        (bin_ / name).write_text("#!/bin/sh\n")
        (bin_ / name).chmod(0o755)
    for name in planner.SETUP_PROGRAMS:
        (cwd / name).write_text("")
    if install_fails:
        (stub / "install-fails").write_text("")
    if install_puts_nothing:
        (stub / "install-puts-nothing").write_text("")
    if hang_at:
        (stub / "hang-at").write_text(" ".join(map(str, hang_at)) + "\n")
    step = _programs_step()
    script = tmp / "step.sh"
    # The step's sources, read and rewritten in this run's own folder rather than the machine's.
    script.write_text(step["run"].replace("/etc/apt/", f"{apt}/"), encoding="utf-8")
    env = {
        "PATH": str(bin_),
        "HOME": str(tmp),
        "STUB": str(stub),
        "BIN": str(bin_),
        "PROGRAMS": programs,
        "RUNNER_OS": runner_os,
    }
    bash = shutil.which("bash") or "/bin/bash"
    done = subprocess.run(
        [bash, "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    log = stub / "installs"
    installs = log.read_text().splitlines() if log.exists() else []
    return done.returncode, installs, done.stdout + done.stderr


def test_the_programs_step_is_off_by_default_so_no_other_call_changes() -> None:
    action = _setup_action()
    assert action["inputs"]["programs"]["default"] == ""
    step = _programs_step()
    assert step["if"] == "inputs.programs != ''"
    assert step["shell"] == "bash"
    assert step["env"] == {"PROGRAMS": "${{ inputs.programs }}"}
    assert "${{" not in step["run"], "an expression pasted into the shell"
    # Only the tier workflows' stage jobs name programs, and breadth.yml's legs tmux alone; every
    # other call leaves the default.
    for path in sorted(_WORKFLOWS.glob("*.yml")):
        for job_id, job in (yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]).items():
            for s in job.get("steps") or []:
                if s.get("uses") != "./.github/actions/setup":
                    continue
                given = (s.get("with") or {}).get("programs")
                if path.name in _TIERS:
                    assert given == "${{ join(matrix.programs, ' ') }}", (path.name, job_id)
                elif path.name == "breadth.yml":
                    assert given in (None, "tmux"), (path.name, job_id)
                else:
                    assert given is None, (path.name, job_id)


#: breadth.yml's legs that run the real-daemon tmux tests.
_BREADTH_TMUX_LEGS = ("ubuntu", "macos", "arm", "canary", "random-order")


def _jobs(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["jobs"]


def test_breadth_s_tmux_legs_install_it_through_the_setup_action() -> None:
    """A leg of the release's breadth installs tmux the way a tier job does, so a hung runner
    mirror is left within minutes rather than sat in until the job's timeout."""
    action = "./.github/actions/setup"
    calls = {
        job_id: [s.get("with") for s in job.get("steps") or [] if s.get("uses") == action]
        for job_id, job in _jobs(_WORKFLOWS / "breadth.yml").items()
    }
    assert {j: c for j, c in calls.items() if c} == {
        leg: [{"programs": "tmux"}] for leg in _BREADTH_TMUX_LEGS
    }


def test_no_job_installs_from_the_runner_s_mirror_but_through_the_setup_action() -> None:
    """Only the setup action leaves a hung runner mirror. A job in a container reads the image's
    own sources, not the runner's, so its apt-get is its own."""
    raw = [
        f"{path.name} job {job_id}: {s.get('name') or s['run'].splitlines()[0]}"
        for path in sorted(_WORKFLOWS.glob("*.yml"))
        for job_id, job in _jobs(path).items()
        if "container" not in job
        for s in job.get("steps") or []
        if "apt-get" in str(s.get("run", ""))
    ]
    assert raw == []


#: The programs the setup action installs when the path lacks one; docker it only checks for.
_INSTALLED = [p for p in planner.SETUP_PROGRAMS if p != "docker"]

#: apt-get as the step runs it: each fetch retried, so one flaky mirror read is not a red.
_APT = "apt-get -o Acquire::Retries=3"


@pytest.mark.parametrize(
    ("runner_os", "want"),
    [
        (
            "Linux",
            [f"{_APT} update -qq"]
            + [f"{_APT} install -y --no-install-recommends {p}" for p in _INSTALLED],
        ),
        ("macOS", [f"brew install {p}" for p in _INSTALLED]),
    ],
)
def test_each_listed_program_the_path_lacks_comes_from_the_runners_package_manager(
    tmp_path: Path, runner_os: str, want: list[str]
) -> None:
    rc, installs, log = _run_programs(tmp_path, " ".join(_INSTALLED), runner_os=runner_os)
    assert rc == 0, log
    assert installs == want


def test_docker_is_the_runner_images_and_is_checked_never_installed(tmp_path: Path) -> None:
    assert "docker" in planner.SETUP_PROGRAMS
    rc, installs, log = _run_programs(tmp_path, "tmux docker", present=("tmux", "docker"))
    assert (rc, installs) == (0, []), log
    rc, installs, log = _run_programs(tmp_path / "none", "docker")
    assert rc != 0 and installs == [], log
    assert "this runner image has no docker" in log, log


def test_a_program_on_path_is_not_installed(tmp_path: Path) -> None:
    rc, installs, log = _run_programs(tmp_path, "tmux dash", present=("tmux",))
    assert rc == 0, log
    assert installs == [f"{_APT} update -qq", f"{_APT} install -y --no-install-recommends dash"]
    rc, installs, log = _run_programs(tmp_path / "all", "tmux dash", present=("tmux", "dash"))
    assert (rc, installs) == (0, []), log


@pytest.mark.parametrize(
    "programs",
    [
        "curl",
        "tmux curl",
        "tmux dash bash",
        "TMUX",
        "tmux;id",
        "tmux $(id)",
        "tmux `id`",
        "tmux|id",
        "tmux&&id",
        "t?ux",
        "tmu*",
        "[t]mux",
        "../tmux",
        "tmux -y",
        "--reinstall",
    ],
)
def test_a_name_outside_the_list_fails_before_any_install(tmp_path: Path, programs: str) -> None:
    rc, installs, log = _run_programs(tmp_path, programs)
    assert rc != 0, log
    assert installs == [], f"installed before the refusal: {installs}"
    refusal = "the setup action installs tmux, shellcheck, dash and ffmpeg, and checks docker, not"
    assert refusal in log, log


def test_a_runner_with_no_known_installer_installs_nothing(tmp_path: Path) -> None:
    rc, installs, log = _run_programs(tmp_path, "tmux", runner_os="Windows")
    assert rc != 0 and installs == [], log


@pytest.mark.parametrize("how", ["install_fails", "install_puts_nothing"])
def test_a_program_still_missing_after_its_install_fails_the_step(tmp_path: Path, how: str) -> None:
    rc, _installs, log = _run_programs(tmp_path, "shellcheck", **{how: True})
    assert rc != 0, log


@pytest.mark.parametrize(
    ("runner_os", "programs", "attempted"),
    [
        ("Linux", "ffmpeg", [f"{_APT} update -qq", "dpkg --configure -a", f"{_APT} update -qq"]),
        ("macOS", "ffmpeg dash", ["brew install ffmpeg"]),
    ],
)
def test_a_package_manager_that_fails_after_its_retries_is_an_infrastructure_failure(
    tmp_path: Path, runner_os: str, programs: str, attempted: list[str]
) -> None:
    """A flaky mirror must not read as a red in the job's tests: the step fails at the first
    install that fails (on Linux, once more from archive.ubuntu.com first), under an
    `infrastructure` title, and installs nothing after it."""
    rc, installs, log = _run_programs(tmp_path, programs, runner_os=runner_os, install_fails=True)
    assert rc != 0 and installs == attempted, log
    assert "::error title=infrastructure::" in log, log


def _timeouts(tmp: Path) -> list[str]:
    log = tmp / "stub" / "timeouts"
    return log.read_text().splitlines() if log.exists() else []


_SUDO_APT = f"sudo {_APT}"

#: The step's bounds, first and after the move: 180 and 300 s today, 420 and 600 s once the step
#: waits out a slow mirror (11-18). Main's rows hold either while that change lands, as its
#: contract runs these rows over the head (rows first); the change itself holds only its own.
_BOUNDS = ((180, 300), (420, 600))


def _either_wording(warning: str) -> list[list[str]]:
    """The move's warning as the step words it today ("did not answer") and once it waits out a
    slow mirror ("did not answer in time"), each as the one warning a log holds."""
    return [[warning], [warning.replace(" did not answer: ", " did not answer in time: ")]]


@pytest.mark.parametrize(
    "sources", [_SOURCES, _STOCK_SOURCES], ids=["github-s-mirror-list", "ubuntu-s-own"]
)
def test_a_mirror_that_hangs_is_left_once_for_archive_ubuntu_com(
    tmp_path: Path, sources: dict[str, str]
) -> None:
    """The runner's mirror hung an update for 55 min where the whole step takes under 30 s: each
    apt-get is cut off at 180 s, and then, once a job, the step finishes what the cut left half
    done, moves every source to archive.ubuntu.com, says so in a warning, and tries again."""
    rc, installs, log = _run_programs(tmp_path, "ffmpeg", hang_at=(1,), sources=sources)
    assert rc == 0, log
    assert installs == [
        "dpkg --configure -a",
        f"{_APT} update -qq",
        f"{_APT} install -y --no-install-recommends ffmpeg",
    ]
    assert _timeouts(tmp_path) in [
        [
            f"{first} {_SUDO_APT} update -qq",
            f"{retry} sudo dpkg --configure -a",
            f"{retry} {_SUDO_APT} update -qq",
            f"{retry} {_SUDO_APT} install -y --no-install-recommends ffmpeg",
        ]
        for first, retry in _BOUNDS
    ], _timeouts(tmp_path)
    for rel, text in sources.items():
        moved = text.replace("azure.archive.ubuntu.com", "archive.ubuntu.com")
        assert (tmp_path / "etc" / "apt" / rel).read_text() == moved, rel
    if "apt-mirrors.txt" in sources:
        first = (tmp_path / "etc" / "apt" / "apt-mirrors.txt").read_text().splitlines()[0]
        assert first == "http://archive.ubuntu.com/ubuntu/\tpriority:1", first
    assert _warnings(log) in _either_wording(
        "::warning title=infrastructure::the runner's package mirror (azure.archive.ubuntu.com)"
        " did not answer: installing from archive.ubuntu.com"
    ), log


def _warnings(log: str) -> list[str]:
    return [line for line in log.splitlines() if line.startswith("::warning")]


def test_an_arm_runner_s_mirror_is_left_for_ports_ubuntu_com(tmp_path: Path) -> None:
    """The arm runner reads the ports mirror, which archive.ubuntu.com does not serve: a hang
    there moves its sources to ports.ubuntu.com, and the warning names the host the sources were
    read from and the one they are read from now, past any comment."""
    rc, installs, log = _run_programs(tmp_path, "ffmpeg", hang_at=(1,), sources=_PORTS_SOURCES)
    assert rc == 0, log
    assert installs[-1] == f"{_APT} install -y --no-install-recommends ffmpeg", installs
    [rel] = _PORTS_SOURCES
    text = (tmp_path / "etc" / "apt" / rel).read_text()
    assert text == _PORTS_SOURCES[rel].replace("azure.ports.", "ports."), text
    assert not (tmp_path / "etc" / "apt" / "sources.list").exists()
    assert _warnings(log) in _either_wording(
        "::warning title=infrastructure::the runner's package mirror (azure.ports.ubuntu.com)"
        " did not answer: installing from ports.ubuntu.com"
    ), log


#: GitHub's x64 image as its runs read it (11-17, "the runner's package mirror (security.ubuntu.com)
#: did not answer"): the security stanza names security.ubuntu.com itself, not apt-mirrors.txt.
_SECURITY_SOURCES = {
    "sources.list.d/ubuntu.sources": (
        "Types: deb\nURIs: mirror+file:/etc/apt/apt-mirrors.txt\n"
        "Suites: noble noble-updates noble-backports\nComponents: main universe\n\n"
        "Types: deb\nURIs: http://security.ubuntu.com/ubuntu\n"
        "Suites: noble-security\nComponents: main universe\n"
    ),
    "sources.list": "# Ubuntu sources have moved to /etc/apt/sources.list.d/ubuntu.sources\n",
    "apt-mirrors.txt": (
        "http://azure.archive.ubuntu.com/ubuntu/\tpriority:1\n"
        "http://archive.ubuntu.com/ubuntu/\tpriority:2\n"
    ),
}

#: An older image's sources.list, the security pocket on its own host.
_SECURITY_LIST = {
    "sources.list": (
        "deb http://azure.archive.ubuntu.com/ubuntu/ noble main universe\n"
        "deb http://security.ubuntu.com/ubuntu noble-security main universe\n"
    ),
}


@pytest.mark.parametrize(
    ("sources", "left"),
    [
        (_SECURITY_SOURCES, "security.ubuntu.com, azure.archive.ubuntu.com"),
        (_SECURITY_LIST, "azure.archive.ubuntu.com, security.ubuntu.com"),
    ],
    ids=["github-s-x64-image", "an-older-sources-list"],
)
def test_the_security_host_is_left_with_the_runner_s_mirror(
    tmp_path: Path, sources: dict[str, str], left: str
) -> None:
    """The security pocket's own host is a mirror too: left in the sources, a security.ubuntu.com
    that does not answer fails the retry the move was for (11-17: shard after shard). The move
    reads the pocket from archive.ubuntu.com, which carries it, and the warning names every host
    it left."""
    rc, installs, log = _run_programs(tmp_path, "ffmpeg", hang_at=(1,), sources=sources)
    assert rc == 0, log
    assert installs[-1] == f"{_APT} install -y --no-install-recommends ffmpeg", installs
    for rel, text in sources.items():
        now = (tmp_path / "etc" / "apt" / rel).read_text()
        assert "security.ubuntu.com" not in now, (rel, now)
        moved = text.replace("azure.archive.ubuntu.com", "archive.ubuntu.com").replace(
            "security.ubuntu.com", "archive.ubuntu.com"
        )
        assert now == moved, rel
    assert _warnings(log) in _either_wording(
        f"::warning title=infrastructure::the runner's package mirror ({left})"
        " did not answer: installing from archive.ubuntu.com"
    ), log


#: GitHub's x64 image as an 11-18 run read it (run 44220579059, python-suite (2/3)): apt-mirrors.txt
#: names the region's ec2 mirror first, then archive.ubuntu.com and security.ubuntu.com, and the
#: ec2 mirror answered at 184 kB/s, so the 62.8 MB ffmpeg install outran each bound.
_EC2_SOURCES = {
    "sources.list.d/ubuntu.sources": _SECURITY_SOURCES["sources.list.d/ubuntu.sources"],
    "sources.list": "# Ubuntu sources have moved to /etc/apt/sources.list.d/ubuntu.sources\n",
    "apt-mirrors.txt": (
        "http://us-east-2.ec2.archive.ubuntu.com/ubuntu/\tpriority:1\n"
        "http://archive.ubuntu.com/ubuntu/\tpriority:2\n"
        "http://security.ubuntu.com/ubuntu/\tpriority:3\n"
    ),
}


def test_a_regional_mirror_of_any_name_is_left_for_archive_ubuntu_com(tmp_path: Path) -> None:
    """The runner's mirror is a regional host of the archive, whatever its region and cloud
    (us-east-2.ec2. on 11-18, azure. before): the move reads every source from archive.ubuntu.com,
    the regional host and the security pocket's alike, and the warning names each host it left."""
    rc, installs, log = _run_programs(tmp_path, "ffmpeg", hang_at=(1,), sources=_EC2_SOURCES)
    assert rc == 0, log
    assert installs[-1] == f"{_APT} install -y --no-install-recommends ffmpeg", installs
    for rel, text in _EC2_SOURCES.items():
        now = (tmp_path / "etc" / "apt" / rel).read_text()
        moved = text.replace("us-east-2.ec2.archive.ubuntu.com", "archive.ubuntu.com").replace(
            "security.ubuntu.com", "archive.ubuntu.com"
        )
        assert now == moved, (rel, now)
        assert ".archive.ubuntu.com" not in now and "security.ubuntu.com" not in now, (rel, now)
    assert _warnings(log) in _either_wording(
        "::warning title=infrastructure::the runner's package mirror (security.ubuntu.com,"
        " us-east-2.ec2.archive.ubuntu.com) did not answer: installing from"
        " archive.ubuntu.com"
    ), log


#: An arm runner on a regional ports mirror, as the x64 runner's archive mirror is regional.
_EC2_PORTS_SOURCES = {
    "sources.list.d/ubuntu.sources": (
        "Types: deb\nURIs: http://us-east-2.ec2.ports.ubuntu.com/ubuntu-ports/\n"
        "Suites: noble noble-updates noble-security\nComponents: main universe\n"
    ),
}

#: Two regional hosts where one's name ends in the other's: each is its own host.
_NESTED_SOURCES = {
    "sources.list": (
        "deb http://us.archive.ubuntu.com/ubuntu/ noble main universe\n"
        "deb http://west.us.archive.ubuntu.com/ubuntu/ noble-updates main universe\n"
    ),
}


@pytest.mark.parametrize(
    ("sources", "host", "left", "target"),
    [
        (
            _EC2_PORTS_SOURCES,
            "us-east-2.ec2.ports.ubuntu.com",
            "us-east-2.ec2.ports.ubuntu.com",
            "ports.ubuntu.com",
        ),
        (
            _NESTED_SOURCES,
            "archive.ubuntu.com",
            "us.archive.ubuntu.com, west.us.archive.ubuntu.com",
            "archive.ubuntu.com",
        ),
    ],
    ids=["a-regional-ports-mirror", "one-host-s-name-ends-in-another-s"],
)
def test_each_regional_host_is_left_whole_for_its_archive(
    tmp_path: Path, sources: dict[str, str], host: str, left: str, target: str
) -> None:
    """A regional ports mirror is left for ports.ubuntu.com as an archive one is for
    archive.ubuntu.com, and each host is moved whole, from the `//` that opens it: a host whose
    name ends in another's is never cut down to a host that does not exist."""
    rc, installs, log = _run_programs(tmp_path, "ffmpeg", hang_at=(1,), sources=sources)
    assert rc == 0, log
    for rel in sources:
        now = (tmp_path / "etc" / "apt" / rel).read_text()
        hosts = [h.split("/", 1)[0] for h in now.split("//")[1:]]
        assert hosts and all(h == target for h in hosts), (rel, now)
    assert _warnings(log) in _either_wording(
        f"::warning title=infrastructure::the runner's package mirror ({left})"
        f" did not answer: installing from {target}"
    ), log


@pytest.mark.parametrize(
    ("programs", "hang_at", "why"),
    [
        pytest.param("ffmpeg", (1, 3), "apt-get update", id="its-update-hangs-too"),
        pytest.param("ffmpeg dash", (1, 5), "could not install dash", id="a-later-install-hangs"),
    ],
)
def test_the_mirror_is_left_once_a_job_and_then_a_hang_is_an_infrastructure_failure(
    tmp_path: Path, programs: str, hang_at: tuple[int, ...], why: str
) -> None:
    """A second cut-off after the move fails the step under the `infrastructure` title, in
    minutes, with no second move."""
    rc, _installs, log = _run_programs(tmp_path, programs, hang_at=hang_at)
    assert rc != 0, log
    assert log.count("::warning title=infrastructure::") == 1, log
    errors = [
        line for line in log.splitlines() if line.startswith("::error title=infrastructure::")
    ]
    assert len(errors) == 1 and why in errors[0], log
    after = [t.split(" ", 1)[0] for t in _timeouts(tmp_path)][1:]
    assert after in [[str(retry)] * len(after) for _first, retry in _BOUNDS], after


def test_macos_installs_with_brew_and_no_timeout(tmp_path: Path) -> None:
    rc, installs, log = _run_programs(tmp_path, "ffmpeg", runner_os="macOS", hang_at=(1,))
    assert (rc, installs) == (0, ["brew install ffmpeg"]), log
    assert _timeouts(tmp_path) == [] and "::warning" not in log, log


@pytest.mark.parametrize("install_fails", [False, True], ids=["installs", "mirror-fails"])
def test_a_runner_with_no_timeout_installs_as_before_the_bound(
    tmp_path: Path, install_fails: bool
) -> None:
    """Every GitHub image has coreutils' timeout. One without it installs unbounded and, on a
    failure, fails under the infrastructure title at once, with no move of its sources."""
    rc, installs, log = _run_programs(
        tmp_path, "ffmpeg", with_timeout=False, install_fails=install_fails
    )
    if install_fails:
        assert rc != 0 and installs == [f"{_APT} update -qq"], log
        assert "::error title=infrastructure::" in log, log
    else:
        assert rc == 0, log
        assert installs == [
            f"{_APT} update -qq",
            f"{_APT} install -y --no-install-recommends ffmpeg",
        ]
    assert "::warning" not in log, log
    for rel, text in _SOURCES.items():
        assert (tmp_path / "etc" / "apt" / rel).read_text() == text, rel


# ── ffmpeg comes from one pinned static build, not the Ubuntu archive ────────────────────────
# On 2026-11-19 the runner's mirror and archive.ubuntu.com both failed to serve ffmpeg's packages
# for over an hour: three queue attempts and an entry run went red at toolchain setup, before any
# test ran. The setup action now puts a pinned build's ffmpeg and ffprobe on PATH before its
# programs step, which then passes ffmpeg over. Bytes other than the pinned ones are a red; a
# fetch that fails falls back to the mirror, as before, and says so.

_FFMPEG_STEPS = (
    "Restore the pinned ffmpeg build",
    "Install the pinned ffmpeg build",
    "Save the pinned ffmpeg build",
)
_FFMPEG_WHEN = "runner.os == 'Linux' && contains(format(' {0} ', inputs.programs), ' ffmpeg ')"
_FFMPEG_URL = re.compile(
    r"https://github\.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/"
    r"autobuild-(?P<date>\d{4}-\d{2}-\d{2})-\d{2}-\d{2}/"
    r"ffmpeg-(?P<version>[A-Za-z0-9.+-]+)-linux64-gpl-[0-9.]+\.tar\.xz"
)
_PINNED_DOWNLOADS = REPO / "tools" / "ci" / "pinned-downloads.toml"


def _ffmpeg_steps(action: dict | None = None) -> dict[str, dict]:
    steps = (action or _setup_action())["runs"]["steps"]
    return {s["name"]: s for s in steps if s.get("name") in _FFMPEG_STEPS}


def test_the_pinned_ffmpeg_build_is_one_release_asset_held_to_its_sha256() -> None:
    steps = _ffmpeg_steps()
    assert sorted(steps) == sorted(_FFMPEG_STEPS)
    restore, install, save = (steps[n] for n in _FFMPEG_STEPS)
    names = [s.get("name") for s in _setup_action()["runs"]["steps"]]
    # Restored, installed and saved in that order, all three before the programs step.
    at = [names.index(n) for n in _FFMPEG_STEPS]
    assert at == sorted(at) and at[-1] < names.index(_programs_step()["name"])
    env = install["env"]
    url, digest, version = env["FFMPEG_URL"], env["FFMPEG_SHA256"], env["FFMPEG_VERSION"]
    found = _FFMPEG_URL.fullmatch(url)
    assert found, url
    # A month-end autobuild: FFmpeg-Builds keeps those for years, the daily ones for weeks.
    day = datetime.date.fromisoformat(found["date"])
    # Its programs call themselves the asset's version and its build day, as `-version` prints.
    assert version == f"{found['version']}-{day:%Y%m%d}", (url, version)
    assert (day + datetime.timedelta(days=1)).day == 1, f"{day} is not the last day of a month"
    assert re.fullmatch(r"[0-9a-f]{64}", digest), digest
    key = f"ffmpeg-linux64-{digest}"
    path = "${{ runner.temp }}/ffmpeg-build/ffmpeg.tar.xz"
    assert restore["with"] == {"path": path, "key": key}
    assert save["with"] == {"path": path, "key": key}
    assert env["FFMPEG_DIR"] == "${{ runner.temp }}/ffmpeg-build"
    assert (restore["id"], install["id"]) == ("ffmpeg-cache", "ffmpeg-install")
    assert restore["if"] == install["if"] == _FFMPEG_WHEN
    assert install["shell"] == "bash" and "${{" not in install["run"]
    # Only a push to main writes the cache, only when it was not restored, and only a copy the
    # install step held to the pin; a pull request's run and a queue commit's read it at most.
    assert (
        save["if"].split()
        == (
            f"{_FFMPEG_WHEN} && steps.ffmpeg-cache.outputs.cache-hit != 'true'"
            " && steps.ffmpeg-install.outputs.pinned == 'true'"
            " && github.event_name == 'push' && github.ref == 'refs/heads/main'"
        ).split()
    )
    restore_action, save_action = restore["uses"].split("@"), save["uses"].split("@")
    assert restore_action[0] == "actions/cache/restore" and save_action[0] == "actions/cache/save"
    assert restore_action[1] == save_action[1] and re.fullmatch(r"[0-9a-f]{40}", save_action[1])
    # Neither the URL nor the digest reaches the shell but through the step's env.
    assert url not in install["run"] and digest not in install["run"]


def test_the_pinned_ffmpeg_build_is_the_one_the_pinned_downloads_record() -> None:
    """The pin-refresh job (#4585) reads tools/ci/pinned-downloads.toml for every downloaded
    program a workflow or action runs: the setup action's ffmpeg is there, as the step pins it,
    with where it came from and how to move it."""
    record = tomllib.loads(_PINNED_DOWNLOADS.read_text(encoding="utf-8"))
    [entry] = [d for d in record["download"] if d["name"] == "ffmpeg"]
    env = _ffmpeg_steps()["Install the pinned ffmpeg build"]["env"]
    assert entry["used_by"] == ".github/actions/setup/action.yml"
    assert (REPO / entry["used_by"]).is_file()
    assert (entry["url"], entry["sha256"], entry["version"]) == (
        env["FFMPEG_URL"],
        env["FFMPEG_SHA256"],
        env["FFMPEG_VERSION"],
    )
    for field in ("upstream", "provenance", "license", "refresh"):
        assert entry[field].strip(), field
    assert "never re-hosted" in entry["license"]
    assert isinstance(entry["pinned"], datetime.date)


def _ffmpeg_fixture(folder: Path, version: str) -> tuple[Path, str]:
    """A tar.xz laid out as FFmpeg-Builds' builds are: one top folder holding bin/ffmpeg and
    bin/ffprobe, each a script that answers `-version` as a build of *version* does, beside more
    that must not unpack."""
    archive = folder / "build.tar.xz"
    top = f"ffmpeg-{version}-linux64-gpl-0.0"
    members = {
        f"{top}/bin/ffmpeg": "ffmpeg",
        f"{top}/bin/ffprobe": "ffprobe",
        f"{top}/bin/ffplay": "ffplay",
        f"{top}/doc/ffmpeg.html": None,
    }
    with tarfile.open(archive, "w:xz") as tar:
        for name, tool in members.items():
            body = (
                f"#!/bin/sh\necho '{tool} version {version} Copyright (c) the fixture'\n".encode()
                if tool
                else b"<html></html>\n"
            )
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), 0o755
            tar.addfile(info, io.BytesIO(body))
    return archive, hashlib.sha256(archive.read_bytes()).hexdigest()


#: curl as the step calls it: it copies "$STUB/served" to its --output, or fails as a dead host
#: does (exit 22) when nothing is served, and logs each call.
_CURL = """#!/bin/sh
printf '%s\\n' "$*" >> "$STUB/fetches"
out=""
while [ $# -gt 0 ]; do
  case "$1" in --output) out=$2; shift ;; esac
  shift
done
[ -f "$STUB/served" ] || exit 22
/bin/cp "$STUB/served" "$out"
"""


@dataclass
class _Setup:
    rc: int
    log: str
    fetches: list[str]
    installs: list[str]
    path: list[str]
    summary: str


def _run_setup(
    tmp: Path,
    programs: str = "tmux ffmpeg",
    *,
    action: dict | None = None,
    cached: bytes | None = None,
    served: bytes | None = b"",
    version: str | None = None,
    mirror_refuses: bool = True,
) -> _Setup:
    """Run the setup action's Linux steps as GitHub would for *programs*: the pinned build's
    install step (restore and save are actions, so a restore is *cached* put in place), then,
    with what it put on GITHUB_PATH first, the programs step, as written, under the same stubs
    as :func:`_run_programs`. *served* is what the pinned URL answers (the fixture's own bytes
    when b"", None for a host that does not answer); *version* is what the fixture's programs
    call themselves (the pinned one when None); *mirror_refuses* has every apt-get exit 100."""
    action = action or _setup_action()
    install = _ffmpeg_steps(action).get("Install the pinned ffmpeg build")
    pinned_version = (install or {}).get("env", {}).get("FFMPEG_VERSION", "n0.0")
    stub, bin_, cwd, temp = tmp / "stub", tmp / "bin", tmp / "cwd", tmp / "temp"
    for folder in (stub, bin_, cwd, temp):
        folder.mkdir(parents=True)
    fixture, digest = _ffmpeg_fixture(tmp, version or pinned_version)
    if served is not None:
        (stub / "served").write_bytes(served or fixture.read_bytes())
    build = temp / "ffmpeg-build"
    if cached is not None:
        build.mkdir()
        (build / "ffmpeg.tar.xz").write_bytes(cached or fixture.read_bytes())
    for name in ("apt-get", "brew", "dpkg"):
        (bin_ / name).write_text(_INSTALLER)
        (bin_ / name).chmod(0o755)
    if mirror_refuses:
        (stub / "install-fails").write_text("")
    for name, text in (("timeout", _TIMEOUT), ("curl", _CURL), ("sudo", '#!/bin/sh\nexec "$@"\n')):
        (bin_ / name).write_text(text)
        (bin_ / name).chmod(0o755)
    (bin_ / "tmux").write_text("#!/bin/sh\n")
    (bin_ / "tmux").chmod(0o755)
    (bin_ / "tee").symlink_to(shutil.which("tee") or "/usr/bin/tee")
    apt = tmp / "etc" / "apt"
    for rel, text in _SOURCES.items():
        (apt / rel).parent.mkdir(parents=True, exist_ok=True)
        (apt / rel).write_text(text)
    github_path, outputs, summary = tmp / "github-path", tmp / "outputs", tmp / "summary"
    for file in (github_path, outputs, summary):
        file.write_text("")
    env = {
        "HOME": str(tmp),
        "STUB": str(stub),
        "BIN": str(bin_),
        "PROGRAMS": programs,
        "RUNNER_OS": "Linux",
        "GITHUB_PATH": str(github_path),
        "GITHUB_OUTPUT": str(outputs),
        "GITHUB_STEP_SUMMARY": str(summary),
    }
    bash = shutil.which("bash") or "/bin/bash"
    rc, log = 0, ""
    if install is not None and " ffmpeg " in f" {programs} ":
        script = tmp / "ffmpeg.sh"
        script.write_text(install["run"], encoding="utf-8")
        step_env = env | {
            "PATH": f"{bin_}:/usr/bin:/bin:/usr/sbin:/sbin",
            "FFMPEG_URL": install["env"]["FFMPEG_URL"],
            "FFMPEG_SHA256": digest,
            "FFMPEG_VERSION": pinned_version,
            "FFMPEG_DIR": str(build),
        }
        done = subprocess.run(
            [bash, "--noprofile", "--norc", "-e", str(script)],
            cwd=cwd, env=step_env, capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        rc, log = done.returncode, done.stdout + done.stderr
    added = [p for p in github_path.read_text().splitlines() if p]
    if rc == 0:
        [step] = [s for s in action["runs"]["steps"] if "PROGRAMS" in (s.get("env") or {})]
        script = tmp / "programs.sh"
        script.write_text(step["run"].replace("/etc/apt/", f"{apt}/"), encoding="utf-8")
        # Only what the job's PATH holds: the pinned build's folder first, then the stubs.
        done = subprocess.run(
            [bash, "--noprofile", "--norc", "-eo", "pipefail", str(script)],
            cwd=cwd, env=env | {"PATH": ":".join([*reversed(added), str(bin_)])},
            capture_output=True, text=True, timeout=60,
        )  # fmt: skip
        rc, log = done.returncode, log + done.stdout + done.stderr
    lines = {name: (stub / name).read_text().splitlines() for name in ("fetches", "installs")
             if (stub / name).exists()}  # fmt: skip
    return _Setup(
        rc, log, lines.get("fetches", []), lines.get("installs", []), added, summary.read_text()
    )


def test_a_suite_shard_gets_ffmpeg_while_every_package_mirror_refuses(tmp_path: Path) -> None:
    ran = _run_setup(tmp_path)
    assert ran.rc == 0, ran.log
    # Nothing asked the archive, or any mirror, for anything.
    assert ran.installs == [], ran.log
    [fetch] = ran.fetches
    assert _FFMPEG_URL.search(fetch), fetch
    [folder] = ran.path
    assert sorted(p.name for p in Path(folder).iterdir()) == ["ffmpeg", "ffprobe"]
    version = _ffmpeg_steps()["Install the pinned ffmpeg build"]["env"]["FFMPEG_VERSION"]
    for tool in ("ffmpeg", "ffprobe"):
        said = subprocess.run(
            [str(Path(folder) / tool), "-version"], capture_output=True, text=True
        )
        assert said.stdout.startswith(f"{tool} version {version} "), said


def test_a_setup_action_without_the_pinned_build_reds_on_the_mirror_that_refuses(
    tmp_path: Path,
) -> None:
    """The plant: the action as main had it before, with no pinned build. The same refusing
    mirror reds the shard before any test, as it did on 2026-11-19."""
    action = _setup_action()
    action["runs"]["steps"] = [
        s for s in action["runs"]["steps"] if s.get("name") not in _FFMPEG_STEPS
    ]
    ran = _run_setup(tmp_path, action=action)
    assert ran.rc != 0
    assert re.search(r"::error title=infrastructure::apt-get .*ffmpeg", ran.log), ran.log
    # The archive was asked, and refused, before any test could run.
    assert ran.installs and ran.installs[0] == f"{_APT} update -qq", ran.installs


def test_a_cached_build_that_is_the_pinned_one_is_used_without_a_fetch(tmp_path: Path) -> None:
    ran = _run_setup(tmp_path, cached=b"", served=None)
    assert ran.rc == 0, ran.log
    assert ran.fetches == [] and ran.installs == []
    assert "the pinned ffmpeg build, from the cache" in ran.log


@pytest.mark.parametrize(
    ("bytes_from", "says"),
    [
        pytest.param("cache", "the cached ffmpeg build is not the pinned SHA-256", id="cached"),
        pytest.param("fetch", "is not the pinned SHA-256", id="fetched"),
    ],
)
def test_bytes_that_are_not_the_pinned_build_red_and_never_fall_back(
    tmp_path: Path, bytes_from: str, says: str
) -> None:
    """Other bytes are not an outage: whether a cache or the URL served them, the step reds
    under an infrastructure title, nothing unpacks, nothing goes on PATH, and the mirror is
    never asked instead, though it would answer."""
    other = b"not the pinned build"
    ran = _run_setup(
        tmp_path,
        cached=other if bytes_from == "cache" else None,
        served=other if bytes_from == "fetch" else b"",
        mirror_refuses=False,
    )
    assert ran.rc != 0
    assert "::error title=infrastructure::" in ran.log and says in ran.log, ran.log
    assert ran.path == [] and ran.installs == []
    if bytes_from == "cache":
        assert ran.fetches == [], "a cached copy with other bytes is not fetched over"
    build = tmp_path / "temp" / "ffmpeg-build"
    assert [p.name for p in build.iterdir()] == ["ffmpeg.tar.xz"]


def test_a_build_that_cannot_be_fetched_falls_back_to_the_mirror_and_says_so(
    tmp_path: Path,
) -> None:
    """An upstream outage is never worse than before the pin: the programs step installs
    ffmpeg from the mirror, and the run's warning and summary say the shard is on that path."""
    ran = _run_setup(tmp_path, served=None, mirror_refuses=False)
    assert ran.rc == 0, ran.log
    assert ran.path == []
    assert ran.installs == [
        f"{_APT} update -qq",
        f"{_APT} install -y --no-install-recommends ffmpeg",
    ]
    assert "::warning title=infrastructure::the pinned ffmpeg build could not be fetched" in ran.log
    assert "from the package mirror, not the pinned build" in ran.summary
    # With the mirror down too, the shard reds where it did before: the fallback adds nothing.
    down = _run_setup(tmp_path / "both-down", served=None)
    assert down.rc != 0 and "::error title=infrastructure::apt-get" in down.log, down.log


def test_a_program_that_does_not_name_the_pinned_build_reds(tmp_path: Path) -> None:
    """The pinned bytes are checked, and so is what runs: a program that does not call itself
    the pinned version cannot stand in for it on PATH."""
    ran = _run_setup(tmp_path, version="n0.0-another-build", mirror_refuses=False)
    assert ran.rc != 0
    assert "does not name" in ran.log and "::error title=infrastructure::" in ran.log, ran.log
    assert ran.path == [] and ran.installs == []


def test_only_the_two_programs_unpack_from_the_build(tmp_path: Path) -> None:
    ran = _run_setup(tmp_path)
    assert ran.rc == 0, ran.log
    build = tmp_path / "temp" / "ffmpeg-build"
    unpacked = [p for p in build.rglob("*") if p.is_file() and p.name != "ffmpeg.tar.xz"]
    assert sorted(p.name for p in unpacked) == ["ffmpeg", "ffprobe"], unpacked


def test_only_a_build_held_to_the_pin_is_marked_for_the_cache_to_save(tmp_path: Path) -> None:
    ran = _run_setup(tmp_path)
    assert ran.rc == 0, ran.log
    assert (tmp_path / "outputs").read_text().splitlines() == ["pinned=true"]
    fell_back = _run_setup(tmp_path / "fell-back", served=None, mirror_refuses=False)
    assert fell_back.rc == 0, fell_back.log
    assert (tmp_path / "fell-back" / "outputs").read_text() == ""


def test_a_job_that_names_no_ffmpeg_runs_no_pinned_build_step(tmp_path: Path) -> None:
    ran = _run_setup(tmp_path, programs="tmux")
    assert ran.rc == 0, ran.log
    assert ran.fetches == [] and ran.installs == [] and ran.path == []
