"""``python -m tools.ci merge-controller``: the merge verdict's poster (#3910).

``.github/workflows/merge-verdict.yml`` runs this when a Merge run (``merge.yml``) completes.
GitHub runs that listener from the default branch, so this is ``main``'s copy whatever the
candidate brings. It reads the API only, by the run's id: never the event's text, an artifact's
contents or anything of the candidate on disk. Both trees are read from the API, so the
candidate's files are never fetched or checked out (``trust.compare_trees``).

``decide`` judges the run and writes the check run it would post. The rules, each failing
closed; a red names every rule the head fails, so one verdict says all it must fix:

1. The run is this repository's ``.github/workflows/merge.yml``, completed, on a ``pull_request``,
   a dispatch, or a queue commit of main's merge queue (``merge_group``, judged by the rules under
   "A queue commit" below). Any other run posts nothing: another workflow named Merge, which a
   candidate can add, a push to ``main`` or a schedule. Only a run of merge.yml itself can bring a
   verdict.
2. A head that changes a definition (``trust``), compared with ``main``'s tip, is judged by two
   things, both green (#4584 step 4): its own run, by every rule here, which shows the change
   works as written; and ``main``'s CI contract over its definitions, which shows it weakens
   nothing ``main``'s contract holds CI to, whatever its own copy of the contract says
   (``tools/ci/contract.py``). The contract is run only from the head's own ``pull_request``
   run once that run has passed the fork approval gate, so no head's code runs in the base
   repository without the approval its own run needed: when the run has started a job on a
   runner (``decide --start``, beside the run, read from the jobs API), and otherwise when it
   completes, if the attempt it completed ran a job on a runner. The contract's verdict is its
   run's ``contract`` job's, not the run's, so a failing ``wake`` never reads as a failed
   contract. Until the contract run reports, the head is a red that waits on it, which a
   required check reads as not passed. The poster dispatches it with the job's token, whose
   events start no workflow, so its completion raises no ``workflow_run``: the contract run's
   own last job dispatches the poster for the head (``decide --head``, the same judge), and the
   schedule's sweep of waiting reds stays behind it.
3. The head is not behind ``main``, so the squash commit lands the tree the run tested, and the
   contract judged the head against the ``main`` it would land on. A head that is behind is
   red whatever else holds, and its definitions are not compared: against ``main``'s tip, a head
   ``main`` has moved past would read as changing every definition ``main`` changed since. So no
   contract runs for it until it updates. Once main's rules queue its merges (a ``merge_queue``
   rule, :func:`queue_live`) this rule is the queue's: a head may be behind, its definitions are
   compared with the commit it was built on, and the tree that lands is its queue commit's, which
   has a verdict of its own.

**The contract run.** ``contract-branch`` points the branch ``contract-run/<head>`` at
``main``'s tip with the controller App's token, and ``dispatch`` runs ``main``'s
``contract.yml`` there with the job's own token. So the workflow that runs is ``main``'s, and
what it writes to the Actions cache is that branch's, never ``main``'s: it runs the head's
``tools/ci``, which is what it tests. It lays out the head's tree beside its checkout and runs
``python -m tools.ci contract``. A contract run counts for a head only when it is
``contract.yml`` dispatched on the head's branch at ``main``'s tip and named for the head, so
``main``'s workflow ran it on this head against the ``main`` it would land on; one at an older
tip runs again. Once the head's verdict is posted its branch is deleted, and every completed
run also sweeps away each contract branch no longer at ``main``'s tip (and, after a day, any
trusted-run branch the old path left).
4. The ``results`` job, which judges the run with ``main``'s ``verdict.py``, concluded ``success``
   on every attempt, by the API's job list. Missing, cancelled, skipped or red on any attempt is
   red: a rerun never turns a red into a green. One kind of red is excused, on a pull request's or
   a dispatch's run, never a queue commit's: an attempt's ``failure``, before the run's last
   attempt, when that attempt's jobs show every job but ``results`` passed, was skipped or was one
   no runner took (at least one), and its ``results``' annotations then hold the one notice titled
   ``verdict.NOT_ACQUIRED_NOTICE`` naming exactly those jobs; and every attempt before it was
   excused the same way. The listing is the proof, and the notice main's verdict's word for it.
   So attempts 1 to n may each be red only for runners that never came (#5848: #6209's macOS
   shards, untaken on attempts 1 to 3), a later attempt's record fills those jobs
   (``verdict.py``), and every attempt after n must be ``success``. A red after a green attempt or
   after any other red stays red. The green says the first attempts were red only for those jobs.
   A queue commit's run excuses nothing of the kind: its attempt-1 red is its posted verdict,
   unless it reruns its failed jobs in place (#5809 piece 3, "A flake-class queue red's failed
   jobs, rerun in place" below): then only the poster's own note excuses attempt 1, and attempt 2
   is held to main's verdict naming exactly the note's jobs as red only on attempt 1.
5. The head's dependency review passed (#4585 step 6): the poster reads the dependency graph's
   comparison of main's tip with the head itself (:func:`review_reading`), and an added package
   version with a known vulnerability, in any scope but development, is red.
   ``dependency-review.yml`` runs the head's copy of the action under ``pull_request``, as
   feedback, and gates nothing. And its commits pass the commit policy (#3908): the poster runs
   main's ``scripts/check_commit_provenance.py`` itself (:func:`policy_reading`), pr mode with
   main's MAINTAINERS, over the commits API's list of the
   head's pull request and its title. A fork's run lists no pull request, so it is found by the
   run's head branch and kept only if its head is the run's. An open pull request into another
   base with the same head is red (:func:`judged_pull`): GitHub does not say which pull request
   started a run, and the verdict is read on the head. ``dco.yml`` runs the head's copy of
   the same check under ``pull_request``, as feedback, and gates nothing. GitHub's Update branch
   makes a merge commit with no sign-off, and rule 1 refuses it on purpose, with no exemption: a
   commit's committer is text anyone can write, so naming GitHub proves nothing, and a merge
   commit can carry a conflict resolution no one signed off. The head is updated with rebase.
   Both are read whenever the head is judged, so no run of either workflow wakes the poster.
5b. The head's gates passed: each workflow of its own that a pull request's paths start
   (``workflows.GATES``). Every ``pull_request`` run of the gate's workflow file on the head is
   read, by its path, its event and the head, so a candidate's own workflow of the same name, a
   dispatch, a push or a run on an older head never stands in for one. Each must pass on every
   attempt: the gate's jobs ``success`` and no other job red. One that ran no job (a run GitHub
   could not start posts no check run) is red. Of a run a newer one on the head cancelled, only what
   that cancel did is set aside (its last attempt's cancelled jobs, the jobs that attempt never got
   to, its own conclusion), never a red job, so a rerun, a close or a reopen never turns a red into
   a green. A cancelled job a runner ran for its whole ``timeout-minutes`` (main's copy, 360 where
   it names none) timed out. Main's copy of the gate's filter decides only whether no run is red: a
   head that changes a path it names needs one, and a filter this does not read (a pattern beyond
   ``*``, a last ``**`` and plain paths, or a ``pull_request`` filtered by more than its paths) is
   unread. A run still going is a red that waits; its completion judges the head again. A gate's red
   is flake-class only when each of its red jobs was cancelled or failed at a step that fetches only
   outside inputs (GitHub's set-up, the checkout, the Nix installer), and not then for a head that
   changes the gate's workflow or a local action, whose run takes those steps from the head; a
   timeout is the change's own.
6. CodeQL analysed the head in every language ``main``'s CodeQL analyses name, and the pull
   request brings no alert of its own: the newest run of GitHub's dynamic CodeQL workflow on the
   head finished, with an ``Analyze (<language>)`` job that concluded ``success`` for each of
   ``main``'s languages; each language's analysis of the head is processed on the pull request's
   ref (a job's success means its results were uploaded, not yet read); and no alert is open on
   that ref that is not open on ``main``. An alert there that main does not have counts as moved,
   not brought, when it pairs one to one with an alert open on main and not reported on the pull
   request: the same rule id, the same path and the same source lines at each one's place,
   whitespace read as one space, the head's file read at the head and main's at the main commit its
   alert names (#5610: a re-indented line gets a new fingerprint, so a new number). The pull
   request's ref reports only the alerts in its diff, so for each rule, path and block the pairs
   are capped at main's copies of the block less the head's copies outside its diff: a copy added
   beside one that stays is brought. A file that cannot be read is unread, never a pair; anything
   unpaired is brought; the verdict's title names every moved pair. The ``CodeQL`` summary check is
   never read for its conclusion: GitHub computes it when the first language's analysis uploads, so
   it reads ``neutral`` on most pull requests. A red with a reason that waits (CodeQL still running
   or still processing, or the head's contract run not reported) is marked waiting, whatever its
   other reasons, and the poster judges such heads again until nothing waits, so no red says it
   waits on what has finished: by the sweep of the open pull requests whose newest verdict is a
   waiting red (on its schedule, and a few heads on every other run), posting only what changed;
   and when GitHub's CodeQL workflow or its summary check completes. The workflow's wake fires
   (proved on main), but at the run's completion, which can come before its last upload is
   processed, so the sweep stays for that gap. An analysis that errored is final, no processing
   that ends: a default-setup run cannot be re-run, so a language whose only analyses of the head
   errored is a red that waits on nothing, named once no other language still processes. A new
   head is a new analysis, so that red is flake-class (:func:`flake_class`, as a gate's red at a
   step that fetches only outside inputs is).
7. A green carries the receipt ``verify-check-run`` reads (``merge_verdict.render_output``):
   this controller's commit on ``main``, the head and its tree, the runner and the definitions
   commit (``main``'s tip, or the head for a head that changes them, with the contract run that
   judged them), and the digests of the run's ``ci-record-*`` artifacts as the API reports them.
   A run with no record artifact has no evidence, so no green.

**A queue commit** (0.4.0 A1). GitHub builds one for each entry of main's merge queue: the entry's
pull request squashed on main's tip, or on the queue commit of the entry ahead. Its merge.yml run
(``merge_group``) is judged by rules 2, 4 and 7 as a pull request's run is, and by these, each
failing closed, all read through the API:

- **Which entry.** The run's branch is ``gh-readonly-queue/main/pr-<n>-<commit>``
  (:data:`QUEUE_BRANCH`), whose commit is the one the queue built it on, never the pull request's
  head. Main's merge queue, read once (:data:`QUEUE_QUERY`), lists an entry whose queue commit is
  the run's head, for pull request ``<n>``, open into main, built on that commit. A queue commit
  no entry lists any more (removed, or its group rebuilt) is judged by nothing: no verdict waits
  for it.
- **What it is built on.** Its one parent is that commit, and that commit is main's tip or the
  queue commit of the entry directly ahead. Each of those is on main already or carries its own
  verdict before GitHub merges past it, so every tree main reaches was judged (this replaces
  rule 3).
- **What it brings.** Its change against that parent is exactly its pull request's: the same
  ``+/-`` lines in the same files (:func:`change_reasons`).
- **What it says.** Its own message, which is the commit that lands, carries no marker that would
  start no run on main (rule 5 of main's commit-policy check, :func:`queue_message_reasons`). The
  queue builds it from the pull request's title when it is queued, which may be after the head's
  green verdict.
- **Its pull request's head.** The App's newest verdict on the pull request's head is green. That
  verdict holds the head's dependency review, its commit policy and CodeQL, each of the pull
  request's own change, which the queue commit's change is.
- **Its gates.** The head's gates (rule 5b) ran on the head's merge with main as it was then, and
  the queue commit is that change on a main that may have moved since, a tree no gate has run on.
  Each gate's workflow also starts on ``merge_group``, with no filter, so every gate runs on every
  queue commit, and each gate's ``merge_group`` runs on the queue commit are read as a head's are:
  there must be one, and every one must pass on every attempt (:func:`queue_gate_reading`). Main's
  copy of a gate that starts no run on ``merge_group`` is unread. With no run listed, a queue
  commit whose own copy starts none is red, and one whose copy does waits; the run's completion
  judges the queue commit again. No gate red on a queue commit is flake-class.
- **Its definitions** are compared with main's tip, so a definition an entry ahead changed counts,
  and main's CI contract runs over the queue commit itself whenever they differ.
- **Once.** A queue commit's verdict that waits on nothing is final: it is never posted again, so
  no later look can turn a commit already on main red.

**The retry note** (0.4.0 A5). A change gets :data:`RETRIES` retries, and the red after them goes
to a person. A red verdict on a pull request's run whose reasons do not all wait says which retry
of its change it is and whether its red is flake-class (:func:`retry`), in its title right after
``Red`` and in its summary; the lane's tooling retries a flake-class red by itself while the budget
lasts. The count is the run's attempts after the first, each earlier head of the pull request
(read from its force-pushes) whose newest verdict is a red that waits on nothing and that has the
head's tree or its ``+/-`` lines, and each removal of the head as it is now from main's merge
queue for failed checks. A red is flake-class only when every reason is the ``results`` job's,
every job that did not pass is a suite, end-to-end or web-unit job's, failed in tests its
``results`` job names (``verdict.FAILED_NOTICE``, all of them, by its count) or cancelled or timed
out with none, and each failed test was classified by its rerun, reads no file the pull request
changes, and has an open flaky-test issue the workflow or a maintainer filed
(:func:`flake_class`). A job that failed on CI's own ``infrastructure`` error at its setup step,
naming no failed test, does not stop a red being flake-class, unless the head changes what the
setup runs or reads: a tier workflow, a local action, the audit or the setup's inputs (#5848).
The error at any other step may be the head's own code printing it. A queue
commit's red carries the same note (:func:`_queue_retry_note`). The note changes no conclusion,
and one it cannot read says so.

The verdict is ``success`` or ``failure``, never neutral, and an answer the API would not give is
``failure``, named as unread. Each read is tried again first when its refusal passes (a rate
limit, a server's error, no answer: ``merge_verdict.RETRY_WAITS``), and one the API refused on
every try is ``failure`` named as infrastructure, never a wait. ``post`` sends the check run with
the controller App's token, and refuses a body that is not one completed ``merge-verdict`` check
run.

It is a required check: ``main-protect`` requires ``merge-verdict`` from the controller App, on
a head up to date with ``main``, since 2026-10-25 22:55Z (#3910 piece 5), so the verdict says
nothing of being advisory. Standard library only. See docs/maintainers/ci.md, "The merge
controller's poster".
"""

from __future__ import annotations

import argparse
import base64
import binascii
import datetime
import hashlib
import http.client
import importlib.util
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any

from . import catalogue, merge_verdict, trust, verdict, workflows

#: The run that brings a verdict: merge.yml, by its path in this repository.
MERGE_WORKFLOW = f".github/workflows/{workflows.MERGE}"
#: The events whose merge.yml run judges a head: the pull request itself, a dispatch of the
#: head's branch (how a merge run is started until #3915's flip), and a queue commit of main's
#: merge queue.
JUDGED_EVENTS = frozenset({"pull_request", "workflow_dispatch", "merge_group"})
#: A queue commit's run, by its event.
QUEUE_EVENT = "merge_group"
#: A queue commit's branch, as its run's ``head_branch`` names it: main's queue, the entry's pull
#: request, and the commit the queue built it on, its one parent (main's tip or the queue commit of
#: the entry ahead). It is never the pull request's head.
QUEUE_BRANCH = re.compile(
    r"gh-readonly-queue/main/pr-(?P<number>[1-9][0-9]*)-(?P<built_on>[0-9a-f]{40})"
)
#: GitHub's dynamic CodeQL workflow (code scanning's default setup), by its run path.
CODEQL_WORKFLOW = "dynamic/github-code-scanning/codeql"
#: The analysis key default setup's CodeQL analyses carry.
CODEQL_ANALYSIS = "dynamic/github-code-scanning/codeql:analyze"
#: The App that posts the ``CodeQL`` summary check, whose completion wakes the poster.
CODEQL_APP_ID = 57789
#: How much of an errored analysis's ``error`` a reason quotes.
_CODEQL_ERROR_CHARS = 120
_CODEQL_CHECK = "CodeQL"
_PULL_HEAD = re.compile(r"refs/pull/(?P<number>[1-9][0-9]*)/head")
#: main's CI contract over a head's definitions (#4584 step 4): its workflow, by path.
CONTRACT_WORKFLOW = ".github/workflows/contract.yml"
#: The branch a head's contract runs on: this prefix, then the head's full id. It points at
#: main's tip, so the workflow that runs there is main's, and its cache is the branch's.
CONTRACT_PREFIX = "contract-run/"
#: What contract.yml's ``run-name`` names each run: the head it judges.
CONTRACT_TITLE = "Contract {head}"
#: contract.yml's job that runs main's contract: its conclusion is the contract's.
CONTRACT_JOB = "contract"
#: The old path's trusted-run branches, which the sweep still deletes.
TRUSTED_PREFIX = "trusted-run/"
#: A reason that waits, on CodeQL to finish or to process, on the head's contract run to report or
#: on a gate's run to finish, which a later look clears.
WAITING = "waiting: "
#: The waiting reason of a head whose contract run has not reported.
WAITING_CONTRACT = f"{WAITING}main's CI contract over its definitions "
#: The fenced block a red's output text carries while any of its reasons waits.
WAITING_FENCE = "merge-verdict-waiting"
#: Each gate of the verdict (rule 5b), by its run's path.
GATED: dict[str, workflows.Gate] = {g.path: g for g in workflows.GATES}
#: The waiting reason of a head whose gate run has not finished: then the gate's what and file.
WAITING_GATE = f"{WAITING}the head's "
#: The same, for a queue commit's gate run (the module's "A queue commit" rules, "Its gates").
WAITING_QUEUE_GATE = f"{WAITING}the queue commit's "
#: A trusted-run branch the old path left, older than this, is swept away.
SWEEP_AFTER = datetime.timedelta(days=1)
#: merge.yml's job that judges the run with main's verdict.py.
RESULTS_JOB = "results"
#: The artifacts each planned entry uploads: its record, the evidence a green names.
RECORD_PREFIX = "ci-record-"
API = "https://api.github.com"
_PER_PAGE = 100
_MAX_PAGES = 30
_SHA = re.compile(r"[0-9a-f]{40}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
_BODY_KEYS = frozenset(
    {"name", "head_sha", "status", "conclusion", "output", "details_url", "external_id"}
)

Get = merge_verdict.Get
#: ``post(path, body)``: the API's status and its decoded answer; status 0 is no answer.
Post = Callable[[str, Mapping[str, object]], tuple[int, object]]
#: ``api(method, path, body)``: the same, for any method; ``body`` None sends none.
Api = Callable[[str, str, "Mapping[str, object] | None"], tuple[int, object]]
#: ``query(text, variables)``: one GraphQL read's decoded answer; raises OSError for no answer.
Query = Callable[[str, Mapping[str, object]], Any]


class Unread(Exception):
    """An answer the API would not give, or gave in a shape this does not read."""


class Infrastructure(Unread):
    """A read the API refused or did not answer on each of its reader's tries: red, named as
    infrastructure rather than unread, and never a wait."""


def _read(get: Get, path: str) -> Any:
    try:
        return get(path)
    except merge_verdict.ApiUnavailable as exc:
        detail = str(exc).removeprefix("infrastructure: ")
        raise Infrastructure(f"infrastructure: GET {path}: {detail}") from exc
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise Unread(f"GET {path}: {exc}") from exc


#: A read whose answer is its sha's for good: a blob, a tree (recursive or not), a commit, or the
#: comparison of two commits named by their shas.
_BY_SHA = re.compile(
    r"/repos/[^/]+/[^/]+/(?:git/(?:blobs|trees)/[0-9a-f]{40}(?:\?recursive=1)?"
    r"|git/commits/[0-9a-f]{40}|compare/[0-9a-f]{40}\.\.\.[0-9a-f]{40})"
)


def content_addressed(get: Get) -> Get:
    """*get*, keeping each answer by sha once it is read (:data:`_BY_SHA`): one verdict reads each
    blob, tree, commit and two commits' comparison once, however many heads and trees share it.
    Nothing else is kept, a comparison against a branch included, and a read that failed is read
    again."""
    kept: dict[str, Any] = {}

    def read(path: str) -> Any:
        if not _BY_SHA.fullmatch(path):
            return get(path)
        if path not in kept:
            kept[path] = get(path)
        return kept[path]

    return read


def _unread(exc: Exception) -> str:
    """A red's reason for an answer this could not read: an infrastructure one says so itself."""
    return str(exc) if isinstance(exc, Infrastructure) else f"unread: {exc}"


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _pages(get: Get, path: str, key: str) -> list[Mapping[str, Any]]:
    """Every item of a paged listing, against the count its first page gives."""
    items: list[Mapping[str, Any]] = []
    total: int | None = None
    joiner = "&" if "?" in path else "?"
    for page in range(1, _MAX_PAGES + 1):
        answer = _read(get, f"{path}{joiner}per_page={_PER_PAGE}&page={page}")
        count = _int(answer.get("total_count")) if isinstance(answer, Mapping) else None
        batch = answer.get(key) if isinstance(answer, Mapping) else None
        if count is None or not isinstance(batch, list):
            raise Unread(f"{path} gave no count or no {key}")
        if total is None:
            total = count
        elif count != total:
            raise Unread(f"{path}'s count changed between pages")
        if not all(isinstance(item, Mapping) for item in batch):
            raise Unread(f"one of {path}'s {key} is not an object")
        items += batch
        if len(items) > total:
            raise Unread(f"{path} gave more {key} than its count")
        if len(items) == total:
            return items
        if not batch:
            raise Unread(f"{path} counted {total} {key} but gave {len(items)}")
    raise Unread(f"{path} has more than {_MAX_PAGES} pages")


# ── The run ───────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Run:
    id: int
    attempt: int
    head_sha: str
    event: str
    url: str
    #: The branch the run was dispatched on.
    branch: str = ""
    #: The pull request of this repository the run lists with the run's head as its head, for
    #: the retry note (0.4.0 A5); None for a run that lists none (a fork's, a dispatch, a queue's).
    pull: int | None = None
    #: The login of the head repository's owner: with :attr:`branch`, how the sign-off rule finds a
    #: fork's pull request, which GitHub lists on none of its runs (:func:`judged_pull`).
    head_owner: str = ""
    #: The base of each open pull request the run lists with its head that is not into main (an
    #: unreadable base is not main's). Its run is built on that base, and the verdict is read on
    #: the head they share, so while one is open no run of the head is green (:func:`judged_pull`).
    elsewhere: tuple[str, ...] = ()


def read_run(get: Get, repo: str, run_id: int) -> Run | str:
    """The merge.yml run that brings a verdict, or why this run brings none (rule 1)."""
    run = _read(get, f"/repos/{repo}/actions/runs/{run_id}")
    if not isinstance(run, Mapping):
        raise Unread(f"run {run_id} is not an object")
    repository = run.get("repository")
    owner = repository.get("full_name") if isinstance(repository, Mapping) else None
    if owner != repo:
        return f"run {run_id} is of {owner!r}, not {repo}"
    if run.get("path") != MERGE_WORKFLOW:
        return f"run {run_id} is of {run.get('path')!r}, not {MERGE_WORKFLOW}"
    if run.get("event") not in JUDGED_EVENTS:
        return f"run {run_id} is a {run.get('event')!r} run, which judges no pull request"
    if run.get("status") != "completed":
        return f"run {run_id} is {run.get('status')!r}, not completed"
    head, attempt = run.get("head_sha"), _int(run.get("run_attempt"))
    if not isinstance(head, str) or not _SHA.fullmatch(head) or attempt is None or attempt < 1:
        raise Unread(f"run {run_id} names no head or no attempt")
    branch = str(run.get("head_branch") or "")
    if run.get("event") == "workflow_dispatch" and branch.startswith(TRUSTED_PREFIX):
        return f"run {run_id} is a trusted run of the old path, which #4584 step 4 replaced"
    if run.get("event") == QUEUE_EVENT and not QUEUE_BRANCH.fullmatch(branch):
        return f"run {run_id} is a queue run on {branch!r}, which names no entry of main's queue"
    event, url = str(run.get("event")), str(run.get("html_url") or "")
    pulls = run.get("pull_requests")
    # GitHub lists each open pull request whose head is the run's, whatever its base, and lists
    # them only by the head: which of them started this run, it does not say.
    listed = [
        p
        for p in (pulls if isinstance(pulls, list) else [])
        if isinstance(p, Mapping)
        and isinstance(p.get("head"), Mapping)
        and p["head"].get("sha") == head
    ]
    numbers = [_int(p.get("number")) for p in listed if _base_ref(p) == "main"]
    elsewhere = tuple(sorted({_base_ref(p) or "an unread base" for p in listed} - {"main"}))
    pull = numbers[0] if len(numbers) == 1 and numbers[0] else None
    head_repository = run.get("head_repository")
    owner_of = head_repository.get("owner") if isinstance(head_repository, Mapping) else None
    head_owner = str(owner_of.get("login") or "") if isinstance(owner_of, Mapping) else ""
    return Run(run_id, attempt, head, event, url, branch, pull, head_owner, elsewhere)


def _base_ref(pull: Mapping[str, Any]) -> str:
    """The branch a listed pull request is into, or "" when the listing names none."""
    base = pull.get("base")
    ref = base.get("ref") if isinstance(base, Mapping) else None
    return ref if isinstance(ref, str) else ""


def results_reasons(
    get: Get, repo: str, run: Run, *, excuse: bool = False
) -> tuple[list[str], list[str], list[str], int]:
    """Why the run's ``results`` are not green on every attempt (rule 4), the labels of the last
    attempt's ``results`` runner, the jobs no runner took that excused the first attempts' reds,
    and the last attempt excused (0 for none). Only with *excuse* (:func:`decide`'s runs: a pull
    request's or a dispatch's), and only before the run's last attempt, an attempt's ``failure``
    gives no reason when its jobs show it was red for jobs no runner took alone
    (:func:`untaken_only`), and every attempt before it was excused the same way: a later
    attempt's verdict judges those jobs. So attempts 1 to n may each be red only for runners that
    never came (#5848: #6209's macOS shards, untaken on attempts 1 to 3), and every attempt after
    n is held to ``success``; a red after a green attempt, or after any other red, stays red."""
    reasons: list[str] = []
    labels: list[str] = []
    excused: set[str] = set()
    through = 0
    for attempt in range(1, run.attempt + 1):
        jobs = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/{attempt}/jobs", "jobs")
        found = [j for j in jobs if j.get("name") == RESULTS_JOB]
        if len(found) != 1:
            reasons.append(f"attempt {attempt} has {len(found)} `{RESULTS_JOB}` jobs, not one")
            continue
        job = found[0]
        if job.get("status") != "completed":
            reasons.append(f"attempt {attempt}'s `{RESULTS_JOB}` is {job.get('status')!r}")
        elif job.get("conclusion") != "success":
            untaken = (
                untaken_only(get, repo, run, jobs, job, attempt)
                if excuse
                and through == attempt - 1
                and attempt < run.attempt
                and job.get("conclusion") == "failure"
                else []
            )
            if untaken:
                excused |= set(untaken)
                through = attempt
            else:
                reasons.append(f"attempt {attempt}'s `{RESULTS_JOB}` is {job.get('conclusion')!r}")
        raw = job.get("labels")
        labels = [str(x) for x in raw] if isinstance(raw, list) else []
    return reasons, labels, sorted(excused), through


def _first_attempts(through: int) -> str:
    """``attempt 1``, or ``attempts 1 to <through>``."""
    return "attempt 1" if through == 1 else f"attempts 1 to {through}"


def untaken_only(
    get: Get,
    repo: str,
    run: Run,
    jobs: list[Mapping[str, Any]],
    results: Mapping[str, Any],
    attempt: int = 1,
) -> list[str]:
    """The names of the attempt's jobs no runner took, when they are the whole of why its
    ``results`` is red; empty otherwise. The attempt's own listing is the proof: every job but
    ``results`` completed ``success`` or ``skipped``, or no runner took it
    (``verdict.never_acquired``, each job read by ``verdict.listed_job`` as the verdict reads it),
    at least one. Only then are ``results``' annotations read, and they must hold one notice titled
    ``verdict.NOT_ACQUIRED_NOTICE`` whose names, split on ``", "``, are exactly those jobs: the
    notice is main's verdict's word that nothing else was red. A listed job ``verdict.listed_job``
    refuses, two such notices, or annotations that cannot be read, are unread."""
    untaken: list[str] = []
    for item in jobs:
        if item is results:
            continue
        try:
            job = verdict.listed_job(
                dict(item), run_id=run.id, attempt=attempt, where=f"attempt {attempt}'s jobs"
            )
        except verdict.Refused as exc:
            raise Unread(str(exc)) from None
        if job.status == "completed" and job.conclusion in ("success", "skipped"):
            continue
        if not verdict.never_acquired(job):
            return []
        untaken.append(job.name)
    if not untaken:
        return []
    job_id = _int(results.get("id"))
    if job_id is None:
        raise Unread(f"attempt {attempt}'s `{RESULTS_JOB}` job has no id to read its notices from")
    notes = _all_pages(get, f"/repos/{repo}/check-runs/{job_id}/annotations")
    these = [
        n.get("message")
        for n in notes
        if n.get("title") == verdict.NOT_ACQUIRED_NOTICE and n.get("annotation_level") == "notice"
    ]
    if len(these) > 1:
        raise Unread(
            f"attempt {attempt}'s `{RESULTS_JOB}` writes {len(these)} notices of jobs no runner"
            " took,"
            " where main's verdict writes one"
        )
    if not these or not isinstance(these[0], str):
        return []
    if set(these[0].split(", ")) != set(untaken):
        return []
    return sorted(set(untaken))


def passed_flakes(get: Get, repo: str, run: Run) -> list[str]:
    """The tests the flake rule passed in the run, each as its ``results`` job names it: one
    ``::notice`` titled ``verdict.FLAKE_NOTICE`` per test, read from that job's annotations on
    every attempt. Names more than ``verdict.MAX_FLAKES`` on one attempt, a notice with no text,
    or annotations that cannot be read, are unread: the controller names what main's verdict
    passed, and a results job that says more is not main's verdict."""
    names: list[str] = []
    for attempt in range(1, run.attempt + 1):
        jobs = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/{attempt}/jobs", "jobs")
        found = [j for j in jobs if j.get("name") == RESULTS_JOB]
        job_id = _int(found[0].get("id")) if len(found) == 1 else None
        if job_id is None:
            raise Unread(f"attempt {attempt} has no one `{RESULTS_JOB}` job to read flakes from")
        notes = _all_pages(get, f"/repos/{repo}/check-runs/{job_id}/annotations")
        these = [
            n.get("message")
            for n in notes
            if n.get("title") == verdict.FLAKE_NOTICE and n.get("annotation_level") == "notice"
        ]
        if len(these) > verdict.MAX_FLAKES:
            raise Unread(
                f"attempt {attempt}'s `{RESULTS_JOB}` names {len(these)} flakes passed, more than"
                f" the {verdict.MAX_FLAKES} the flake rule passes"
            )
        if not all(isinstance(m, str) and m.strip() for m in these):
            raise Unread(f"attempt {attempt}'s `{RESULTS_JOB}` names a flake passed with no test")
        names += [str(m).strip() for m in these]
    return names


#: The most of one flake's name a green title holds: the summary holds it whole.
_FLAKE_TITLE_CHARS = 120


def flakes_note(names: list[str]) -> str:
    """The green title's note of the flakes it passed: empty for none."""
    if not names:
        return ""
    short = [
        n if len(n) <= _FLAKE_TITLE_CHARS else n[: _FLAKE_TITLE_CHARS - 1] + "…" for n in names
    ]
    return f" · passed {len(names)} flake{'s' if len(names) > 1 else ''}: {'; '.join(short)}"


# ── The trees ─────────────────────────────────────────────────────────────────────────────────


def api_tree(get: Get, repo: str, commit: str) -> tuple[str, trust.Tree]:
    """The commit's tree id and its tree, read from the API: every path but the trees, as
    ``git ls-tree -r`` lists them, and each regular file's text read on demand."""
    answer = _read(get, f"/repos/{repo}/git/commits/{commit}")
    tree = answer.get("tree") if isinstance(answer, Mapping) else None
    oid = tree.get("sha") if isinstance(tree, Mapping) else None
    if not isinstance(oid, str) or not _SHA.fullmatch(oid):
        raise Unread(f"commit {commit} names no tree")
    listing = _read(get, f"/repos/{repo}/git/trees/{oid}?recursive=1")
    if not isinstance(listing, Mapping) or listing.get("truncated") is not False:
        raise Unread(f"the tree of {commit} is truncated or unreadable, so a path may be unseen")
    entries = listing.get("tree")
    if not isinstance(entries, list):
        raise Unread(f"the tree of {commit} lists no paths")
    blobs: dict[str, trust.Entry] = {}
    for item in entries:
        if not isinstance(item, Mapping):
            raise Unread(f"one path of {commit}'s tree is not an object")
        path, mode, kind, sha = (item.get(k) for k in ("path", "mode", "type", "sha"))
        if kind == "tree":
            continue
        if not all(isinstance(v, str) and v for v in (path, mode, sha)) or kind not in (
            "blob",
            "commit",
        ):
            raise Unread(f"a path of {commit}'s tree has no path, mode or object")
        blobs[str(path)] = trust.Entry(mode=str(mode), oid=str(sha))
    texts: dict[str, str] = {}

    def read(entry: trust.Entry) -> str:
        if entry.oid not in texts:
            blob = _read(get, f"/repos/{repo}/git/blobs/{entry.oid}")
            content = blob.get("content") if isinstance(blob, Mapping) else None
            if not isinstance(content, str) or blob.get("encoding") != "base64":
                raise Unread(f"blob {entry.oid} has no base64 content")
            try:
                texts[entry.oid] = base64.b64decode(content).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError) as exc:
                raise Unread(f"blob {entry.oid} is not UTF-8 text: {exc}") from exc
        return texts[entry.oid]

    return oid, trust.Tree(blobs=blobs, read=read)


def main_tip(get: Get, repo: str) -> str:
    ref = _read(get, f"/repos/{repo}/git/ref/heads/main")
    obj = ref.get("object") if isinstance(ref, Mapping) else None
    sha = obj.get("sha") if isinstance(obj, Mapping) else None
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise Unread("main names no commit")
    return sha


def behind_by(get: Get, repo: str, base: str, head: str) -> int:
    answer = _read(get, f"/repos/{repo}/compare/{base}...{head}")
    count = _int(answer.get("behind_by")) if isinstance(answer, Mapping) else None
    if count is None or count < 0:
        raise Unread(f"the comparison of {head} with main gives no count")
    return count


def queue_live(get: Get, repo: str) -> bool:
    """Whether main's rules queue its merges: a ``merge_queue`` rule among the rules that apply to
    main. Read from the rules themselves, so it is true exactly when GitHub queues them. An answer
    this cannot read is no: rule 3 then holds, the stricter reading."""
    try:
        rules = _read(get, f"/repos/{repo}/rules/branches/main?per_page={_PER_PAGE}")
    except Unread:
        return False
    return isinstance(rules, list) and any(
        isinstance(r, Mapping) and r.get("type") == "merge_queue" for r in rules
    )


def merge_base(get: Get, repo: str, base: str, head: str) -> str:
    """The commit a head was built on: its merge base with ``base``, as the comparison names it."""
    answer = _read(get, f"/repos/{repo}/compare/{base}...{head}")
    found = answer.get("merge_base_commit") if isinstance(answer, Mapping) else None
    sha = found.get("sha") if isinstance(found, Mapping) else None
    if not isinstance(sha, str) or not _SHA.fullmatch(sha):
        raise Unread(f"the comparison of {head} with main names no merge base")
    return sha


def evidence(get: Get, repo: str, run: Run) -> dict[str, str]:
    """Each ``ci-record-*`` artifact of the run, by name, to the digest the API reports."""
    found: dict[str, str] = {}
    for item in _pages(get, f"/repos/{repo}/actions/runs/{run.id}/artifacts", "artifacts"):
        name, digest = item.get("name"), item.get("digest")
        if not isinstance(name, str) or not name.startswith(RECORD_PREFIX):
            continue
        if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
            raise Unread(f"artifact {name} reports no sha256 digest")
        if found.setdefault(name, digest) != digest:
            raise Unread(f"artifact {name} is listed twice with two digests")
    return found


# ── The decision ──────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Posting:
    """The one check run a run's verdict posts."""

    head_sha: str
    conclusion: str
    output: Mapping[str, str]
    details_url: str
    external_id: str
    #: ``completed``, or ``in_progress`` for an in-place rerun's note (#5809), which has no
    #: conclusion: main's merge queue keeps an entry whose required check has none.
    status: str = "completed"

    def body(self) -> dict[str, object]:
        body: dict[str, object] = {
            "name": merge_verdict.CHECK_NAME,
            "head_sha": self.head_sha,
            "status": self.status,
            "output": dict(self.output),
            "details_url": self.details_url,
            "external_id": self.external_id,
        }
        if self.status == "completed":
            body["conclusion"] = self.conclusion
        return body


@dataclass(frozen=True)
class Outcome:
    """What a Merge run's completion does: the check run to post, on the head it judges; the
    head whose contract run is started, and on which commit of ``main``; and the contract
    branch to delete once its verdict is posted. ``why`` says why nothing is posted."""

    posting: Posting | None = None
    why: str = ""
    dispatch: str | None = None
    base: str | None = None
    cleanup: str | None = None
    #: Whether the run that gave it also judges again a few waiting heads: a Merge run's
    #: completion only (:func:`judge`, :data:`WAITING_PER_RUN`).
    sweep: bool = False
    #: The queue commit's run whose failed jobs rerun in place, its note posted (#5809): the
    #: poster's ``rerun`` job takes it (:func:`rerun_in_place`).
    rerun: int | None = None


@dataclass(frozen=True)
class Queue:
    """What judging under main's merge queue needs beyond the REST reads: the queue's one read,
    the App whose verdicts count, and whether main's rules queue its merges (:func:`queue_live`,
    which drops rule 3 for a pull request's head)."""

    query: Query
    app: int
    live: bool = False


def _red(
    run: Run,
    reasons: list[str],
    head: str,
    moved: list[Moved] | None = None,
    retried: Retry | str | None = None,
    detail: list[str] | None = None,
) -> Posting:
    note = [f"- {moved_note(moved)}"] if moved else []
    if isinstance(retried, Retry):
        note += [f"- {line}" for line in retried.lines()]
    elif retried:
        note.append(f"- retries not counted: {retried}")
    summary = "\n".join(
        ["This head's merge verdict is red:", "", *[f"- {r}" for r in reasons], *note]
        + [*(detail or []), ""]
        + [f"From Merge run {run.url or run.id}, attempt {run.attempt}."]
    )
    label = f" ({retried.label()})" if isinstance(retried, Retry) else ""
    title = f"Red{label}: {reasons[0]}" + (f" ({moved_note(moved)})" if moved else "")
    output = {"title": title[:255], "summary": summary}
    waiting = [r for r in reasons if r.startswith(WAITING)]
    if waiting:
        # What it waits on, one per line: the sweep reads only the fence. A red for another
        # reason too is marked as well, so that once the wait ends its reasons are read again:
        # the fence goes with the last wait, so no head is judged again for ever.
        waits = [_fence_word(r) for r in waiting]
        output["text"] = f"```{WAITING_FENCE}\n" + "\n".join(sorted(set(waits))) + "\n```\n"
    return Posting(head, "failure", output, run.url, f"{run.id}/{run.attempt}")


def _fence_word(reason: str) -> str:
    """What a waiting reason waits on, as its fence names it: the contract, a gate's file, or
    CodeQL."""
    if reason.startswith(WAITING_CONTRACT):
        return "contract"
    for gate in workflows.GATES:
        for prefix in (WAITING_GATE, WAITING_QUEUE_GATE):
            if reason.startswith(f"{prefix}{gate.what} ({gate.file}) "):
                return gate.file
    return "codeql"


def _names(paths: list[str]) -> str:
    shown = ", ".join(f"`{p}`" for p in paths[:10])
    return shown + (f" and {len(paths) - 10} more" if len(paths) > 10 else "")


@dataclass(frozen=True)
class Contract:
    """A run of main's contract over a head's definitions."""

    id: int
    url: str
    status: str
    conclusion: str | None


def contract_run(get: Get, repo: str, head: str, base: str) -> Contract | None:
    """The newest run of ``contract.yml`` dispatched on the head's contract branch at ``base``,
    ``main``'s tip, and named for the head, in any state; None when there is none. Only such a
    run is ``main``'s workflow judging this head against the ``main`` it would land on: a run on
    the branch dispatched for another head is named for that head, and its job does not run."""
    branch = CONTRACT_PREFIX + head
    query = urllib.parse.urlencode(
        {"branch": branch, "event": "workflow_dispatch", "per_page": _PER_PAGE}
    )
    name = CONTRACT_WORKFLOW.rsplit("/", 1)[-1]
    answer = _read(get, f"/repos/{repo}/actions/workflows/{name}/runs?{query}")
    runs = answer.get("workflow_runs") if isinstance(answer, Mapping) else None
    if not isinstance(runs, list):
        raise Unread(f"{head}'s contract runs are not a list")
    ours = [
        r
        for r in runs
        if isinstance(r, Mapping)
        and r.get("path") == CONTRACT_WORKFLOW
        and r.get("event") == "workflow_dispatch"
        and r.get("head_branch") == branch
        and r.get("head_sha") == base
        and r.get("display_title") == CONTRACT_TITLE.format(head=head)
        and _int(r.get("id")) is not None
    ]
    if not ours:
        return None
    newest = max(ours, key=lambda r: int(r["id"]))
    run_id, attempt = int(newest["id"]), _int(newest.get("run_attempt"))
    if attempt is None or attempt < 1:
        raise Unread(f"contract run {run_id} names no attempt")
    # Its `contract` job's state, not the run's: the run's last job, `wake`, can fail after a
    # green contract, and a contract judged by the run would then read as failed.
    jobs = _pages(get, f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    found = [j for j in jobs if j.get("name") == CONTRACT_JOB]
    url = str(newest.get("html_url") or "")
    if not found and newest.get("status") != "completed":
        return Contract(run_id, url, str(newest.get("status")), None)
    if len(found) != 1:
        raise Unread(f"contract run {run_id} has {len(found)} `{CONTRACT_JOB}` jobs, not one")
    conclusion = found[0].get("conclusion")
    return Contract(
        run_id,
        url,
        str(found[0].get("status")),
        str(conclusion) if conclusion is not None else None,
    )


# ── The commit policy, judged by main's own check (#3908) ─────────────────────────────────────
#
# The sign-off rule's gate is main's code, never the head's. The poster runs main's
# ``scripts/check_commit_provenance.py`` itself, in pr mode, over the pull request's commits as the
# commits API lists them, so no git object and no file of the candidate is ever read. dco.yml runs
# the head's copy of the check under ``pull_request``, as feedback: its run counts for nothing here.

#: The checkout this module runs from. On the poster it is main's: merge-verdict.yml checks out the
#: default branch, and reads every file of the candidate through the API.
CHECKOUT = Path(__file__).resolve().parents[2]
#: Main's commit-policy check, which provenance.yml runs on main's pushes, and its MAINTAINERS.
PROVENANCE = CHECKOUT / "scripts" / "check_commit_provenance.py"
PROVENANCE_MAINTAINERS = CHECKOUT / "MAINTAINERS"
#: The commits API lists at most this many of a pull request's commits, and then stops paging.
_COMMITS_LISTED = 250
#: How many of the check's lines a red verdict's summary shows; the rest are counted.
POLICY_LINES = 40
#: What a red against the commit policy tells the contributor, short enough for a title.
POLICY_FIX = "the summary names each commit, the rule it breaks and the fix"
_CONTRIBUTING = "blob/main/CONTRIBUTING.md#developer-certificate-of-origin-dco"


@cache
def provenance() -> Any:
    """Main's commit-policy check, read from this checkout (:data:`PROVENANCE`)."""
    spec = importlib.util.spec_from_file_location("_check_commit_provenance", PROVENANCE)
    if spec is None or spec.loader is None:
        raise Unread(f"cannot read the commit-policy check at {PROVENANCE}")
    module = importlib.util.module_from_spec(spec)
    # A dataclass looks its module up in sys.modules while the class is built, so the module is
    # registered while it runs, and taken out again after.
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


def judged_pull(get: Get, repo: str, run: Run) -> Mapping[str, Any] | str:
    """The open pull request into main whose head is the run's head, read whole, or why there is
    not exactly one. A run of this repository's branch lists it (:attr:`Run.pull`). GitHub lists no
    pull request on a fork's run, so for one the open pull requests from the run's head branch are
    read: the branch and its owner are the fork's to name, so they only find candidates, and each
    is kept only if its head is the run's. None, or more than one, is a red, never a pass.

    So is an open pull request into another base with the run's head (:attr:`Run.elsewhere`, and
    for a fork's run the listing's own): GitHub does not say which pull request started a run, its
    run is built on that base, and the verdict is read on the head the two share."""
    head = run.head_sha
    elsewhere = set(run.elsewhere)
    numbers: list[int] = []
    if run.pull is not None:
        numbers = [run.pull]
    elif not elsewhere and (not run.head_owner or not run.branch):
        return "the run names no head branch, so no pull request's commits are checked"
    elif run.head_owner and run.branch:
        query = urllib.parse.urlencode(
            {"state": "open", "head": f"{run.head_owner}:{run.branch}", "per_page": _PER_PAGE}
        )
        listed = _read(get, f"/repos/{repo}/pulls?{query}")
        if not isinstance(listed, list):
            raise Unread(f"the open pull requests from {head}'s branch are not a list")
        for item in listed:
            number = _int(item.get("number")) if isinstance(item, Mapping) else None
            found = item.get("head") if isinstance(item, Mapping) else None
            if not (number and isinstance(found, Mapping) and found.get("sha") == head):
                continue
            if _base_ref(item) == "main":
                numbers.append(number)
            else:
                elsewhere.add(_base_ref(item) or "an unread base")
        numbers = sorted(set(numbers))
    if elsewhere:
        return (
            f"an open pull request into {', '.join(sorted(elsewhere))} has this head too, and"
            " GitHub does not say which of them started this run, which would then be built on"
            " that base and not on main: close it, or give it a head of its own"
        )
    if len(numbers) != 1:
        return (
            f"{len(numbers)} open pull requests into main have this head, not one, so its commits"
            " are not checked against the commit policy"
        )
    pull = _read(get, f"/repos/{repo}/pulls/{numbers[0]}")
    if not isinstance(pull, Mapping):
        raise Unread(f"pull request #{numbers[0]} is not an object")
    found, base = pull.get("head"), pull.get("base")
    base_repo = base.get("repo") if isinstance(base, Mapping) else None
    if (
        pull.get("state") != "open"
        or not isinstance(found, Mapping)
        or found.get("sha") != head
        or not isinstance(base, Mapping)
        or base.get("ref") != "main"
        or not isinstance(base_repo, Mapping)
        or base_repo.get("full_name") != repo
    ):
        return (
            f"pull request #{numbers[0]} is not open into main with this head now, so its commits"
            " are not checked against the commit policy"
        )
    return pull


@dataclass(frozen=True)
class Policy:
    """Main's commit-policy check over a pull request's commits and its title: why it is red, and
    the check's own lines (``<sha> rule <n> <what was found>``) for the summary."""

    reasons: list[str]
    lines: list[str] = field(default_factory=list)
    rules: frozenset[int] = frozenset()
    commits: int = 0


def policy_reading(get: Get, repo: str, run: Run) -> Policy:
    """Rules 1, 3 and 5 of main's check (:data:`PROVENANCE`), pr mode, with main's MAINTAINERS,
    over the commits of the head's pull request (:func:`judged_pull`) and its title. The list must
    hold the pull request's own count and end at the run's head, as the check requires, so a push
    between the reads, or a pull request longer than the API lists, is red."""
    found = judged_pull(get, repo, run)
    if isinstance(found, str):
        return Policy([found])
    number, count, title = _int(found.get("number")), _int(found.get("commits")), found.get("title")
    if number is None or count is None or count < 1 or not isinstance(title, str):
        raise Unread(f"pull request {number} gives no commit count or no title")
    pages: list[Any] = []
    listed = 0
    for page in range(1, _COMMITS_LISTED // _PER_PAGE + 2):
        answer = _read(
            get, f"/repos/{repo}/pulls/{number}/commits?per_page={_PER_PAGE}&page={page}"
        )
        if not isinstance(answer, list):
            raise Unread(f"pull request #{number}'s commits are not a list")
        pages.append(answer)
        listed += len(answer)
        if listed >= count or len(answer) < _PER_PAGE:
            break
    check = provenance()
    try:
        maintainers = check.read_maintainers(PROVENANCE_MAINTAINERS)
        commits = check.commits_from_api(
            "\n".join(json.dumps(p) for p in pages), count, run.head_sha
        )
    except check.Unusable as exc:
        why = f"the head's commits could not be checked against the commit policy: {exc}"
        return Policy([why])
    lines = [
        f"pull-request rule 5 {what}"
        for what in check.rule_5_no_skip_marker(title, "the pull request's title")
    ]
    lines += check.check(commits, maintainers, "pr")
    if not lines:
        return Policy([], commits=len(commits))
    rules = frozenset(int(line.split(" ")[2]) for line in lines)
    named = ", ".join(str(r) for r in sorted(rules))
    return Policy(
        [
            f"the head's commits break the commit policy (rule {named}), by main's check:"
            f" {POLICY_FIX}"
        ],
        lines,
        rules,
        len(commits),
    )


def policy_detail(policy: Policy, repo: str) -> list[str]:
    """A red's summary lines for the commit policy: the check's lines in a fence one backtick
    longer than any run in them, so no commit text can close it, at most :data:`POLICY_LINES` of
    them, and the fix for each rule they break."""
    if not policy.lines:
        return []
    out = _fenced(
        "Each commit that breaks the commit policy, with the rule it breaks and what was found:",
        policy.lines,
        POLICY_LINES,
    )
    if 1 in policy.rules:
        out.append(
            "- Rule 1, a `Signed-off-by` that matches its author on every commit: sign them off"
            " with `git rebase --signoff origin/main` (or `git commit --amend --signoff --no-edit`"
            " for the last one), and push again with `git push --force-with-lease`. A merge commit"
            " from GitHub's Update branch has no sign-off: update with rebase instead."
        )
    if 3 in policy.rules:
        out.append(
            "- Rule 3, no co-author, tool or session trailer on a maintainer's commit: take the"
            " line out of the message (`git rebase -i origin/main`, then `reword`), and push"
            " again with `git push --force-with-lease`."
        )
    if 5 in policy.rules:
        out.append(
            "- Rule 5, no marker that would start no workflow run: take it out of the title, or"
            " reword the commit and push again."
        )
    out.append(f"More: [CONTRIBUTING.md](https://github.com/{repo}/{_CONTRIBUTING}).")
    return out


def _fenced(intro: str, lines: list[str], cap: int) -> list[str]:
    """*lines*, which hold the head's text, as a summary shows them: in a fence one backtick longer
    than any run in them, so none can close it, at most *cap* of them and the rest counted."""
    shown = lines[:cap]
    longest = max((len(r) for r in re.findall(r"`+", "\n".join(shown))), default=0)
    bar = "`" * max(3, longest + 1)
    more = len(lines) - len(shown)
    return [
        "",
        intro,
        "",
        f"{bar}text",
        *shown,
        bar,
        *([f"and {more} more"] if more else []),
        "",
    ]


# ── The dependency review, judged by main's own read ──────────────────────────────────────────
#
# The poster reads the comparison the dependency-review action reads, the dependency graph's, and
# judges it by the action's rule with core's settings, its defaults: an added package version with
# a known vulnerability of any severity, in the runtime scope, is red. Every scope but development
# counts, one the graph does not know or a new one included, so a gap in the graph fails closed.
# dependency-review.yml runs the head's copy of the action under ``pull_request``, as feedback: its
# run counts for nothing here.

#: How many of the review's lines a red verdict's summary shows; the rest are counted.
REVIEW_LINES = 40
#: What a red against the dependency review tells the contributor, short enough for a title.
REVIEW_FIX = "the summary names each package, where it is added and its advisories"
#: The one scope the review lets through. The action's default fails on the runtime scope alone, and
#: the graph's only other known scope is development: any other value, unknown or new, counts.
_REVIEW_SKIPS = frozenset({"development"})


def _flat(text: object, limit: int = 160) -> str:
    """*text* on one line: every control, format and line-separator character a space, runs of
    whitespace one space, and at most *limit* characters. A package's name and its manifest's
    path are the head's to write."""
    spaced = "".join(
        (
            " "
            if unicodedata.category(ch)[0] == "C" or unicodedata.category(ch) in ("Zl", "Zp")
            else ch
        )
        for ch in str(text)
    )
    flat = " ".join(spaced.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


@dataclass(frozen=True)
class Review:
    """Main's dependency review of a head: why it is red, its lines for the summary (each added
    package version with a known vulnerability), and how many changes the comparison held."""

    reasons: list[str]
    lines: list[str] = field(default_factory=list)
    changes: int = 0


def review_reading(get: Get, repo: str, base: str, head: str) -> Review:
    """The dependency graph's comparison of main's tip *base* with *head*, both by sha, three
    dots, so from their merge base and of the head's own changes alone, judged by the action's
    rule (:data:`_REVIEW_SKIPS`). An answer that is not a list of entries each naming its change,
    scope and vulnerabilities is unread, so red: a 404 (the graph off, or not yet built for the
    head) included, never read as no change."""
    answer = _read(get, f"/repos/{repo}/dependency-graph/compare/{base}...{head}")
    if not isinstance(answer, list):
        raise Unread(f"the dependency comparison {base}...{head} is not a list")
    lines: list[str] = []
    for item in answer:
        kind = item.get("change_type") if isinstance(item, Mapping) else None
        scope = item.get("scope") if isinstance(item, Mapping) else None
        found = item.get("vulnerabilities") if isinstance(item, Mapping) else None
        if not isinstance(kind, str) or not isinstance(scope, str) or not isinstance(found, list):
            raise Unread(
                f"an entry of the dependency comparison {base}...{head} names no change, scope"
                " or vulnerabilities"
            )
        if kind != "added" or not found or scope in _REVIEW_SKIPS:
            continue
        ids = sorted(
            {_flat(v.get("advisory_ghsa_id") or "", 40) for v in found if isinstance(v, Mapping)}
            - {""}
        )
        where = (
            f"{_flat(item.get('ecosystem'), 40)} {_flat(item.get('name'))}"
            f" {_flat(item.get('version'), 80)} in {_flat(item.get('manifest'))}"
        )
        advisories = ", ".join(ids) if ids else f"{len(found)} advisories"
        named = "" if scope == "runtime" else f" (scope {_flat(scope, 40)})"
        lines.append(f"{where}: {advisories}{named}")
    if not lines:
        return Review([], changes=len(answer))
    return Review(
        [
            f"the head adds {len(lines)} package version(s) with a known vulnerability, by main's"
            f" dependency review: {REVIEW_FIX}"
        ],
        lines,
        len(answer),
    )


def review_detail(review: Review) -> list[str]:
    """A red's summary lines for the dependency review (:func:`_fenced`), and the fix."""
    if not review.lines:
        return []
    return [
        *_fenced(
            "Each package version the head adds with a known vulnerability, where it is added and"
            " its advisories:",
            review.lines,
            REVIEW_LINES,
        ),
        "- Move each to a version with no known advisory, or drop it, and push again.",
    ]


def queue_message_reasons(get: Get, repo: str, sha: str) -> list[str]:
    """Rule 5 of main's check on the queue commit's own message, which is the commit that lands.
    A pull request's title can change after its head's verdict, and the queue builds its message
    from the title then, so a marker that would start no run on main is stopped here."""
    commit = _read(get, f"/repos/{repo}/git/commits/{sha}")
    message = commit.get("message") if isinstance(commit, Mapping) else None
    if not isinstance(message, str):
        raise Unread(f"commit {sha} gives no message")
    return [
        f"{what}: take it out of the pull request's title and description, and queue it again"
        for what in provenance().rule_5_no_skip_marker(message, "the queue commit's message")
    ]


@dataclass(frozen=True)
class Gates:
    """What the head's gate runs say (rule 5b): every reason one is not green; of those, each red
    that is flake-class, with why (every red job of its gate cancelled or failed at a step that
    fetches only outside inputs); each passed gate's runs, by file; and the summary's line for
    each gate that passed or was not expected."""

    reasons: list[str]
    outside: list[tuple[str, str]]
    passed: dict[str, str]
    lines: list[str]


def changed_paths(base_tree: trust.Tree, head_tree: trust.Tree) -> list[str]:
    """Every path whose entry differs between the trees, or that one side has and the other not:
    read from the two trees, so with no cap on how many."""
    paths = set(base_tree.blobs) | set(head_tree.blobs)
    return sorted(p for p in paths if base_tree.blobs.get(p) != head_tree.blobs.get(p))


#: GitHub's bound on a job that names no ``timeout-minutes``, in minutes.
JOB_MINUTES = 360
#: Where a repository's own actions live: a gate's step that uses one runs the head's copy.
LOCAL_ACTIONS = ".github/actions/"


def gate_filter(tree: trust.Tree, gate: workflows.Gate) -> tuple[list[str], dict[str, int]]:
    """Main's copy of the gate's ``pull_request`` paths, and each of the gate's jobs' bound
    (its ``timeout-minutes``, :data:`JOB_MINUTES` when it names none), read from main's tree:
    unread when main has no such workflow, its filter is one :func:`workflows.pull_request_paths`
    refuses, or a bound is not a whole number of minutes from 1."""
    entry = tree.blobs.get(gate.path)
    if entry is None:
        raise Unread(f"main has no {gate.path}, which tools/ci's GATES names")
    # Imported here, as trust.py does: only reading a workflow needs PyYAML.
    import yaml

    try:
        doc = yaml.safe_load(tree.read(entry))
    except yaml.YAMLError as exc:
        raise Unread(f"main's {gate.file} is not YAML: {exc}") from exc
    try:
        patterns = workflows.pull_request_paths(doc)
    except ValueError as exc:
        raise Unread(f"main's {gate.file} {exc}") from exc
    jobs = doc.get("jobs") if isinstance(doc, Mapping) else None
    bounds: dict[str, int] = {}
    for name in gate.jobs:
        job = jobs.get(name) if isinstance(jobs, Mapping) else None
        minutes = job.get("timeout-minutes", JOB_MINUTES) if isinstance(job, Mapping) else None
        minutes = JOB_MINUTES if minutes is None else minutes
        if _int(minutes) is None or minutes < 1:
            raise Unread(
                f"main's {gate.file} bounds `{name}` by {minutes!r}, not a whole number of minutes"
            )
        bounds[name] = minutes
    return patterns, bounds


def gate_runs(
    get: Get, repo: str, head: str, gate: workflows.Gate, event: str = "pull_request"
) -> list[Mapping[str, Any]]:
    """Every *event* run (``pull_request``, or a queue commit's ``merge_group``) of the gate's
    workflow on *head*, oldest first: read by its path, its event and the head, so no other run
    stands in for one, and held to the listing's count."""
    query = urllib.parse.urlencode({"head_sha": head, "event": event})
    runs = _pages(get, f"/repos/{repo}/actions/workflows/{gate.file}/runs?{query}", "workflow_runs")
    if any(_int(r.get("id")) is None for r in runs):
        raise Unread(f"a run of {head}'s {gate.file} names no id")
    ours = [
        r
        for r in runs
        if r.get("path") == gate.path and r.get("event") == event and r.get("head_sha") == head
    ]
    return sorted(ours, key=lambda r: int(r["id"]))


def _red_step(job: Mapping[str, Any]) -> str:
    """The first step of a job that did not pass, or "" when it names none."""
    steps = job.get("steps")
    for step in steps if isinstance(steps, list) else []:
        if isinstance(step, Mapping) and step.get("conclusion") in ("failure", "timed_out"):
            return str(step.get("name") or "")
    return ""


def _job_time(job: Mapping[str, Any], field: str) -> datetime.datetime:
    """A job's ``started_at`` or ``completed_at``, as the jobs API writes it, with its zone."""
    text = job.get(field)
    try:
        when = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        when = None
    if when is None or when.tzinfo is None:
        raise Unread(f"job {job.get('id')} names no {field} with a zone: {text!r}")
    return when


def _ran(job: Mapping[str, Any]) -> bool:
    """Whether a runner took the job. One GitHub cancelled before any runner took it names no
    runner and no step, and its ``started_at`` is when it was queued, so its time is its wait."""
    return job.get("runner_id") not in (None, 0) or job.get("steps") != []


def _ran_to_bound(job: Mapping[str, Any], minutes: int) -> bool:
    """Whether a job ran for its whole bound. GitHub ends a job that reaches its
    ``timeout-minutes`` as ``cancelled``, as it ends one a newer run, a person or a lost runner
    cancels, so only its time tells them apart: a job whose start or end this cannot read is
    unread. A job cancelled before it started can end before its start: it did not. Only a job a
    runner took (:func:`_ran`) is timed: one cancelled in the queue names its wait."""
    elapsed = _job_time(job, "completed_at") - _job_time(job, "started_at")
    return elapsed.total_seconds() >= 60 * minutes


def _outside(gate: workflows.Gate, conclusion: object, step: str, own: bool) -> str:
    """Why a red job of the gate is flake-class, or "" when it is the change's own: a cancelled
    job, or one that failed at a step that fetches only outside inputs, unless the head changes
    what those steps run (*own*: the gate's workflow, or a local action), which the run takes from
    the head. A job that timed out is the change's own (:func:`_ran_to_bound`): its bound has wide
    headroom, so a hang is the change's until shown otherwise."""
    if conclusion == "cancelled":
        return (
            f"the {gate.what} was cancelled (a newer run in {gate.file}'s concurrency group, a"
            " person, or a lost runner cancels it)"
        )
    if (
        conclusion == "failure"
        and not own
        and (step in gate.outside or step.startswith(workflows.OUTSIDE_PREFIXES))
    ):
        return f"the {gate.what} failed at `{step}`, a step that fetches only outside inputs"
    return ""


def _gate_run(
    get: Get,
    repo: str,
    gate: workflows.Gate,
    run: Mapping[str, Any],
    *,
    bounds: Mapping[str, int],
    own: bool = False,
    superseded: bool = False,
    queue: bool = False,
) -> list[tuple[str, str | None]]:
    """Why one gate run on the head (with *queue*, on a queue commit) is not green on every
    attempt, each with why it is flake-class ("" for the change's own, None for a reason that
    waits): the gate's jobs, each one ``success`` on every attempt; no other job red; and an
    attempt that ran no job (a run GitHub could not start, which posts no check run) red. A
    cancelled job that ran for its whole bound (*bounds*, main's) timed out, the change's own.

    A *superseded* run is an older one a newer run on the head cancelled. Only what that cancel
    did is set aside: its last attempt's cancelled jobs, the jobs that attempt never got to and
    its own conclusion. Every other red holds: a job that failed or timed out on any attempt, a
    cancelled job that names a step that failed (red at that step), and any red of an earlier
    attempt, so a close and a reopen never turn a red into a green. A job the cancel ended before
    it concluded is set aside whatever it was doing, so on that path the newer run on the head is
    what must pass."""
    run_id, url = int(run["id"]), str(run.get("html_url") or run["id"])
    waiting, whose = (
        (WAITING_QUEUE_GATE, "the queue commit's") if queue else (WAITING_GATE, "the head's")
    )
    if run.get("status") != "completed":
        wait = f"{waiting}{gate.what} ({gate.file}) is {run.get('status')!r}, not finished"
        return [(f"{wait}: run {url}", None)]
    attempts = _int(run.get("run_attempt"))
    if attempts is None or attempts < 1:
        raise Unread(f"{gate.file} run {run_id} names no attempt")
    reds: list[tuple[str, str | None]] = []

    def red(text: str, why: str = "") -> None:
        reds.append((f"{whose} {gate.what} ({gate.file}) is red: {text} (run {url})", why))

    for attempt in range(1, attempts + 1):
        cancelled_here = superseded and attempt == attempts
        jobs = _pages(get, f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
        if not jobs:
            if not cancelled_here:
                red(f"attempt {attempt} ran no job, and the run is {run.get('conclusion')!r}")
            continue
        for name in () if cancelled_here else gate.jobs:
            count = sum(1 for j in jobs if j.get("name") == name)
            if count != 1:
                red(f"attempt {attempt} has {count} `{name}` jobs, not one")
        for job in jobs:
            name, status, conclusion = (
                str(job.get("name") or ""),
                job.get("status"),
                job.get("conclusion"),
            )
            passed = conclusion == "success" or (
                name not in gate.jobs and conclusion in ("skipped", "neutral")
            )
            if status == "completed" and passed:
                continue
            if status != "completed":
                red(f"attempt {attempt}'s `{name}` is {status!r} in a completed run")
                continue
            bound = bounds.get(name, JOB_MINUTES)
            if conclusion == "cancelled" and _ran(job) and _ran_to_bound(job, bound):
                red(f"attempt {attempt}'s `{name}` timed out at its {bound} minutes")
                continue
            step = _red_step(job)
            if conclusion == "cancelled" and step:
                # It failed at a step before the cancel came: it is judged as that failure.
                conclusion = "failure"
            if conclusion == "cancelled" and cancelled_here:
                continue
            at = f" at `{step}`" if step else ""
            red(
                f"attempt {attempt}'s `{name}` is {conclusion!r}{at}",
                _outside(gate, conclusion, step, own),
            )
    if not reds and not superseded and run.get("conclusion") != "success":
        red(f"the run is {run.get('conclusion')!r}")
    return reds


def gate_reading(
    get: Get,
    repo: str,
    head: str,
    main_tree: trust.Tree,
    base_tree: trust.Tree,
    head_tree: trust.Tree,
) -> Gates:
    """The head's gates (rule 5b). Each gate's ``pull_request`` runs on the head are read always,
    one listing a gate, and every one must pass on every attempt, so a head whose own filter starts
    a run is held to it. Of a run a newer one on the head cancelled, only what the cancel did is
    set aside, never a red job (:func:`_gate_run`). Main's filter (*main_tree*'s copy) decides
    only whether no run is red: one is expected when a path the head changes against *base_tree*
    matches it. A head that changes a gate's workflow or a local action owns a red at a step that
    fetches outside inputs, since the run takes those steps from the head."""
    reasons: list[str] = []
    outside: list[tuple[str, str]] = []
    passed: dict[str, str] = {}
    lines: list[str] = []
    changed = changed_paths(base_tree, head_tree)
    for gate in workflows.GATES:
        patterns, bounds = gate_filter(main_tree, gate)
        hits = [p for p in changed if workflows.filter_matches(patterns, p)]
        own = any(p == gate.path or p.startswith(LOCAL_ACTIONS) for p in changed)
        runs = gate_runs(get, repo, head, gate)
        newest = int(runs[-1]["id"]) if runs else None
        superseded = {
            int(r["id"])
            for r in runs
            if r.get("conclusion") == "cancelled" and int(r["id"]) != newest
        }
        if not runs:
            if hits:
                reasons.append(
                    f"the head changes {_names(hits)}, which main's {gate.file} runs on, and has"
                    f" no {gate.what} ({gate.file}) run on pull_request: its own copy's filter may"
                    " miss it, and a diff of more than 300 files starts none"
                )
            else:
                lines.append(
                    f"no {gate.what} ({gate.file}) was expected: it changes no path main's"
                    f" {gate.file} runs on"
                )
            continue
        reds = [
            red
            for run in runs
            for red in _gate_run(
                get,
                repo,
                gate,
                run,
                bounds=bounds,
                own=own,
                superseded=int(run["id"]) in superseded,
            )
        ]
        if not reds:
            kept = [r for r in runs if int(r["id"]) not in superseded]
            urls = ", ".join(str(r.get("html_url") or r["id"]) for r in kept)
            passed[gate.file] = urls
            lines.append(f"its {gate.what} ({gate.file}) passed on every attempt: run {urls}")
            continue
        reasons += [reason for reason, _ in reds]
        if all(why for _, why in reds):
            outside += [(reason, str(why)) for reason, why in reds]
    return Gates(reasons, outside, passed, lines)


def starts_on_queue(tree: trust.Tree, gate: workflows.Gate, whose: str) -> bool:
    """Whether *tree*'s copy of the gate's workflow starts a run on ``merge_group``, the queue
    commit's event: unread when the tree has no such workflow or it is not YAML."""
    entry = tree.blobs.get(gate.path)
    if entry is None:
        raise Unread(f"{whose} has no {gate.path}, which tools/ci's GATES names")
    import yaml

    try:
        doc = yaml.safe_load(tree.read(entry))
    except yaml.YAMLError as exc:
        raise Unread(f"{whose} {gate.file} is not YAML: {exc}") from exc
    return QUEUE_EVENT in workflows.triggers(doc)


def queue_gate_reading(
    get: Get,
    repo: str,
    sha: str,
    main_tree: trust.Tree,
    queue_tree: trust.Tree,
) -> Gates:
    """A queue commit's gates (the module's "A queue commit" rules, "Its gates"). A gate's
    ``merge_group`` trigger takes no filter, so every gate runs on every queue commit: each gate's
    ``merge_group`` runs on *sha* are read, one listing a gate, and there must be one, every one
    passing on every attempt as a head's must (:func:`_gate_run`). Main's copy (*main_tree*'s) must
    start on ``merge_group``, or no queue commit is held to the gate: unread. With no run listed,
    a queue commit whose own copy starts none is red, and one whose copy does waits for its run.
    No red here is flake-class, not even one at a step that fetches only outside inputs: a queue
    commit's red excuses nothing."""
    reasons: list[str] = []
    passed: dict[str, str] = {}
    lines: list[str] = []
    for gate in workflows.GATES:
        _, bounds = gate_filter(main_tree, gate)
        if not starts_on_queue(main_tree, gate, "main"):
            raise Unread(
                f"main's {gate.file} starts no run on {QUEUE_EVENT}, so no queue commit is held"
                f" to its {gate.what}"
            )
        runs = gate_runs(get, repo, sha, gate, QUEUE_EVENT)
        if not runs:
            if starts_on_queue(queue_tree, gate, "the queue commit"):
                reasons.append(
                    f"{WAITING_QUEUE_GATE}{gate.what} ({gate.file}) has no {QUEUE_EVENT} run"
                    " listed yet"
                )
            else:
                reasons.append(
                    f"the queue commit's own {gate.file} starts no run on {QUEUE_EVENT}, so its"
                    f" {gate.what} never runs on the tree main would reach"
                )
            continue
        newest = int(runs[-1]["id"])
        superseded = {
            int(r["id"])
            for r in runs
            if r.get("conclusion") == "cancelled" and int(r["id"]) != newest
        }
        reds = [
            red
            for run in runs
            for red in _gate_run(
                get,
                repo,
                gate,
                run,
                bounds=bounds,
                superseded=int(run["id"]) in superseded,
                queue=True,
            )
        ]
        if reds:
            reasons += [reason for reason, _ in reds]
            continue
        kept = [r for r in runs if int(r["id"]) not in superseded]
        urls = ", ".join(str(r.get("html_url") or r["id"]) for r in kept)
        passed[gate.file] = urls
        lines.append(f"its {gate.what} ({gate.file}) passed on every attempt: run {urls}")
    return Gates(reasons, [], passed, lines)


def _all_pages(get: Get, path: str) -> list[Mapping[str, Any]]:
    """Every item of a listing that is a bare list, page by page until a short page."""
    found: list[Mapping[str, Any]] = []
    joiner = "&" if "?" in path else "?"
    for page in range(1, _MAX_PAGES + 1):
        batch = _read(get, f"{path}{joiner}per_page={_PER_PAGE}&page={page}")
        if not isinstance(batch, list) or not all(isinstance(i, Mapping) for i in batch):
            raise Unread(f"{path} is not a list of objects")
        found += batch
        if len(batch) < _PER_PAGE:
            return found
    raise Unread(f"{path} has more than {_MAX_PAGES} pages")


def codeql_languages(get: Get, repo: str) -> frozenset[str]:
    """The languages main's default-setup CodeQL analyses name (``/language:<name>``)."""
    analyses = _read(get, f"/repos/{repo}/code-scanning/analyses?ref=refs/heads/main&per_page=100")
    if not isinstance(analyses, list):
        raise Unread("main's code scanning analyses are not a list")
    languages = {
        str(a["category"]).removeprefix("/language:")
        for a in analyses
        if isinstance(a, Mapping)
        and a.get("analysis_key") == CODEQL_ANALYSIS
        and str(a.get("category", "")).startswith("/language:")
    }
    if not languages:
        raise Unread("main has no default-setup CodeQL analysis, so no language to require")
    return frozenset(languages)


@dataclass(frozen=True)
class Moved:
    """An alert the pull request seems to bring that is one main has, moved with its line: the
    same rule, the same path and the same source text (whitespace aside) at a new place."""

    number: int
    was: int
    rule: str
    path: str


@dataclass(frozen=True)
class CodeQL:
    """What CodeQL's analysis of the head says: why it does not pass, and the alerts that moved;
    of the reasons, each that is flake-class, with why (a language whose only analyses of the
    head errored on GitHub's side, which a new head analyses again)."""

    reasons: list[str]
    moved: list[Moved]
    outside: list[tuple[str, str]] = field(default_factory=list)


def _whole_lines(text: str, start: int, end: int) -> str | None:
    """Lines *start* to *end* (1-based, inclusive) of *text*, each with its whitespace read as one
    space and trimmed, or None if the file has no such lines."""
    lines = text.splitlines()
    if start < 1 or end < start or end > len(lines):
        return None
    return "\n".join(" ".join(line.split()) for line in lines[start - 1 : end])


def _file_at(get: Get, repo: str, path: str, sha: str) -> str:
    """A file's text at a commit, through the contents API (the blob, for a file too large for
    it). One that cannot be read is Unread: a pair is never made on a guess."""
    quoted = urllib.parse.quote(path)
    answer = _read(get, f"/repos/{repo}/contents/{quoted}?ref={sha}")
    if not isinstance(answer, Mapping) or answer.get("type") != "file":
        raise Unread(f"{path} at {sha} is not a file")
    content, encoding = answer.get("content"), answer.get("encoding")
    if encoding != "base64" or not content:
        blob = _read(get, f"/repos/{repo}/git/blobs/{answer.get('sha')}")
        content = blob.get("content") if isinstance(blob, Mapping) else None
        encoding = blob.get("encoding") if isinstance(blob, Mapping) else None
    if encoding != "base64" or not isinstance(content, str):
        raise Unread(f"{path} at {sha} has no base64 content")
    try:
        return base64.b64decode(content).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise Unread(f"{path} at {sha} is not UTF-8 text: {exc}") from exc


def _where(alert: Mapping[str, Any]) -> tuple[str, str, int, int, str] | None:
    """An alert's rule, path, lines and the commit its instance is at, or None for one that
    names no such place (it can pair with nothing)."""
    rule = alert.get("rule")
    instance = alert.get("most_recent_instance")
    location = instance.get("location") if isinstance(instance, Mapping) else None
    if not isinstance(rule, Mapping) or not isinstance(location, Mapping):
        return None
    rule_id, path = rule.get("id"), location.get("path")
    start, end = _int(location.get("start_line")), _int(location.get("end_line"))
    sha = instance.get("commit_sha") if isinstance(instance, Mapping) else None
    if not (isinstance(rule_id, str) and rule_id and isinstance(path, str) and path):
        return None
    if start is None or end is None or not isinstance(sha, str) or not _SHA.fullmatch(sha):
        return None
    return rule_id, path, start, end, sha


def _occurrences(text: str, block: str) -> int:
    """How many times *block*, whitespace-normalised whole lines, stands in *text*."""
    want = block.split("\n")
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return sum(lines[i : i + len(want)] == want for i in range(len(lines) - len(want) + 1))


#: The most files the compare API lists: past it, a file it leaves out may have changed.
_COMPARE_FILES = 300
_HUNK = re.compile(r"@@ -(?P<start>[0-9]+)(?:,[0-9]+)? \+[0-9]+(?:,[0-9]+)? @@")


def removed_lines(get: Get, repo: str, base: str, head: str, path: str) -> frozenset[int]:
    """The lines of *path* at *base* that the head removes or rewrites, read from
    ``compare/{base}...{head}``'s patch of the file: none for a file the compare does not list as
    changed. A file it lists with no patch (too large to show), or a compare that lists as many
    files as it can show and not this one, is unread: lines it cannot see are never taken as
    changed, nor as untouched."""
    answer = _read(get, f"/repos/{repo}/compare/{base}...{head}")
    files = answer.get("files") if isinstance(answer, Mapping) else None
    if not isinstance(files, list):
        raise Unread(f"the compare of {base}...{head} lists no files")
    listed = [f for f in files if isinstance(f, Mapping) and f.get("filename") == path]
    if not listed:
        if len(files) >= _COMPARE_FILES:
            raise Unread(f"the compare of {base}...{head} lists {len(files)} files, not {path}")
        return frozenset()
    patch = listed[0].get("patch")
    if not isinstance(patch, str) or not patch:
        raise Unread(f"the compare of {base}...{head} shows no patch of {path}")
    removed: set[int] = set()
    old: int | None = None
    for line in patch.splitlines():
        hunk = _HUNK.match(line)
        if hunk:
            old = int(hunk.group("start"))
        elif old is None or line.startswith("\\"):
            continue
        elif line.startswith("-"):
            removed.add(old)
            old += 1
        elif not line.startswith("+"):
            old += 1
    return frozenset(removed)


def changed_on_main(get: Get, repo: str, since: str, base: str, path: str) -> bool:
    """Whether main changed *path* between the commit a main alert names and main's tip, by
    ``compare/{since}...{base}``. A compare that lists as many files as it can show and not this
    one is unread."""
    answer = _read(get, f"/repos/{repo}/compare/{since}...{base}")
    files = answer.get("files") if isinstance(answer, Mapping) else None
    if not isinstance(files, list):
        raise Unread(f"the compare of {since}...{base} lists no files")
    if any(isinstance(f, Mapping) and f.get("filename") == path for f in files):
        return True
    if len(files) >= _COMPARE_FILES:
        raise Unread(f"the compare of {since}...{base} lists {len(files)} files, not {path}")
    return False


def moved_alerts(
    get: Get,
    repo: str,
    head: str,
    base: str,
    brought: list[Mapping[str, Any]],
    unreported: list[Mapping[str, Any]],
) -> tuple[list[Moved], list[str]]:
    """Each alert the pull request seems to bring that pairs, one to one, with an alert open on
    main and not reported on the pull request: the same rule id, the same path, and the same
    source lines at each one's location, whitespace read as one space. The pull request's alert is
    read at the head, main's at the main commit its instance names.

    The pull request's ref reports only the alerts in its diff, so "not reported" holds nearly all
    of main's alerts, not only those the pull request removed. A line that stands many times in a
    file (``os.path.isfile(path)``) would let a new copy pair with an untouched one, so the pairs
    of one rule, path and block are capped by what the head's file shows moved: no more than main's
    file holds that block, less the copies the head keeps outside its diff (the head's copies
    less its alerts on that block). And a main alert pairs only when the pull request took its
    lines away: each of its lines at its main commit is one the compare's patch of the file
    removes or rewrites (:func:`removed_lines`), so a new copy never pairs with an alert whose
    line still stands, however many unalerted copies the head took away. A re-indent or a move
    still pairs; a copy added beside one that stays is brought. Anything unpaired stays brought.

    The compare from a main alert's commit to the head also holds main's own commits since then,
    so the removal must be the pull request's: a main alert at a commit before main's tip *base*
    pairs only when main has not changed its file since (:func:`changed_on_main`). One whose file
    main changed pairs with nothing, and gives a reason that waits for main's CodeQL to analyse
    its tip; the pairs and those reasons are returned."""
    texts: dict[tuple[str, str], str] = {}

    def text_at(path: str, sha: str) -> str:
        if (path, sha) not in texts:
            texts[(path, sha)] = _file_at(get, repo, path, sha)
        return texts[(path, sha)]

    keys = {place[:2] for place in map(_where, brought) if place is not None}
    #: (rule, path, block) -> main's alerts on it, and the main commit they name.
    candidates: dict[tuple[str, str, str], list[int]] = {}
    main_sha: dict[tuple[str, str, str], str] = {}
    #: (rule, path, block) -> each of main's alerts on it, and its lines at its main commit.
    places: dict[tuple[str, str, str], dict[int, tuple[int, int]]] = {}
    gone: dict[tuple[str, str], frozenset[int]] = {}
    since: dict[tuple[str, str], bool] = {}
    waiting: list[str] = []

    def mains_own(path: str, sha: str) -> bool:
        """Whether main changed the file after *sha*, so a removal there may be main's."""
        if sha == base:
            return False
        if (path, sha) not in since:
            since[(path, sha)] = changed_on_main(get, repo, sha, base, path)
        return since[(path, sha)]

    def taken(path: str, sha: str, start: int, end: int) -> bool:
        if (path, sha) not in gone:
            gone[(path, sha)] = removed_lines(get, repo, sha, head, path)
        return all(line in gone[(path, sha)] for line in range(start, end + 1))

    for alert in unreported:
        place, number = _where(alert), _int(alert.get("number"))
        if place is None or number is None or place[:2] not in keys:
            continue
        rule_id, path, start, end, sha = place
        block = _whole_lines(text_at(path, sha), start, end)
        if block is None:
            continue
        key = (rule_id, path, block)
        if main_sha.setdefault(key, sha) != sha:
            raise Unread(f"main's {rule_id} alerts on one line of {path} name two commits")
        candidates.setdefault(key, []).append(number)
        places.setdefault(key, {})[number] = (start, end)
    seeming: dict[tuple[str, str, str], list[int]] = {}
    for alert in sorted(brought, key=lambda a: _int(a.get("number")) or 0):
        place, number = _where(alert), _int(alert.get("number"))
        if place is None or number is None:
            continue
        rule_id, path, start, end, sha = place
        if not any(k[:2] == (rule_id, path) for k in candidates):
            continue
        if sha != head:
            raise Unread(f"alert #{number}'s instance on the pull request is at {sha}, not {head}")
        block = _whole_lines(text_at(path, head), start, end)
        if block is not None and (rule_id, path, block) in candidates:
            seeming.setdefault((rule_id, path, block), []).append(number)
    moved: list[Moved] = []
    for key, numbers in sorted(seeming.items()):
        rule_id, path, block = key
        on_main = _occurrences(text_at(path, main_sha[key]), block)
        on_head = _occurrences(text_at(path, head), block)
        allowed = on_main - (on_head - len(numbers))
        sha = main_sha[key]
        if mains_own(path, sha):
            reason = f"{WAITING}main's CodeQL has not analysed its tip's change to {path}"
            if reason not in waiting:
                waiting.append(reason)
            continue
        left = [n for n in sorted(candidates[key]) if taken(path, sha, *places[key][n])]
        pairs = zip(numbers, left)
        moved += [Moved(n, was, rule_id, path) for n, was in list(pairs)[: max(allowed, 0)]]
    return sorted(moved, key=lambda m: m.number), waiting


def moved_note(moved: list[Moved]) -> str:
    """The moved pairs, as a verdict's title and summary name them."""
    pairs = ", ".join(f"#{m.number} (was #{m.was})" for m in moved)
    return f"{len(moved)} CodeQL alerts moved with their lines, not brought: {pairs}"


def codeql_reasons(get: Get, repo: str, head: str, base: str) -> list[str]:
    """Why CodeQL's analysis of the head does not pass (rule 6), or nothing."""
    return codeql_reading(get, repo, head, base).reasons


def codeql_reading(get: Get, repo: str, head: str, base: str) -> CodeQL:
    """Why CodeQL's analysis of the head does not pass (rule 6), and the alerts that moved;
    *base* is main's tip, which the head is judged against."""
    query = urllib.parse.urlencode({"head_sha": head, "per_page": _PER_PAGE})
    answer = _read(get, f"/repos/{repo}/actions/runs?{query}")
    runs = answer.get("workflow_runs") if isinstance(answer, Mapping) else None
    if not isinstance(runs, list):
        raise Unread(f"{head}'s runs are not a list")
    ours = [
        r
        for r in runs
        if isinstance(r, Mapping)
        and str(r.get("path", "")).startswith(CODEQL_WORKFLOW)
        and r.get("head_sha") == head
        and _int(r.get("id")) is not None
    ]
    if not ours:
        return CodeQL([f"{WAITING}CodeQL has not analysed the head yet"], [])
    newest = max(ours, key=lambda r: int(r["id"]))
    if newest.get("status") != "completed":
        status = newest.get("status")
        return CodeQL([f"{WAITING}CodeQL's analysis of the head is {status!r}, not finished"], [])
    pull = _PULL_HEAD.fullmatch(str(newest.get("head_branch") or ""))
    if pull is None:
        return CodeQL(["CodeQL's analysis of the head is not a pull request's"], [])
    jobs = _pages(get, f"/repos/{repo}/actions/runs/{newest['id']}/jobs", "jobs")
    done = {str(j.get("name")): j.get("conclusion") for j in jobs}
    languages = sorted(codeql_languages(get, repo))
    reasons = [
        f"CodeQL's `Analyze ({lang})` is {done.get(f'Analyze ({lang})')!r}"
        for lang in languages
        if done.get(f"Analyze ({lang})") != "success"
    ]
    if reasons:
        return CodeQL(reasons, [])
    ref = f"refs/pull/{pull['number']}/head"
    processed = _read(get, f"/repos/{repo}/code-scanning/analyses?ref={ref}&per_page=100")
    if not isinstance(processed, list):
        raise Unread(f"the analyses of {ref} are not a list")
    ours = [
        a
        for a in processed
        if isinstance(a, Mapping)
        and a.get("analysis_key") == CODEQL_ANALYSIS
        and a.get("commit_sha") == head
    ]
    ready = {
        str(a.get("category", "")).removeprefix("/language:") for a in ours if not a.get("error")
    }
    # An analysis that errored is final: it is no processing that ends, and a default-setup run
    # cannot be re-run (the API answers "This workflow run cannot be retried"), so a language
    # whose only analyses of the head errored is a red that waits on nothing. A new head is a new
    # analysis, so it is flake-class: the lane's tooling retries it with a new head by itself.
    errors: dict[str, str] = {}
    for a in ours:
        lang = str(a.get("category", "")).removeprefix("/language:")
        if a.get("error") and lang not in ready:
            errors.setdefault(lang, str(a.get("error"))[:_CODEQL_ERROR_CHARS])
    errored = [
        (
            f"CodeQL's {lang} analysis of the head errored ({errors[lang]!r}), and its run cannot"
            " be re-run: a new head is a new analysis",
            f"CodeQL's {lang} analysis errored on GitHub's side ({errors[lang]!r})",
        )
        for lang in languages
        if lang in errors
    ]
    waiting = [
        f"{WAITING}CodeQL's {lang} results are still processing"
        for lang in languages
        if lang not in ready and lang not in errors
    ]
    # While another language still processes, the head's CodeQL waits: the errored ones are
    # named once nothing else of it waits, so that red is one to retry, not a waiting one.
    if waiting:
        return CodeQL(waiting, [])
    if errored:
        return CodeQL([reason for reason, _ in errored], [], errored)
    alerts = "/repos/{repo}/code-scanning/alerts?state=open&ref={ref}"
    pull_alerts = _all_pages(get, alerts.format(repo=repo, ref=ref))
    main_alerts = _all_pages(get, alerts.format(repo=repo, ref="refs/heads/main"))
    on_pull = {_int(a.get("number")) for a in pull_alerts}
    on_main = {_int(a.get("number")) for a in main_alerts}
    if None in on_pull:
        raise Unread("an alert on the pull request names no number")
    # The pull request's ref reports only the alerts in its diff: what main has and it does not
    # report is not what it removed.
    seeming = [a for a in pull_alerts if _int(a.get("number")) not in on_main]
    unreported = [a for a in main_alerts if _int(a.get("number")) not in on_pull]
    moved, waiting = (
        moved_alerts(get, repo, head, base, seeming, unreported)
        if seeming and unreported
        else ([], [])
    )
    paired = {m.number for m in moved}
    brought = sorted(n for n in on_pull - on_main - paired if n is not None)
    if brought:
        named = ", ".join(f"#{n}" for n in brought[:10])
        return CodeQL(
            [*waiting, f"CodeQL finds {len(brought)} alerts this pull request brings ({named})"],
            moved,
        )
    return CodeQL(waiting, moved)


def _latest_merge_run(get: Get, repo: str, **query: str) -> int | None:
    params = urllib.parse.urlencode({**query, "status": "completed", "per_page": _PER_PAGE})
    answer = _read(get, f"/repos/{repo}/actions/workflows/{workflows.MERGE}/runs?{params}")
    runs = answer.get("workflow_runs") if isinstance(answer, Mapping) else None
    if not isinstance(runs, list):
        raise Unread("the Merge runs are not a list")
    ids = [
        int(r["id"])
        for r in runs
        if isinstance(r, Mapping) and r.get("path") == MERGE_WORKFLOW and _int(r.get("id"))
    ]
    return max(ids) if ids else None


def judge_check(
    get: Get, repo: str, check_id: int, controller_revision: str, queue: Queue | None = None
) -> Outcome:
    """A completed check run: only the ``CodeQL`` summary check, from GitHub's code scanning
    App, wakes the poster, and only to judge its head again. Its conclusion is never read."""
    check = _read(get, f"/repos/{repo}/check-runs/{check_id}")
    app = check.get("app") if isinstance(check, Mapping) else None
    if not isinstance(app, Mapping) or _int(app.get("id")) != CODEQL_APP_ID:
        return Outcome(why=f"check run {check_id} is not code scanning's")
    if check.get("name") != _CODEQL_CHECK or check.get("status") != "completed":
        return Outcome(why=f"check run {check_id} is not a completed {_CODEQL_CHECK} check")
    head = check.get("head_sha")
    if not isinstance(head, str) or not _SHA.fullmatch(head):
        raise Unread(f"check run {check_id} names no head")
    return rejudge(get, repo, head, controller_revision, queue)


def rejudge(
    get: Get, repo: str, head: str, controller_revision: str, queue: Queue | None = None
) -> Outcome:
    """Judge a head again from its own completed pull_request Merge run, or a queue commit from
    its own merge_group run, and for one that changes a definition, the contract run that run's
    verdict waits for."""
    own = _latest_merge_run(get, repo, head_sha=head, event="pull_request")
    if own is None and queue is not None:
        own = _latest_merge_run(get, repo, head_sha=head, event=QUEUE_EVENT)
    if own is None:
        return Outcome(why=f"{head} has no completed Merge run of its own to judge yet")
    return decide(get, repo, own, controller_revision, queue)


# ── A Merge run that has started: its contract beside it ──────────────────────────────────────

#: Every field of the run :func:`start_contract` reads, from the API by the run's id. Nothing of
#: the event's payload is read, and of a fork's run nothing its author names (its branch, its
#: repository, its pull requests).
START_READS = frozenset({"repository", "path", "event", "status", "head_sha", "run_attempt"})
#: A run's or a job's states once it runs: one that waits (for a maintainer's approval, or an
#: environment's) or is only queued is neither.
_RUNNING = frozenset({"in_progress", "completed"})


def started(get: Get, repo: str, run_id: int, attempt: int) -> str:
    """Why the run's ``attempt`` has not passed the approval gate, or ``""`` when it has: one of
    its jobs ran on a runner (a ``runner_id`` and a ``runner_name``, a ``started_at``, running or
    done). A run from a fork that waits for a maintainer's approval runs no job on a runner, so
    one that did is the gate passed. It is read from the jobs API, never from the event: a job
    that waits, a queued one (which may carry a ``started_at``), or one ``skipped`` or
    ``action_required`` does not count."""
    jobs = _pages(get, f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    for job in jobs:
        runner_id, runner, at = (
            _int(job.get("runner_id")),
            job.get("runner_name"),
            job.get("started_at"),
        )
        if (
            job.get("status") in _RUNNING
            and job.get("conclusion") not in ("skipped", "action_required")
            and runner_id is not None
            and runner_id > 0
            and isinstance(runner, str)
            and runner
            and isinstance(at, str)
            and at
        ):
            return ""
    return (
        f"attempt {attempt} of run {run_id} ran no job on a runner, so it may wait for a"
        " maintainer's approval"
    )


def start_contract(get: Get, repo: str, run_id: int) -> Outcome:
    """A pull request's Merge run that has started: start main's contract over the head's
    definitions beside it, so the verdict at the run's completion does not wait for it. It never
    posts: only a completed run is judged (:func:`decide`), and that run still starts the contract
    when none ran for the head at main's tip. It starts one only when all of these hold, each read
    through the API by the run's id (only :data:`START_READS` of the run):

    1. the run is this repository's merge.yml, on ``pull_request`` or a queue commit's
       ``merge_group``, attempt 1, running or done (a re-run's start starts nothing: its
       completion does, if no contract ran);
    2. a job of attempt 1 ran on a runner (:func:`started`), so the head's own run passed the
       approval gate, as the contract has always needed;
    3. the head is not behind main, and it changes a CI definition against main's tip;
    4. the head has no contract run at main's tip, and its contract branch is not already there
       (another poster run is starting one)."""
    raw = _read(get, f"/repos/{repo}/actions/runs/{run_id}")
    if not isinstance(raw, Mapping):
        raise Unread(f"run {run_id} is not an object")
    run = {key: raw.get(key) for key in START_READS}
    repository = run["repository"]
    owner = repository.get("full_name") if isinstance(repository, Mapping) else None
    if owner != repo or run["path"] != MERGE_WORKFLOW:
        return Outcome(why=f"run {run_id} is not {repo}'s {MERGE_WORKFLOW}")
    if run["event"] not in ("pull_request", QUEUE_EVENT):
        return Outcome(
            why=f"run {run_id} is a {run['event']!r} run: a contract starts only from a pull"
            " request's own run or a queue commit's"
        )
    if _int(run["run_attempt"]) != 1:
        return Outcome(
            why=f"run {run_id} is attempt {run['run_attempt']!r}: a re-run starts no contract,"
            " and its completion starts one only if none ran"
        )
    if run["status"] not in _RUNNING:
        return Outcome(why=f"run {run_id} is {run['status']!r}, not started")
    head = run["head_sha"]
    if not isinstance(head, str) or not _SHA.fullmatch(head):
        raise Unread(f"run {run_id} names no head")
    gate = started(get, repo, run_id, 1)
    if gate:
        return Outcome(why=gate)
    base = main_tip(get, repo)
    if behind_by(get, repo, base, head):
        return Outcome(why=f"{head} is behind main: no contract runs for it until it updates")
    _, head_tree = api_tree(get, repo, head)
    _, base_tree = api_tree(get, repo, base)
    if trust.compare_trees(base_tree, head_tree, base=base, head=head).trusted:
        return Outcome(why=f"{head} changes no CI definition, so it needs no contract")
    if contract_run(get, repo, head, base) is not None:
        return Outcome(why=f"{head} already has a contract run at main's tip {base}")
    branch = CONTRACT_PREFIX + head
    if (branch, base) in _branches(get, repo, CONTRACT_PREFIX):
        return Outcome(why=f"{branch} is already at main's tip: its contract run is starting")
    return Outcome(
        why=f"{head} changes a CI definition: its contract starts beside its run",
        dispatch=head,
        base=base,
    )


def wake(
    get: Get, repo: str, head: str, controller_revision: str, queue: Queue | None = None
) -> Outcome:
    """A contract run's ``wake`` job: judge its head again, by the one judge a Merge run's
    completion calls (:func:`rejudge`, then :func:`decide`). ``wake`` runs after the contract job
    has completed, and the contract is judged by that job (:func:`contract_run`), so nothing is
    waited for. The head is only which one to judge: everything is read again through the API."""
    if not _SHA.fullmatch(head):
        return Outcome(why=f"{head!r} is not a full commit id")
    return rejudge(get, repo, head, controller_revision, queue)


def judge(
    get: Get, repo: str, run_id: int, controller_revision: str, queue: Queue | None = None
) -> Outcome:
    """What a completed run of a workflow the poster follows does: a Merge run is judged; a
    CodeQL, gate (rule 5b) or contract run judges its head again."""
    run = _read(get, f"/repos/{repo}/actions/runs/{run_id}")
    if not isinstance(run, Mapping):
        raise Unread(f"run {run_id} is not an object")
    repository = run.get("repository")
    owner = repository.get("full_name") if isinstance(repository, Mapping) else None
    if owner == repo and run.get("path") == CONTRACT_WORKFLOW:
        branch = str(run.get("head_branch") or "")
        named = branch.removeprefix(CONTRACT_PREFIX)
        if run.get("status") != "completed" or run.get("event") != "workflow_dispatch":
            return Outcome(why=f"run {run_id} is not a completed dispatch of the contract")
        if not branch.startswith(CONTRACT_PREFIX) or not _SHA.fullmatch(named):
            return Outcome(why=f"run {run_id} is on {branch!r}, which names no head")
        return rejudge(get, repo, named, controller_revision, queue)
    if owner == repo and run.get("path") in GATED:
        head = run.get("head_sha")
        if (
            run.get("event") not in ("pull_request", QUEUE_EVENT)
            or run.get("status") != "completed"
            or not isinstance(head, str)
        ):
            return Outcome(
                why=f"run {run_id} is not a completed pull request or queue commit run of a gate"
            )
        if not _SHA.fullmatch(head):
            raise Unread(f"run {run_id} of {run.get('path')} names no head")
        return rejudge(get, repo, head, controller_revision, queue)
    if owner == repo and str(run.get("path", "")).startswith(CODEQL_WORKFLOW):
        head = run.get("head_sha")
        if run.get("status") != "completed" or not isinstance(head, str):
            return Outcome(why=f"run {run_id} is not a completed CodeQL analysis")
        if not _SHA.fullmatch(head):
            raise Unread(f"CodeQL run {run_id} names no head")
        return rejudge(get, repo, head, controller_revision, queue)
    outcome = decide(get, repo, run_id, controller_revision, queue)
    # Only a Merge run's completion sweeps beside its own outcome (WAITING_PER_RUN).
    merge = owner == repo and run.get("path") == MERGE_WORKFLOW
    return replace(outcome, sweep=True) if merge else outcome


def _newest_verdict(get: Get, repo: str, head: str, app: int) -> Mapping[str, Any] | None:
    query = urllib.parse.urlencode(
        {"check_name": merge_verdict.CHECK_NAME, "app_id": app, "filter": "latest", "per_page": 100}
    )
    answer = _read(get, f"/repos/{repo}/commits/{head}/check-runs?{query}")
    runs = answer.get("check_runs") if isinstance(answer, Mapping) else None
    if not isinstance(runs, list):
        raise Unread(f"{head}'s merge verdicts are not a list")
    ours = [
        r
        for r in runs
        if isinstance(r, Mapping)
        and _int(r.get("id")) is not None
        and isinstance(r.get("app"), Mapping)
        and _int(r["app"].get("id")) == app
    ]
    return max(ours, key=lambda r: int(r["id"])) if ours else None


def _waiting(check: Mapping[str, Any]) -> bool:
    output = check.get("output")
    text = output.get("text") if isinstance(output, Mapping) else None
    return (
        check.get("conclusion") == "failure"
        and isinstance(text, str)
        and f"```{WAITING_FENCE}" in text
    )


#: More open pull requests than this are not looked at again in one sweep.
SWEEP_LIMIT = 100

#: A poster run woken by a Merge run's completion, or by a contract run's wake, also judges again
#: this many waiting heads, the oldest waiting verdict first (:attr:`Outcome.sweep`). The schedule
#: alone is no backstop: in the 24 hours to 2026-10-25 09:47 UTC it fired 7 times of its 144, 110
#: to 283 minutes apart. Every other run judges its own head alone: a pull request's one push woke
#: the poster for its dependency review, its sign-off check, CodeQL twice and each gate it starts,
#: and each of those wakes judged the same oldest heads again, on the job's own token (in the
#: 2 h 20 min to 09:20 UTC on 2026-11-18, 46 run wakes, 7 of them a Merge run's, at about 120 API
#: reads a sweep). The sign-off check no longer wakes it (#3908).
WAITING_PER_RUN = 3

#: A waiting verdict older than this is passed over by the sweep beside a run's own head
#: (:data:`WAITING_PER_RUN`): what it waits on has not come in that time, and its own wakes (a new
#: push, its CodeQL check, a gate's run, its contract's wake) and the schedule's sweep still judge
#: it. Without it, the oldest waiting heads take that sweep's places for good: on 2026-11-18 they
#: were three dependency bumps waiting on a CodeQL analysis that never comes.
WAITING_MAX_AGE = datetime.timedelta(hours=6)

#: The sweep's first question in one read: each open pull request into main, its head, and the
#: controller's merge verdicts on it. ``checkType`` is GitHub's default, the newest of each suite.
WAITING_QUERY = """
query($owner: String!, $name: String!, $app: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: OPEN, baseRefName: "main", first: 100) {
      totalCount
      nodes {
        commits(last: 1) {
          nodes {
            commit {
              oid
              checkSuites(first: 10, filterBy: {appId: $app}) {
                nodes {
                  checkRuns(first: 100, filterBy: {checkName: "merge-verdict"}) {
                    nodes { databaseId conclusion text completedAt }
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
"""


def waiting_heads(
    query: Query, repo: str, app: int, *, since: datetime.datetime | None = None
) -> list[str] | None:
    """The heads of the open pull requests into main whose newest merge verdict of the App's is a
    red that still waits (on CodeQL, on its contract run or on a gate's run), the oldest such
    verdict first, from one GraphQL read. None when that read gives no answer this reads, or more
    pull requests than a sweep looks at: the sweep then reads each head itself. With ``since``, a
    verdict completed before it is passed over; one whose time does not read is kept."""
    owner, name = repo.split("/", 1)
    try:
        answer = query(WAITING_QUERY, {"owner": owner, "name": name, "app": app})
        pulls = answer["data"]["repository"]["pullRequests"]
        if int(pulls["totalCount"]) > SWEEP_LIMIT:
            return None
        heads: list[tuple[int, str]] = []
        for pull in pulls["nodes"]:
            (node,) = pull["commits"]["nodes"]
            commit = node["commit"]
            if not _SHA.fullmatch(str(commit["oid"])):
                return None
            runs = [r for s in commit["checkSuites"]["nodes"] for r in s["checkRuns"]["nodes"]]
            newest = max(runs, key=lambda r: int(r["databaseId"]), default=None)
            if (
                newest is not None
                and newest["conclusion"] == "FAILURE"
                and f"```{WAITING_FENCE}" in (newest["text"] or "")
                and not (since is not None and _completed_before(newest, since))
            ):
                heads.append((int(newest["databaseId"]), str(commit["oid"])))
        return [oid for _, oid in sorted(heads)]
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _completed_before(run: Mapping[str, Any], since: datetime.datetime) -> bool:
    """Whether the check run (as GraphQL spells it) completed before *since*: False when its time
    does not read, so a verdict of no known age is never passed over."""
    try:
        when = datetime.datetime.fromisoformat(str(run["completedAt"]).replace("Z", "+00:00"))
    except (KeyError, ValueError):
        return False
    return when.tzinfo is not None and when < since


def judge_waiting(
    get: Get,
    repo: str,
    app: int,
    controller_revision: str,
    query: Query | None = None,
    *,
    limit: int | None = None,
    skip: frozenset[str] = frozenset(),
    queue: Queue | None = None,
    now: datetime.datetime | None = None,
) -> list[Outcome]:
    """Every open pull request into main whose newest merge verdict, the controller App's, is a red
    that still waits (on CodeQL, on its contract run, whose completion wakes nothing, or on a gate's
    run): judge its head again, and keep only what changed. A head whose contract run has reported
    comes back with its verdict and its contract branch to delete.

    With ``query``, one GraphQL read first names the heads that wait (:func:`waiting_heads`): none,
    and the sweep ends there; some, and only those are read again, through the REST reads below,
    which stay the gate. A read that gives no answer leaves the sweep reading every head.

    With ``limit`` (beside a Merge run's or a wake's own head), only the first ``limit`` heads the
    one read names, past ``skip`` and past any verdict that has waited longer than
    :data:`WAITING_MAX_AGE` before *now*, are judged again, and a read that gives no answer judges
    none: the schedule's own sweep reads every head, however long it has waited.

    Once main's merges are queued (``queue.live``), each built queue commit of main's merge queue
    whose verdict waits is judged again first, by the same ``limit`` and ``skip``."""
    changed: list[Outcome] = []
    if queue is not None and queue.live:
        # A queue commit whose verdict waits on its contract run: the run's wake judges it, and
        # this is the sweep behind that wake, as it is for a pull request's head.
        built = [e.queue_commit for e in queue_entries(queue.query, repo) if e.queue_commit]
        for commit in [c for c in built if c not in skip][: limit if limit is not None else None]:
            newest = _newest_verdict(get, repo, commit, app)
            note = rerun_note(newest)
            if note is not None:
                # The backstop behind an in-place rerun's poller (#5809, CORE): its last
                # attempt, once complete, is judged; past the note's deadline with none, attempt
                # 1's red posts; else the rerun still runs, and nothing is posted. An attempt red
                # again only for jobs no runner took, with time for another, is not its last.
                run = read_run(get, repo, note.run_id)
                if isinstance(run, Run) and 2 <= run.attempt <= RERUN_LAST_ATTEMPT:
                    if _rerun_waits(get, repo, run, note):
                        continue  # no runner took its jobs again: the rerun job reruns them
                    outcome = decide_queue(get, repo, run, controller_revision, queue)
                elif _clock() >= note.deadline:
                    outcome = rerun_ended(get, repo, note.run_id, controller_revision, queue)
                else:
                    continue
                if outcome.posting is not None:
                    changed.append(outcome)
                continue
            if newest is not None and _waiting(newest):
                outcome = rejudge(get, repo, commit, controller_revision, queue)
                if outcome.posting is not None:
                    changed.append(outcome)
    since = None
    if limit is not None:
        since = (now or datetime.datetime.now(datetime.timezone.utc)) - WAITING_MAX_AGE
    waiting = waiting_heads(query, repo, app, since=since) if query is not None else None
    if limit is not None:
        if waiting is None:
            print("the one read of the open heads gave no answer: no waiting head judged here")
            return changed
        waiting = [h for h in waiting if h not in skip][:limit]
    if waiting is not None and not waiting:
        print("no open pull request's merge verdict still waits: nothing to judge again")
        return changed
    if query is not None and waiting is None:
        print("the one read of the open heads gave no answer: reading each head")
    pulls = _all_pages(get, f"/repos/{repo}/pulls?state=open&base=main")[:SWEEP_LIMIT]
    for pull in pulls:
        head = pull.get("head")
        sha = head.get("sha") if isinstance(head, Mapping) else None
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise Unread(f"pull request {pull.get('number')} names no head")
        if waiting is not None and sha not in waiting:
            continue
        newest = _newest_verdict(get, repo, sha, app)
        if newest is None or not _waiting(newest):
            continue
        outcome = rejudge(get, repo, sha, controller_revision, queue)
        output = newest.get("output")
        was: Mapping[str, Any] = output if isinstance(output, Mapping) else {}
        # The summary too: a head red for another reason keeps its title when its wait ends.
        same = outcome.posting is not None and (
            outcome.posting.conclusion,
            outcome.posting.output.get("title"),
            outcome.posting.output.get("summary"),
        ) == (newest.get("conclusion"), was.get("title"), was.get("summary"))
        if outcome.posting is not None and not same:
            changed.append(outcome)
    return changed


def _branches(get: Get, repo: str, prefix: str) -> list[tuple[str, str]]:
    """Each branch under ``prefix`` that names a head, with the commit it points at."""
    refs = _read(get, f"/repos/{repo}/git/matching-refs/heads/{prefix}")
    if not isinstance(refs, list):
        raise Unread(f"the {prefix} branches are not a list")
    found: list[tuple[str, str]] = []
    for ref in refs:
        name = ref.get("ref") if isinstance(ref, Mapping) else None
        target = ref.get("object") if isinstance(ref, Mapping) else None
        sha = target.get("sha") if isinstance(target, Mapping) else None
        if not isinstance(name, str) or not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise Unread(f"a {prefix} branch names no commit")
        branch = name.removeprefix("refs/heads/")
        if _SHA.fullmatch(branch.removeprefix(prefix)):
            found.append((branch, sha))
    return found


def stale_branches(get: Get, repo: str, now: datetime.datetime, base: str) -> list[str]:
    """Every contract branch that points at a commit other than ``base``, ``main``'s tip (its run
    no longer counts, and a head judged again gets a new one), and every trusted-run branch the
    old path left whose commit was made more than :data:`SWEEP_AFTER` ago."""
    stale = [b for b, sha in _branches(get, repo, CONTRACT_PREFIX) if sha != base]
    for branch, sha in _branches(get, repo, TRUSTED_PREFIX):
        commit = _read(get, f"/repos/{repo}/git/commits/{sha}")
        made = commit.get("committer") if isinstance(commit, Mapping) else None
        when = made.get("date") if isinstance(made, Mapping) else None
        try:
            at = datetime.datetime.fromisoformat(str(when).replace("Z", "+00:00"))
        except ValueError:
            raise Unread(f"{branch}'s commit names no date") from None
        if now - at > SWEEP_AFTER:
            stale.append(branch)
    return sorted(stale)


def decide(
    get: Get, repo: str, run_id: int, controller_revision: str, queue: Queue | None = None
) -> Outcome:
    """What this run's completion does (the module's rules)."""
    if not _SHA.fullmatch(controller_revision):
        raise ValueError(f"the controller revision must be a full commit id: {controller_revision}")
    found = read_run(get, repo, run_id)
    if isinstance(found, str):
        return Outcome(why=found)
    run = found
    if run.event == QUEUE_EVENT:
        return decide_queue(get, repo, run, controller_revision, queue)
    head = run.head_sha
    changed: list[str] = []
    contract: Contract | None = None
    # Why main's contract is not started from this run, though it has none yet (:func:`started`).
    gate = ""
    # Every reason that holds, so one verdict names all a head must fix.
    reasons: list[str] = []
    moved: list[Moved] = []
    gates = Gates([], [], {}, [])
    codeql = CodeQL([], [])
    policy = Policy([])
    review = Review([])
    # The jobs no runner took, when they alone were why the first attempts' results were red,
    # and the last attempt they excused (rule 4).
    untaken: list[str] = []
    through = 0
    try:
        base = main_tip(get, repo)
        tree_oid, head_tree = api_tree(get, repo, head)
        behind = behind_by(get, repo, base, head)
        if behind and queue is not None and queue.live:
            # Under main's merge queue a head may be behind: the tree that lands is its queue
            # commit's, judged on its own. Its definitions are compared with the commit it was
            # built on, so it reads as changing only what it changes.
            built_on = merge_base(get, repo, base, head)
            _, base_tree = api_tree(get, repo, built_on)
            comparison = trust.compare_trees(base_tree, head_tree, base=built_on, head=head)
            changed = [] if comparison.trusted else [c.path for c in comparison.changes]
            # The gates' filters are main's tip's; the head's change is against what it was
            # built on.
            gate_trees = (api_tree(get, repo, base)[1], base_tree)
        elif behind:
            # Its definitions are not compared: against main's tip, a head main has moved past
            # reads as changing every definition main changed since. It updates before any run
            # of it counts, so no contract runs for it either.
            reasons.append(f"the head is {behind} commits behind main: update the branch")
            gate_trees = None
        else:
            _, base_tree = api_tree(get, repo, base)
            comparison = trust.compare_trees(base_tree, head_tree, base=base, head=head)
            changed = [] if comparison.trusted else [c.path for c in comparison.changes]
            gate_trees = (base_tree, base_tree)
        if changed and run.event != "pull_request":
            return Outcome(
                why=(
                    f"{head} changes {len(changed)} CI definitions, and this is not its "
                    "own pull_request run, so main's contract is not run from it"
                )
            )
        failing, labels, untaken, through = results_reasons(get, repo, run, excuse=True)
        reasons += failing
        review = review_reading(get, repo, base, head)
        reasons += review.reasons
        policy = policy_reading(get, repo, run)
        reasons += policy.reasons
        codeql = codeql_reading(get, repo, head, base)
        reasons += codeql.reasons
        moved = codeql.moved
        if gate_trees is not None:
            gates = gate_reading(get, repo, head, *gate_trees, head_tree)
            reasons += gates.reasons
        if changed:
            contract = contract_run(get, repo, head, base)
            if contract is None:
                gate = started(get, repo, run.id, run.attempt)
            if contract is not None and contract.status == "completed":
                if contract.conclusion != "success":
                    reasons.append(
                        "main's CI contract fails on its definitions: contract run "
                        f"{contract.url or contract.id} is {contract.conclusion!r}"
                    )
        records = evidence(get, repo, run) if not reasons else {}
        if not reasons and not records:
            reasons.append(f"the run has no `{RECORD_PREFIX}*` artifact, so no evidence")
        flakes = passed_flakes(get, repo, run) if not reasons else []
    except (Unread, trust.Refused) as exc:
        detail = [*review_detail(review), *policy_detail(policy, repo)]
        return Outcome(posting=_red(run, [*reasons, _unread(exc)], head, moved, detail=detail))
    # A head that changes a definition: its contract run is started once, at main's tip, and its
    # verdict waits for it. Once that run has reported, its branch goes with the posted verdict.
    # Until it reports, the head is a red that waits on it: a contract run dispatched with the
    # job's token raises no workflow_run when it completes, so the schedule's sweep, which judges
    # every waiting red again, is what posts the head's verdict once it has.
    start = head if changed and contract is None and not gate else None
    judged = changed and contract is not None and contract.status == "completed"
    cleanup = CONTRACT_PREFIX + head if judged else None
    if changed and contract is None and gate:
        reasons.append(f"main's CI contract over its definitions is not started from it: {gate}")
    elif changed and not judged:
        running = (
            "is started"
            if contract is None
            else f"is {contract.status!r}: contract run {contract.url or contract.id}"
        )
        reasons.append(f"{WAITING_CONTRACT}{running}")
    if reasons:
        outside = [*gates.outside, *codeql.outside]
        retried = _retry_note(get, repo, run, tree_oid, failing, reasons, queue, outside)
        return Outcome(
            posting=_red(
                run,
                reasons,
                head,
                moved,
                retried,
                [*review_detail(review), *policy_detail(policy, repo)],
            ),
            dispatch=start,
            base=base,
            cleanup=cleanup,
        )
    toolchain = {"runner": ",".join(labels) or "unnamed", "definitions": base, **gates.passed}
    ran = [f"- the definitions that ran are main's at `{base}`"]
    if changed and contract is not None:
        toolchain = {**toolchain, "definitions": head, "contract": contract.url or str(contract.id)}
        ran = [
            f"- the definitions that ran are its own: it changes {len(changed)} "
            f"({_names(changed)})",
            f"- main's CI contract at `{base}` passed over them: contract run "
            f"{contract.url or contract.id}",
        ]
    receipt = {
        "controller_revision": controller_revision,
        "head_sha": head,
        "tree_oid": tree_oid,
        "external_revisions": {},
        "toolchain": toolchain,
        "evidence_digests": records,
    }
    opening = (
        f"Judged by its own Merge run: every attempt of Merge run {run.url or run.id} was green."
        if not untaken
        else f"Judged by its own Merge run: {_first_attempts(through)} of Merge run"
        f" {run.url or run.id} {'was' if through == 1 else 'were'} red only for jobs no runner"
        f" took ({', '.join(f'`{n}`' for n in untaken)}), and every later attempt was green."
    )
    summary = "\n".join(
        [
            opening,
            *ran,
            (
                "- the head is up to date with main"
                if not behind
                else "- the head is behind main, which the merge queue tests it on before it lands"
            ),
            f"- its dependency review passed on the dependency graph's {review.changes}"
            " change(s), read by this verdict",
            f"- main's commit-policy check passed on its {policy.commits} commit(s) and its title"
            " (rules 1, 3 and 5), run by this verdict",
            "- CodeQL analysed every language main has, and found no alert it brings",
            *([f"- {moved_note(moved)}"] if moved else []),
            *[f"- {line}" for line in gates.lines],
            f"- {len(records)} job records, their digests in the receipt below",
            *(
                [
                    f"- the flake rule passed {len(flakes)} failed test(s), each of which passed"
                    " alone in a new process, in a file this head does not change: "
                    + ", ".join(f"`{n}`" for n in flakes)
                ]
                if flakes
                else []
            ),
        ]
    )
    output = merge_verdict.render_output(
        receipt,
        title=(
            "Green: every planned job passed on this head"
            + (f" ({moved_note(moved)})" if moved else "")
            + flakes_note(flakes)
        )[:255],
        summary=summary,
    )
    posting = Posting(head, "success", output, run.url, f"{run.id}/{run.attempt}")
    return Outcome(posting=posting, cleanup=cleanup)


# ── The retry budget (0.4.0 A5) ────────────────────────────────────────────────────────────
#
# A change gets at most RETRIES retries, and the red after them goes to a person. A red pull
# request verdict says which retry it is and whether its red is flake-class, so the lane's
# tooling retries a flake-class red by itself while the budget lasts. It is a note only: no count
# turns a red green or a green red, and every rule above stands as it is.

#: Retries a change gets; the red after them goes to a person (quarantine, fix or infrastructure).
RETRIES = 2
#: The pull request's earlier heads read for the count, newest first.
RETRY_HEADS = 10
#: The jobs whose failed test, or cancelled or timed-out shard, a red may be flake-class for: the
#: suites, the end-to-end tests and the web unit tests, each by its catalogue id.
FLAKE_CLASS_JOBS = ("python-suite", "python-suite-macos", "e2e", "e2e-shard", "web-unit")
#: The title of the error CI's own tooling writes when a job could not reach what it fetches,
#: after its own retries: the setup action, when the runner's package mirror or Homebrew could
#: not install a program the job names, and the dependency audit, when its advisory service did
#: not answer. A job of any kind red only for it at its setup step is flake-class (#5848): no
#: test failed in it, and that step runs before any of the head's code (:data:`SETUP_STEP`).
INFRA_TITLE = "infrastructure"
#: What writes that error. A head that changes one, or merge.yml, owns the error: the run takes
#: them from the head. ``tests/rails/test_merge_controller_gate_plants_tree.py`` holds every
#: writer of the title in CI's code to this list.
INFRA_WRITERS = (LOCAL_ACTIONS, "tools/ci/audit.py")
#: How much of that error's message the note quotes, on one line.
_INFRA_QUOTE = 200
#: Where a job's infrastructure error is CI's own word (#5848, CORE F1): its first failed step is
#: the setup action's, which runs before any of the head's code. Any other step runs the head's
#: tests or tools, the audit's step included (it runs the head's ``tools/ci``), and they can print
#: any workflow command, the error's too: such a red stays the change's own. Compared by equality,
#: so a job that lists no failed step reads none. Main's contract pins the name (``_TIER_STEPS``).
SETUP_STEP = "Set up the toolchain"
#: What the setup step runs or reads of the head: each tier workflow, which names the step, and the
#: versions and programs it installs (Node's, Python's, uv's, and the catalogue's toolchain). A
#: head that changes one can fail the setup by itself under the error's title, so it owns the
#: error, as it does a writer of it (:data:`INFRA_WRITERS`).
PR_WORKFLOW = f".github/workflows/{workflows.FEEDBACK}"
SETUP_INPUTS = (".nvmrc", ".python-version", "pyproject.toml", "tools/ci/catalogue.toml")
#: The failed tests' standings a flake-class red may hold: a rail's, a security test's and one no
#: rerun classified are never flake-class, nor is a quarantined failure the change reads.
_FLAKE_STANDINGS = frozenset({verdict.FLAKE, verdict.REPEATED_FAILURE})
#: The flaky-test issues ``flaky-tests.yml`` keeps (``tools/ci/flaky_issues.py``): their label,
#: their title's start and its limit. A failing test has a flaky history when one is open.
FLAKY_LABEL = "flaky-test"
FLAKY_PREFIX = "Flaky test: "
_FLAKY_TITLE_LIMIT = 256
#: Who may file a flaky-test issue that counts: the flaky-tests workflow's account, or a
#: maintainer (as ``release_tag`` reads a leg's issue). Anyone can open an issue of any title.
FLAKY_BOT = "github-actions"
_MAINTAINERS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
#: Why main's merge queue removes an entry whose checks failed (``RemovedFromMergeQueueEvent``).
QUEUE_REMOVED_RED = "failed_checks"
#: A pull request's earlier heads (each one its force-pushes replaced) and its removals from main's
#: merge queue, in the order they came, and the open flaky-test issues, in one read.
RETRY_QUERY = """
query($owner: String!, $name: String!, $number: Int!, $label: String!, $heads: Int!) {
  repository(owner: $owner, name: $name) {
    pullRequest(number: $number) {
      headRefOid
      timelineItems(
        itemTypes: [HEAD_REF_FORCE_PUSHED_EVENT, REMOVED_FROM_MERGE_QUEUE_EVENT], last: $heads
      ) {
        nodes {
          __typename
          ... on HeadRefForcePushedEvent { beforeCommit { oid tree { oid } } }
          ... on RemovedFromMergeQueueEvent { reason }
        }
      }
    }
    issues(states: OPEN, labels: [$label], first: 100) {
      totalCount
      nodes { title authorAssociation author { login __typename } }
    }
  }
}
"""


def flaky_title(test: str) -> str:
    """A test's flaky-test issue title, as ``flaky_issues.title`` writes it."""
    whole = FLAKY_PREFIX + test
    if len(whole) <= _FLAKY_TITLE_LIMIT:
        return whole
    tail = f"… ({hashlib.sha256(test.encode('utf-8')).hexdigest()[:16]})"
    return FLAKY_PREFIX + test[: _FLAKY_TITLE_LIMIT - len(FLAKY_PREFIX) - len(tail)] + tail


@dataclass(frozen=True)
class Retry:
    """What a red verdict says of its retries: which one this red is, and whether it is
    flake-class and why."""

    count: int
    flake_class: bool
    why: str

    def lines(self) -> list[str]:
        spent = self.count >= RETRIES
        return [
            (
                f"retry budget spent: {self.count} retries of this change were red, so a person"
                " looks (quarantine, fix or infrastructure)"
                if spent
                else f"retry {self.count} of {RETRIES}"
            ),
            ("flake-class: " if self.flake_class else "not flake-class: ") + self.why,
        ]

    def label(self) -> str:
        """What the red's title says, right after ``Red``, where no long reason cuts it off."""
        count = (
            "retry budget spent" if self.count >= RETRIES else f"retry {self.count} of {RETRIES}"
        )
        return count + (", flake-class" if self.flake_class else "")


@dataclass(frozen=True)
class Timeline:
    """What the retry note reads of a pull request: its earlier heads with their trees, newest
    first; how many times main's merge queue removed its head for failed checks since the head
    last changed; and the titles of the open flaky-test issues the workflow or a maintainer
    filed."""

    heads: tuple[tuple[str, str], ...]
    removed: int
    flaky: frozenset[str]


def _counted_issue(issue: Mapping[str, Any]) -> bool:
    author = issue.get("author") or {}
    by_bot = author.get("login") == FLAKY_BOT and author.get("__typename") == "Bot"
    return by_bot or issue.get("authorAssociation") in _MAINTAINERS


def _retry_read(query: Query, repo: str, number: int) -> Timeline:
    """The pull request's :class:`Timeline`, from one GraphQL read."""
    owner, name = repo.split("/", 1)
    variables = {"owner": owner, "name": name, "number": number, "label": FLAKY_LABEL}
    try:
        answer = query(RETRY_QUERY, {**variables, "heads": RETRY_HEADS})
        repository = answer["data"]["repository"]
        heads: list[tuple[str, str]] = []
        removed = 0
        # Newest first: a removal before any force-push read so far was of the head as it is now.
        for node in reversed(repository["pullRequest"]["timelineItems"]["nodes"]):
            if node.get("__typename") == "RemovedFromMergeQueueEvent":
                red = str(node.get("reason") or "").lower() == QUEUE_REMOVED_RED
                removed += 1 if red and not heads else 0
                continue
            before = node.get("beforeCommit") or {}
            sha = str(before.get("oid") or "")
            tree = str((before.get("tree") or {}).get("oid") or "")
            if not (_SHA.fullmatch(sha) and _SHA.fullmatch(tree)):
                raise Unread("a force-push of the pull request names no earlier head")
            heads.append((sha, tree))
        issues = repository["issues"]
        if int(issues["totalCount"]) != len(issues["nodes"]):
            raise Unread("more open flaky-test issues than one read lists")
        titles = frozenset(str(i["title"]) for i in issues["nodes"] if _counted_issue(i))
    except (OSError, KeyError, TypeError, ValueError, AttributeError) as exc:
        raise Unread(f"the pull request's heads gave no answer this reads: {exc}") from exc
    return Timeline(tuple(heads), removed, titles)


def failed_tests(get: Get, repo: str, job_id: int) -> list[Mapping[str, Any]] | str:
    """The failed tests a ``results`` job names (one ``verdict.FAILED_NOTICE`` each), or why they
    cannot all be named."""
    named: list[Mapping[str, Any]] = []
    counts: list[object] = []
    for note in _all_pages(get, f"/repos/{repo}/check-runs/{job_id}/annotations"):
        if note.get("title") != verdict.FAILED_NOTICE or note.get("annotation_level") != "notice":
            continue
        try:
            item = json.loads(str(note.get("message") or ""))
        except ValueError:
            return "a failed test's notice is not one the verdict writes"
        if isinstance(item, Mapping) and set(item) == {"failed"}:
            counts.append(item["failed"])
            continue
        if not isinstance(item, Mapping) or not all(
            isinstance(item.get(k), str) and item[k] for k in ("key", "test", "standing")
        ):
            return "a failed test's notice is not one the verdict writes"
        named.append(item)
    # A step's annotations are capped, so the count is what says every failed test was read.
    if len(counts) != 1 or not isinstance(counts[0], int) or isinstance(counts[0], bool):
        return "its results job names no one count of its failed tests"
    if counts[0] != len(named):
        return f"its results job names {len(named)} of its {counts[0]} failed tests"
    return named


def _flake_job(name: str) -> bool:
    return any(name == j or name.startswith(f"{j} (") for j in FLAKE_CLASS_JOBS)


def _infrastructure(get: Get, repo: str, job: Mapping[str, Any]) -> str:
    """The infrastructure error a red job failed on, or "" when it failed on none (#5848): it
    failed, and that job's annotations hold a ``failure`` titled :data:`INFRA_TITLE`, which only
    :data:`INFRA_WRITERS` write, from whichever step. Its message is quoted on one line, cut at
    :data:`_INFRA_QUOTE` characters."""
    if job.get("conclusion") != "failure":
        return ""
    job_id = _int(job.get("id"))
    if job_id is None:
        raise Unread(f"`{job.get('name')}` names no job id to read its annotations by")
    for note in _all_pages(get, f"/repos/{repo}/check-runs/{job_id}/annotations"):
        if note.get("title") == INFRA_TITLE and note.get("annotation_level") == "failure":
            said = " ".join(str(note.get("message") or "").split()).replace("`", "'")
            return said[:_INFRA_QUOTE] or "no message"
    return ""


#: The file every pytest run reads (:data:`verdict.PYTEST_CONFIG`), read by its keys (#5809).
PYPROJECT = "pyproject.toml"


def _root_text(get: Get, repo: str, sha: str, name: str) -> str | None:
    """The text of the file *name* at the root of commit *sha*, or None when it has none, each
    read by sha (a commit, its tree, a blob), so :func:`content_addressed` keeps it."""
    tree = _commit_tree(get, repo, sha)
    listing = _read(get, f"/repos/{repo}/git/trees/{tree}")
    entries = listing.get("tree") if isinstance(listing, Mapping) else None
    if not isinstance(entries, list):
        raise Unread(f"the tree of {sha} lists no paths")
    found = [e for e in entries if isinstance(e, Mapping) and e.get("path") == name]
    if not found:
        return None
    if found[0].get("type") != "blob" or not isinstance(found[0].get("sha"), str):
        raise Unread(f"{name} at {sha} is not a file")
    blob = _read(get, f"/repos/{repo}/git/blobs/{found[0]['sha']}")
    content = blob.get("content") if isinstance(blob, Mapping) else None
    if not isinstance(content, str) or blob.get("encoding") != "base64":
        raise Unread(f"{name} at {sha} has no base64 content")
    try:
        return base64.b64decode(content).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise Unread(f"{name} at {sha} is not UTF-8 text: {exc}") from exc


def _pyproject_reads(get: Get, repo: str, ends: tuple[str, str] | None) -> str:
    """What a pytest run reads of the change to :data:`PYPROJECT` between *ends*, the base the
    change is measured from (a pull request's merge base, the commit a queue commit was built
    on, never main's tip, which would charge the head with main's own changes or hide its) and
    its head: ``""`` for nothing (:func:`verdict.pyproject_reads`), else what, or why it cannot
    tell. With no ends, or a read that fails, the change counts whole."""
    if ends is None:
        return "no base to compare it against"
    try:
        base, head = (_root_text(get, repo, sha, PYPROJECT) for sha in ends)
    except Unread as exc:
        return f"unread: {exc}"
    return verdict.pyproject_reads(base, head)


def flake_class(
    get: Get,
    repo: str,
    run: Run,
    others: list[str],
    changed: Mapping[tuple[str, str], object],
    flaky: frozenset[str],
    *,
    outside: tuple[str, ...] = (),
    results_red: bool = True,
    ends: tuple[str, str] | None = None,
) -> tuple[bool, str]:
    """Whether the run's red is flake-class (0.4.0 A5, with CORE's first condition), and why:
    every reason is its ``results`` job's; every job of the last attempt that did not pass is a
    suite, end-to-end or web-unit job's, failed in its tests or cancelled or timed out with none
    failed; and each failed test was classified by its rerun, reads no file the pull request
    changes, and has a flaky history: an open flaky-test issue. Anything else goes to a person.

    A job that failed on CI's own infrastructure error (:func:`_infrastructure`), naming no
    failed test, is flake-class too (#5848), but only at its setup step (:data:`SETUP_STEP`),
    the one step CI's own code alone runs. Not when the head changes a tier workflow, one of
    :data:`INFRA_WRITERS` or :data:`SETUP_INPUTS`, which the setup runs or reads from the head:
    then the error is the change's own.

    A gate's red is flake-class when every red job of it was cancelled or failed at a step that
    fetches only outside inputs (*outside*, each such red's why, :func:`gate_reading`): alone
    when ``results`` passed, and beside a ``results`` red only when that red is flake-class too.
    A new head runs the gate again, and each new head must pass on its first attempt."""
    if others:
        return False, f"its red is not its tests' alone: {others[0]}"
    if outside and not results_red:
        return True, "; ".join(outside) + ": a new head runs it again"
    if outside:
        ok, why = flake_class(get, repo, run, [], changed, flaky, ends=ends)
        return (ok, f"{why}; and {'; '.join(outside)}") if ok else (ok, why)
    jobs = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/{run.attempt}/jobs", "jobs")
    judges = [_int(j.get("id")) for j in jobs if j.get("name") == RESULTS_JOB]
    if len(judges) != 1 or judges[0] is None:
        return (
            False,
            f"attempt {run.attempt} has no one `{RESULTS_JOB}` job naming its failed tests",
        )
    paths = {p for key in changed for p in key}
    owned = (MERGE_WORKFLOW, PR_WORKFLOW, *SETUP_INPUTS)
    own = any(p in owned or p.startswith(INFRA_WRITERS) for p in paths)
    # A change to pyproject.toml is read by its keys (#5809), at the commits *changed* is
    # measured between (*ends*): every pytest run reads the file, but not every key of it. Only
    # the failed tests' reads are narrowed; the setup reads all of it, so *own* is not.
    pyproject = _pyproject_reads(get, repo, ends) if PYPROJECT in paths else ""
    if PYPROJECT in paths and not pyproject:
        paths.discard(PYPROJECT)
    failed: dict[str, str] = {}
    infra: dict[str, str] = {}
    for job in jobs:
        name, conclusion = str(job.get("name") or ""), job.get("conclusion")
        if name == RESULTS_JOB or conclusion in ("success", "skipped", "neutral"):
            continue
        # The error is read only where CI's own code alone can have written it (SETUP_STEP).
        step = _red_step(job)
        said = _infrastructure(get, repo, job) if step == SETUP_STEP else ""
        if said and own:
            return False, (
                f"`{name}` failed on an infrastructure error, and the head changes what the setup"
                " step runs or reads (a tier workflow, a local action, the audit, or the setup's"
                " inputs)"
            )
        if said:
            at = f" at `{step}`" if step else ""
            infra[name] = f"`{name}` failed{at} on an infrastructure error ({said}), no test failed"
            continue
        if not _flake_job(name):
            return False, f"`{name}` is {conclusion!r}, and only a test job's red is flake-class"
        failed[name] = str(conclusion)
    if not failed and not infra:
        return False, "no test job failed, was cancelled or timed out"
    tests = failed_tests(get, repo, judges[0])
    if isinstance(tests, str):
        return False, tests
    keys = {str(t["key"]) for t in tests}
    both = sorted(infra.keys() & keys)
    if both:
        return False, f"`{both[0]}` failed on an infrastructure error with a failed test in it"
    for name, conclusion in sorted(failed.items()):
        if conclusion == "failure" and name not in keys:
            return False, f"`{name}` failed with no failed test named"
        if conclusion not in ("failure", "cancelled", "timed_out"):
            return False, f"`{name}` is {conclusion!r}"
        if conclusion != "failure" and name in keys:
            return False, f"`{name}` is {conclusion} with a failed test in it"
    for t in tests:
        test, standing = str(t["test"]), str(t["standing"])
        if standing not in _FLAKE_STANDINGS:
            return False, f"`{test}` is {standing}"
        hit = verdict.changed_reads(test, paths)
        if isinstance(hit, str):
            return False, hit
        if hit:
            read = f"`{hit[0]}` (`{pyproject}`)" if hit[0] == PYPROJECT else f"`{hit[0]}`"
            return False, f"`{test}` reads {read}, which the pull request changes"
        if flaky_title(test) not in flaky:
            return False, (
                f"`{test}` has no flaky history (no open flaky-test issue the workflow or a"
                " maintainer filed)"
            )
    found = [infra[name] for name in sorted(infra)]
    if tests:
        found.insert(
            0,
            f"{len(tests)} failed test(s), each with an open flaky-test issue and reading no file"
            " the pull request changes",
        )
    elif failed:
        found.insert(0, f"{len(failed)} test job(s) cancelled or timed out, with no failed test")
    return True, "; ".join(found)


def _retry_note(
    get: Get,
    repo: str,
    run: Run,
    tree_oid: str,
    failing: list[str],
    reasons: list[str],
    queue: Queue | None,
    outside: list[tuple[str, str]] | None = None,
) -> Retry | str | None:
    """The retry note on a pull request's red (:func:`retry`): none on another run's red, or on a
    red whose every reason waits, which is no red to retry yet; why it is unread, when it is. A
    gate's flake-class red (*outside*, :func:`gate_reading`) is no other reason: its why goes to
    :func:`flake_class`."""
    if run.event != "pull_request" or all(r.startswith(WAITING) for r in reasons):
        return None
    gated = dict(outside or [])
    others = [r for r in reasons if r not in failing and r not in gated]
    try:
        return retry(
            get,
            repo,
            run,
            tree_oid,
            others,
            queue,
            outside=tuple(dict.fromkeys(gated.values())),
            results_red=bool(failing),
        )
    except (Unread, trust.Refused) as exc:
        return _unread(exc)


def retry(
    get: Get,
    repo: str,
    run: Run,
    tree_oid: str,
    others: list[str],
    queue: Queue | None,
    *,
    pull: int | None = None,
    head: str = "",
    changed: Mapping[tuple[str, str], object] | None = None,
    outside: tuple[str, ...] = (),
    results_red: bool = True,
    ends: tuple[str, str] | None = None,
) -> Retry | str:
    """What the red verdict on a pull request's run says of its retries, or why it says nothing
    but that. The count is the run's attempts after the first, and each earlier head of the pull
    request whose newest verdict is a red that waits on nothing and that has the head's tree or
    makes its change, the same ``+/-`` lines in the same files; and each time main's merge queue
    removed the head as it is now for failed checks, since a re-enqueue is a retry.

    A queue commit's red (:func:`_queue_retry_note`) names its pull request (*pull*) and that
    pull request's *head*, whose tree and change the earlier heads are held to, and the queue
    commit's own change against its parent (*changed*), which its failed tests are read against,
    and the two commits it is measured between (*ends*). A pull request's own change is measured
    from its merge base with main, so that is the base its ``pyproject.toml`` is read at.
    """
    if queue is None:
        return "no GraphQL read was given"
    number = run.pull if pull is None else pull
    if number is None:
        return "the run names no pull request of this repository"
    head = head or run.head_sha
    timeline = _retry_read(queue.query, repo, number)
    own = _change(get, repo, "main", head)
    count = run.attempt - 1 + timeline.removed
    for sha, tree in timeline.heads:
        if sha == head:
            continue
        check = _newest_verdict(get, repo, sha, queue.app)
        if check is None or check.get("conclusion") != "failure" or _waiting(check):
            continue
        if tree == tree_oid or _change(get, repo, "main", sha) == own:
            count += 1
    if ends is None and changed is None and any(PYPROJECT in key for key in own):
        try:
            ends = (merge_base(get, repo, "main", head), head)
        except Unread:
            ends = None  # read whole: flake_class fails closed
    ok, why = flake_class(
        get,
        repo,
        run,
        others,
        own if changed is None else changed,
        timeline.flaky,
        outside=outside,
        results_red=results_red,
        ends=ends,
    )
    return Retry(count, ok, why)


def _commit_tree(get: Get, repo: str, sha: str) -> str:
    commit = _read(get, f"/repos/{repo}/git/commits/{sha}")
    tree = commit.get("tree") if isinstance(commit, Mapping) else None
    oid = tree.get("sha") if isinstance(tree, Mapping) else None
    if not isinstance(oid, str) or not _SHA.fullmatch(oid):
        raise Unread(f"commit {sha} names no tree")
    return oid


def _queue_retry_note(
    get: Get,
    repo: str,
    run: Run,
    entry: Entry,
    built_on: str,
    failing: list[str],
    reasons: list[str],
    queue: Queue,
) -> Retry | str | None:
    """The retry note on a queue commit's red (0.4.0 A5, R2's re-enqueue reads it): its pull
    request's removals from the queue and the run's attempts counted, with the pull request's
    earlier heads as on a pull request's red, and flake-class read from the queue commit's own
    run, its failed tests held to the queue commit's change against its parent. None on a red
    whose every reason waits."""
    if all(r.startswith(WAITING) for r in reasons):
        return None
    try:
        found = retry(
            get,
            repo,
            run,
            _commit_tree(get, repo, entry.pr_head),
            [r for r in reasons if r not in failing],
            queue,
            pull=entry.number,
            head=entry.pr_head,
            changed=_change(get, repo, built_on, run.head_sha),
            ends=(built_on, run.head_sha),
        )
        if isinstance(found, Retry) and run.attempt > 1:
            # An attempt red only for jobs no runner took ran nothing of the change: its rerun
            # in place retried nothing, so it is outside the budget.
            spared = sum(
                _untaken_only_or_not(
                    _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/{n}/jobs", "jobs"),
                    run.id,
                    n,
                )
                for n in range(1, run.attempt)
            )
            found = Retry(max(found.count - spared, 0), found.flake_class, found.why)
        return found
    except (Unread, trust.Refused) as exc:
        return _unread(exc)


def _untaken_only_or_not(jobs: list[Mapping[str, Any]], run_id: int, attempt: int) -> bool:
    """:func:`_untaken_only`, with jobs its reading refuses read as red for more: such an attempt
    counts as a retry."""
    try:
        return _untaken_only(jobs, run_id, attempt)
    except Unread:
        return False


def _untaken_red(get: Get, repo: str, run: Run) -> bool:
    """Whether the run is on attempt 1 and red only for jobs no runner took (unread: not)."""
    if run.attempt != 1:
        return False
    try:
        jobs = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/1/jobs", "jobs")
        return _untaken_only(jobs, run.id)
    except Unread:
        return False


# ── A flake-class queue red's failed jobs, rerun in place (#5809 piece 3) ─────────────────────
#
# A queue commit's red posted at once makes GitHub drop the entry, and a re-enqueue runs the whole
# run again. A flake-class red with time left in the queue's check limit instead reruns only its
# failed jobs: the poster posts its verdict in progress, with no conclusion, so the queue keeps
# the entry; the poster's ``rerun`` job reruns those jobs, waits for that attempt and wakes the
# poster for it; and attempt 2 is judged by main's verdict in its ``results``, which names the
# keys red only on attempt 1 (``verdict.EARLIER_NOTICE``). That attempt's red is excused only when
# those keys are exactly the jobs the poster's own note names. Any other end posts attempt 1's red,
# once no rerun attempt still runs before the note's deadline: the fallback waits for one.
#
# A red only for jobs no runner took (GitHub cancels a hosted job no runner took about 15 minutes
# after it is created) ran nothing of the change, so it reruns in place without a flake-class red
# or a retry left, and an attempt red again only for such jobs reruns them again, each rerun ten
# minutes after the attempt before it, up to attempt :data:`RERUN_LAST_ATTEMPT`, while the wait
# and another attempt fit before the note's deadline. Those attempts are outside the retry budget.
# The attempt the rerun job stops at is judged; one with no runner again posts its red.

#: The fence an in-place rerun's note holds its run, its attempt, its deadline and its jobs in.
RERUN_FENCE = "merge-verdict-rerun"
#: At least this much of the queue's check limit is left for a rerun, and its longest failed job's
#: attempt-1 time plus :data:`RERUN_MARGIN_MINUTES` (a timed-out shard's rerun can take its whole
#: bound again): less, and the red posts at once for a re-enqueue, as before.
RERUN_FLOOR_MINUTES = 45
RERUN_MARGIN_MINUTES = 15
#: A note's deadline is this far before the queue's limit, so the fallback (merge-verdict.yml's
#: ``rerun-fallback``), whose wait for a rerun attempt still running ends there, posts its red
#: before GitHub times the entry out.
RERUN_FALLBACK_MINUTES = 12
#: The poller, and the fallback behind it, never wait longer than this, under each job's
#: 100-minute bound, and their pause.
RERUN_POLL_MINUTES = 95
RERUN_POLL_SECONDS = 30
#: A rerun whose failed jobs are only jobs no runner took (GitHub's hosted pool had none to give,
#: "The job was not acquired by Runner") reruns them again, in place, up to this attempt: three
#: more attempts after attempt 1, each after :data:`RERUN_UNTAKEN_WAIT_SECONDS`, so a slow pool
#: delays a merge instead of failing it. Such a rerun needs no retry left: no runner ran anything,
#: so it retries nothing of the change. A fourth attempt with no runner again posts its red.
RERUN_LAST_ATTEMPT = 4
RERUN_UNTAKEN_WAIT_SECONDS = 600
#: Main's merge queue's rule, read for its check limit (``check_response_timeout_minutes``).
QUEUE_RULE = "merge_queue"
_RED_JOBS = ("failure", "cancelled", "timed_out")
_RERUN_EXTERNAL = re.compile(r"([1-9][0-9]*)/1/rerun")


def _clock() -> datetime.datetime:
    """Now, in UTC: what each rerun's time is read against (the tests set it)."""
    return datetime.datetime.now(datetime.timezone.utc)


def _stamp(when: datetime.datetime) -> str:
    return when.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _moment(text: object) -> datetime.datetime | None:
    try:
        when = datetime.datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo is not None else None


@dataclass(frozen=True)
class RerunNote:
    """An in-place rerun the poster asked for: the queue commit's run, attempt 1's failed jobs
    it reruns, and when its fallback posts attempt 1's red instead."""

    run_id: int
    deadline: datetime.datetime
    jobs: tuple[str, ...]


def rerun_external(run_id: int) -> str:
    return f"{run_id}/1/rerun"


def rerun_note(check: Mapping[str, Any] | None) -> RerunNote | None:
    """*check*, the controller App's newest merge verdict on a queue commit
    (:func:`_newest_verdict`, which reads the App's alone, by its id: CORE R2), as an in-place
    rerun's note, or None when it is not one: in progress with no conclusion, its external id
    ``<run>/1/rerun``, and its fence naming that run, attempt 1, a deadline and at least one job.
    Anything else is no note, so it excuses nothing."""
    if not isinstance(check, Mapping) or check.get("status") == "completed":
        return None
    if check.get("conclusion") is not None:
        return None
    named = _RERUN_EXTERNAL.fullmatch(str(check.get("external_id") or ""))
    output = check.get("output")
    text = output.get("text") if isinstance(output, Mapping) else None
    if named is None or not isinstance(text, str):
        return None
    fenced = re.search(rf"```{RERUN_FENCE}\n(.*?)```", text, re.S)
    if fenced is None:
        return None
    fields: dict[str, list[str]] = {}
    for line in fenced.group(1).splitlines():
        word, _, value = line.partition(" ")
        fields.setdefault(word, []).append(value)
    run_id = int(named.group(1))
    stamps = fields.get("deadline", [])
    deadline = _moment(stamps[0]) if len(stamps) == 1 else None
    jobs = tuple(fields.get("job", []))
    if (
        fields.get("run") != [str(run_id)]
        or fields.get("attempt") != ["1"]
        or deadline is None
        or not jobs
        or len(set(jobs)) != len(jobs)
        or set(fields) - {"run", "attempt", "deadline", "job"}
    ):
        return None
    return RerunNote(run_id, deadline, tuple(sorted(jobs)))


def queue_check_minutes(get: Get, repo: str) -> int:
    """Main's merge queue's check limit: a required check with no conclusion by then fails and
    the queue drops the entry. Read from main's rules (``rules/branches/main``), never assumed."""
    rules = _read(get, f"/repos/{repo}/rules/branches/main")
    found = [
        rule.get("parameters", {}).get("check_response_timeout_minutes")
        for rule in (rules if isinstance(rules, list) else [])
        if isinstance(rule, Mapping)
        and rule.get("type") == QUEUE_RULE
        and isinstance(rule.get("parameters"), Mapping)
    ]
    if len(found) != 1 or _int(found[0]) is None or found[0] <= 0:
        raise Unread(f"main's rules name {len(found)} merge queue check limits, not one")
    return int(found[0])


def _entry_id(name: str) -> str:
    """A matrix entry's catalogue job id: ``python-suite (1/3)`` is ``python-suite``'s."""
    return name.split(" (", 1)[0]


def _waits() -> frozenset[str]:
    """Every catalogue job that waits for another (its ``after``) or that another waits for: it
    runs in a stage after the first, or in ``build``, so a rerun of it reruns the stages that
    need it too. Only a job of neither kind runs in ``test``, whose one dependent is ``results``
    (``plan.stage_jobs``), so only its rerun reruns exactly itself and ``results`` (CORE G1)."""
    jobs = catalogue.read().jobs
    return frozenset({j.id for j in jobs if j.after} | {a for j in jobs for a in j.after})


def _red_jobs(jobs: list[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [j for j in jobs if j.get("name") != RESULTS_JOB and j.get("conclusion") in _RED_JOBS]


def _untaken(job: Mapping[str, Any], run_id: int, attempt: int = 1) -> bool:
    """Whether no runner took the *attempt*'s *job*, read as main's verdict reads it
    (``verdict.listed_job``, then ``verdict.never_acquired``): completed and cancelled, with no
    step, no runner name and no runner id, never "cancelled" alone. A job it refuses is unread."""
    try:
        listed = verdict.listed_job(
            dict(job), run_id=run_id, attempt=attempt, where=f"attempt {attempt}'s jobs"
        )
    except verdict.Refused as exc:
        raise Unread(str(exc)) from None
    return verdict.never_acquired(listed)


def _untaken_or_not(job: Mapping[str, Any], run_id: int, attempt: int = 1) -> bool:
    """:func:`_untaken`, with a job its reading refuses read as one a runner took: it is then
    held to main's verdict naming it red earlier, never excused for having no runner."""
    try:
        return _untaken(job, run_id, attempt)
    except Unread:
        return False


def _untaken_only(jobs: list[Mapping[str, Any]], run_id: int, attempt: int = 1) -> bool:
    """Whether the *attempt*'s *jobs* are red for some jobs and only ones no runner took."""
    red = _red_jobs(jobs)
    return bool(red) and all(_untaken(j, run_id, attempt) for j in red)


def _attempt_need(jobs: list[Mapping[str, Any]], run_id: int) -> datetime.timedelta:
    """What one more attempt is given to complete: the longest that any of attempt 1's *jobs* a
    runner took ran (a shard no runner took names no time it ran), and one poll at least."""
    took = [
        _job_time(j, "completed_at") - _job_time(j, "started_at")
        for j in jobs
        if j.get("status") == "completed" and not _untaken_or_not(j, run_id)
    ]
    return max([datetime.timedelta(seconds=RERUN_POLL_SECONDS), *took])


def _fits(need: datetime.timedelta, ceiling: datetime.datetime) -> bool:
    """Whether the wait before a rerun of jobs no runner took, then an attempt that takes *need*,
    end before *ceiling*: one that cannot would hold a runner for a red."""
    wait = datetime.timedelta(seconds=RERUN_UNTAKEN_WAIT_SECONDS)
    return _clock() + wait + need < ceiling


def _reruns_again(get: Get, repo: str, run_id: int, attempt: int, note: RerunNote) -> bool:
    """Whether the rerun job reruns the run's completed *attempt* once more: it is before
    :data:`RERUN_LAST_ATTEMPT`, and red only for jobs no runner took, each one the note's."""
    if not 2 <= attempt < RERUN_LAST_ATTEMPT:
        return False
    jobs = _pages(get, f"/repos/{repo}/actions/runs/{run_id}/attempts/{attempt}/jobs", "jobs")
    names = {str(j.get("name") or "") for j in _red_jobs(jobs)}
    return names <= set(note.jobs) and _untaken_only(jobs, run_id, attempt)


def _rerun_waits(get: Get, repo: str, run: Run, note: RerunNote) -> bool:
    """Whether the sweep leaves the note's completed *run* to its rerun job, which reruns it once
    more (:func:`_reruns_again`) when the wait and another attempt fit before the note's deadline.
    A read that gives no answer leaves it to be judged, which posts its red."""
    try:
        first = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/1/jobs", "jobs")
        return _reruns_again(get, repo, run.id, run.attempt, note) and _fits(
            _attempt_need(first, run.id), note.deadline
        )
    except Unread:
        return False


def _rerun_plan(
    get: Get, repo: str, run: Run, sha: str, reasons: list[str], failing: list[str], retried: object
) -> RerunNote | str:
    """The in-place rerun of attempt 1's failed jobs, or why there is none, so the red posts: it
    is attempt 1 of the run; its red is flake-class (the retry note's :func:`flake_class`) with a
    retry left, or only jobs no runner took (which need neither, and the queue's time for the
    pool's wait too, :data:`RERUN_UNTAKEN_WAIT_SECONDS`); every reason is its ``results``' (no
    gate, contract, queue or change reason); every red job is named once and, on a flake-class
    red, a flake-class job's, failed, cancelled or timed out; none was cut short but one no runner
    took (CORE N3); and the queue's check limit leaves at least
    :data:`RERUN_FLOOR_MINUTES`, and the longest red job's attempt-1 time and
    :data:`RERUN_MARGIN_MINUTES`, from the earlier of the queue commit's commit time and the run's
    creation."""
    if run.attempt != 1:
        return f"it is attempt {run.attempt}: only attempt 1's failed jobs rerun in place, once"
    if not failing or set(reasons) != set(failing):
        return "it is red for more than its results"
    jobs = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/1/jobs", "jobs")
    red = _red_jobs(jobs)
    names = [str(j.get("name") or "") for j in red]
    # Red only for jobs no runner took: they ran nothing, so their rerun retries nothing of the
    # change and needs no retry left, nor a flake-class red. Any other red needs both.
    untaken = _untaken_only(jobs, run.id)
    if not untaken and (not isinstance(retried, Retry) or not retried.flake_class):
        return "its red is not flake-class"
    if not untaken and isinstance(retried, Retry) and retried.count >= RETRIES:
        return "its retry budget is spent"
    if not red or len(set(names)) != len(names):
        return "its red jobs are not each named once"
    if not untaken and not all(_flake_job(n) for n in names):
        return "its red jobs are not each a flake-class job's, named once"
    cut = [
        str(j.get("name") or "")
        for j in red
        if j.get("conclusion") != "failure" and not _untaken(j, run.id)
    ]
    if cut:
        # A job cut short may have left no attempt-1 record, and then main's verdict reads it
        # "missing on attempt 1" on the rerun: no notice, a red after the rerun's wait (CORE N3).
        # A job no runner took is not one: it ran nothing and left no record, and main's verdict
        # fills such a job from the first attempt that runs it (``verdict.never_acquired``).
        return f"`{cut[0]}` was cancelled or timed out: its attempt-1 record may be missing"
    waits = _waits()
    alone = [n for n in names if _entry_id(n) in waits]
    if alone:
        return (
            f"`{alone[0]}` is a job that waits or is waited on: its rerun would rerun jobs that"
            " need it, beside `results`"
        )
    limit = queue_check_minutes(get, repo)
    raw = _read(get, f"/repos/{repo}/actions/runs/{run.id}")
    start = _queue_start(get, repo, run.id, raw, sha)
    longest = max((_job_time(j, "completed_at") - _job_time(j, "started_at") for j in red))
    left = start + datetime.timedelta(minutes=limit) - _clock()
    need = max(
        datetime.timedelta(minutes=RERUN_FLOOR_MINUTES),
        longest + datetime.timedelta(minutes=RERUN_MARGIN_MINUTES),
    )
    if untaken:
        need += datetime.timedelta(seconds=RERUN_UNTAKEN_WAIT_SECONDS)  # the pool's wait first
    if left < need:
        return (
            f"{int(left.total_seconds() // 60)} of the queue's {limit} minutes are left, under the"
            f" {int(need.total_seconds() // 60)} a rerun of its failed jobs needs"
        )
    deadline = start + datetime.timedelta(minutes=limit - RERUN_FALLBACK_MINUTES)
    return RerunNote(run.id, deadline, tuple(sorted(names)))


def _queue_start(get: Get, repo: str, run_id: int, raw: object, sha: str) -> datetime.datetime:
    """The earlier of run *run_id*'s creation (*raw*, as read) and its queue commit *sha*'s
    commit time: where the queue's check limit is counted from."""
    commit = _read(get, f"/repos/{repo}/git/commits/{sha}")
    committer = commit.get("committer") if isinstance(commit, Mapping) else None
    times = [
        _moment(raw.get("created_at") if isinstance(raw, Mapping) else None),
        _moment(committer.get("date") if isinstance(committer, Mapping) else None),
    ]
    if any(t is None for t in times):
        raise Unread(f"run {run_id} or its queue commit {sha} names no time it began")
    return min(t for t in times if t is not None)


def _rerun_posting(
    run: Run, sha: str, note: RerunNote, retried: Retry, *, untaken: bool = False
) -> Posting:
    """The note an in-place rerun posts: in progress, no conclusion, so the queue keeps the entry;
    its fence what :func:`rerun_note` reads back. *untaken*: attempt 1 is red only for jobs no
    runner took."""
    named = ", ".join(f"`{j}`" for j in note.jobs)
    why = (
        "This queue commit's red is only jobs no runner took, so they rerun in place, about"
        f" {RERUN_UNTAKEN_WAIT_SECONDS // 60} minutes apart up to attempt {RERUN_LAST_ATTEMPT},"
        " while the queue keeps its entry (#5809):"
        if untaken
        else "This queue commit's red is flake-class, so its failed jobs rerun in place while the"
        " queue keeps its entry (#5809):"
    )
    summary = "\n".join(
        [
            why,
            "",
            *[f"- {line}" for line in retried.lines()],
            f"- rerun: {named}",
            f"- by {_stamp(note.deadline)}, or its fallback posts attempt 1's red",
            "",
            f"From Merge run {run.url or run.id}, attempt 1.",
        ]
    )
    text = (
        f"```{RERUN_FENCE}\nrun {run.id}\nattempt 1\ndeadline {_stamp(note.deadline)}\n"
        + "".join(f"job {j}\n" for j in note.jobs)
        + "```\n"
    )
    title = f"Rerunning in place: attempt 1's failed jobs ({', '.join(note.jobs)})"
    output = {"title": title[:255], "summary": summary, "text": text}
    return Posting(sha, "", output, run.url, rerun_external(run.id), status="in_progress")


def rerun_reasons(get: Get, repo: str, run: Run, note: RerunNote) -> tuple[list[str], list[str]]:
    """Rule 4 for a queue commit's rerun attempt (#5809): why its ``results`` are not green on
    every attempt with the poster's own note excusing attempt 1, and the last attempt's
    ``results`` runner's labels. Read only on the in-place path (CORE G2): a queue commit's run,
    its attempt 2 to :data:`RERUN_LAST_ATTEMPT`, with the App's note on attempt 1. The attempts
    before the last are excused only when attempt 1's red jobs are exactly the note's, and each
    attempt after it but the last was red only for jobs no runner took (``verdict.never_acquired``,
    never "cancelled" alone), each one the attempt before it reran. The last attempt, *k*, is
    excused only when: it reran exactly the jobs attempt *k* - 1 had red and ``results`` (CORE
    G1: a job reran when it started at or after the attempt's ``run_started_at``, since GitHub
    gives a carried job a new id but its old times; a missing time is unread; a skipped job ran
    nothing, though GitHub starts its skipped matrix placeholders again on every rerun); its own
    listing shows every job but ``results`` ``success`` or ``skipped`` (the proof, as #5848's is),
    and a listing red again only for jobs no runner took reads that no runner took them on
    attempts 1 to *k*; and its ``results`` passed, or its annotations hold exactly one
    ``verdict.EARLIER_NOTICE``, a JSON list of distinct names equal to the note's jobs a runner
    took on attempt 1 (CORE G3): main's verdict's word that each is green now and nothing else is
    red. A job no runner took on attempt 1 ran nothing to be red earlier: main's verdict fills it
    from the first attempt that ran it. Two such notices are unread."""
    last = run.attempt
    if run.id != note.run_id or not 2 <= last <= RERUN_LAST_ATTEMPT or run.event != QUEUE_EVENT:
        return [f"run {run.id}'s attempt {run.attempt} is not its note's rerun"], []
    first = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/1/jobs", "jobs")
    reasons: list[str] = []
    first_red = _red_jobs(first)
    red = {str(j.get("name") or "") for j in first_red}
    if red != set(note.jobs):
        reasons.append("attempt 1's red jobs are not the ones its rerun note names")
    untaken_first = {str(j.get("name") or "") for j in first_red if _untaken_or_not(j, run.id)}
    asked = set(note.jobs)
    for attempt in range(2, last):
        jobs = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/{attempt}/jobs", "jobs")
        again = _red_jobs(jobs)
        names = {str(j.get("name") or "") for j in again}
        if not again or not names <= asked or not all(_untaken(j, run.id, attempt) for j in again):
            reasons.append(
                f"attempt {attempt} was red for more than jobs no runner took, which its rerun"
                f" reran: {', '.join(sorted(names)) or 'nothing'}"
            )
            break
        asked = names
    latest = _pages(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/{last}/jobs", "jobs")
    began = _read(get, f"/repos/{repo}/actions/runs/{run.id}/attempts/{last}")
    since = _moment(began.get("run_started_at") if isinstance(began, Mapping) else None)
    if since is None:
        raise Unread(f"attempt {last} of run {run.id} names no time it started")
    # A skipped job ran nothing: GitHub starts a run's skipped matrix placeholders (`matrix.key`)
    # again on every rerun of its failed jobs (runs 46430537343, 46441858542): no rerun.
    rerun = {
        str(j.get("name") or "")
        for j in latest
        if j.get("conclusion") != "skipped" and _job_time(j, "started_at") >= since
    }
    if rerun != {*asked, RESULTS_JOB}:
        before = "attempt 1's failed jobs" if last == 2 else f"attempt {last - 1}'s failed jobs"
        reasons.append(
            f"attempt {last} did not rerun exactly {before} and `results`:"
            f" {', '.join(sorted(rerun)) or 'nothing'}"
        )
    unclean = [
        j
        for j in latest
        if j.get("name") != RESULTS_JOB
        and not (j.get("status") == "completed" and j.get("conclusion") in ("success", "skipped"))
    ]
    shown = ", ".join(sorted(str(j.get("name") or "") for j in unclean))
    untaken_now = bool(unclean) and all(
        j.get("status") == "completed" and _untaken(j, run.id, last) for j in unclean
    )
    if untaken_now:
        reasons.append(f"no runner took {shown} on attempts 1 to {last}")
    elif unclean:
        reasons.append(f"attempt {last}'s listing shows {shown} other than green")
    found = [j for j in latest if j.get("name") == RESULTS_JOB]
    labels: list[str] = []
    if len(found) != 1:
        return [*reasons, f"attempt {last} has {len(found)} `{RESULTS_JOB}` jobs, not one"], labels
    job = found[0]
    raw = job.get("labels")
    labels = [str(x) for x in raw] if isinstance(raw, list) else []
    expected = set(note.jobs) - untaken_first
    if job.get("status") != "completed":
        reasons.append(f"attempt {last}'s `{RESULTS_JOB}` is {job.get('status')!r}")
    elif job.get("conclusion") == "failure" and untaken_now:
        pass  # red for the jobs no runner took on any attempt: the reason above says so
    elif job.get("conclusion") == "failure":
        job_id = _int(job.get("id"))
        if job_id is None:
            raise Unread(f"attempt {last}'s `{RESULTS_JOB}` job has no id to read its notices from")
        notes = _all_pages(get, f"/repos/{repo}/check-runs/{job_id}/annotations")
        these = [
            n.get("message")
            for n in notes
            if n.get("title") == verdict.EARLIER_NOTICE and n.get("annotation_level") == "notice"
        ]
        if len(these) > 1:
            raise Unread(
                f"attempt {last}'s `{RESULTS_JOB}` writes {len(these)} notices of keys red only on"
                f" {'attempt 1' if last == 2 else 'an earlier attempt'}, where main's verdict"
                " writes one"
            )
        try:
            named = json.loads(these[0]) if these and isinstance(these[0], str) else None
        except ValueError:
            named = None
        if (
            not isinstance(named, list)
            or not all(isinstance(n, str) for n in named)
            or len(set(named)) != len(named)
        ):
            reasons.append(
                f"attempt {last}'s `{RESULTS_JOB}` is 'failure' for more than the jobs it reran"
            )
        elif set(named) != expected:
            reasons.append(
                f"attempt {last}'s `{RESULTS_JOB}` is red only on attempt 1 for"
                f" {', '.join(sorted(named))}, not for the jobs its rerun note names"
            )
    elif job.get("conclusion") != "success":
        reasons.append(f"attempt {last}'s `{RESULTS_JOB}` is {job.get('conclusion')!r}")
    return reasons, labels


# ── A queue commit of main's merge queue (0.4.0 A1) ─────────────────────────────────────────

#: Main's merge queue in one read: each entry's place, its queue commit and the commit it was
#: built on, and its pull request's number, state, base and head. An entry the queue has not
#: built yet has no commits.
QUEUE_QUERY = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    mergeQueue(branch: "main") {
      entries(first: 100) {
        totalCount
        nodes {
          position
          headCommit { oid }
          baseCommit { oid }
          pullRequest { number state baseRefName headRefOid }
        }
      }
    }
  }
}
"""
#: A comparison that changes this many files or more is more than the API lists whole.
COMPARE_FILES = 300


@dataclass(frozen=True)
class Entry:
    """One entry of main's merge queue, as GitHub lists it."""

    position: int
    #: The commit the queue built for it, and the commit it built it on ("" before it is built).
    queue_commit: str
    built_on: str
    number: int
    state: str
    base: str
    pr_head: str


def queue_entries(query: Query, repo: str) -> list[Entry]:
    """Main's merge queue, in its order, from one GraphQL read; :class:`Unread` for any answer
    this does not read whole."""
    owner, name = repo.split("/", 1)
    try:
        answer = query(QUEUE_QUERY, {"owner": owner, "name": name})
        queue = answer["data"]["repository"]["mergeQueue"]
        if queue is None:
            return []
        listed = queue["entries"]
        if int(listed["totalCount"]) != len(listed["nodes"]):
            raise Unread("main's merge queue holds more entries than one read lists")
        found = []
        for node in listed["nodes"]:
            pull = node["pullRequest"]
            queue_commit, built_on = (
                str((node[key] or {}).get("oid") or "") for key in ("headCommit", "baseCommit")
            )
            if not all(c == "" or _SHA.fullmatch(c) for c in (queue_commit, built_on)):
                raise Unread("an entry of main's merge queue names a commit that is no commit id")
            head = str(pull["headRefOid"])
            if not _SHA.fullmatch(head):
                raise Unread(f"pull request {pull['number']} in main's merge queue names no head")
            found.append(
                Entry(
                    int(node["position"]),
                    queue_commit,
                    built_on,
                    int(pull["number"]),
                    str(pull["state"]),
                    str(pull["baseRefName"]),
                    head,
                )
            )
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise Unread(f"main's merge queue gave no answer this reads: {exc}") from exc
    return sorted(found, key=lambda e: e.position)


def commit_parents(get: Get, repo: str, sha: str) -> list[str]:
    commit = _read(get, f"/repos/{repo}/git/commits/{sha}")
    parents = commit.get("parents") if isinstance(commit, Mapping) else None
    if not isinstance(parents, list):
        raise Unread(f"commit {sha} lists no parents")
    found = [p.get("sha") if isinstance(p, Mapping) else None for p in parents]
    if not all(isinstance(p, str) and _SHA.fullmatch(p) for p in found):
        raise Unread(f"commit {sha} names a parent that is no commit id")
    return [str(p) for p in found]


def _change(get: Get, repo: str, base: str, head: str) -> dict[tuple[str, str], object]:
    """Each file the comparison ``base...head`` changes, by its path and the path it came from:
    its ``+/-`` lines, or, where the API gives no patch (a binary file, or a patch too long to
    send), the blob it ends as."""
    answer = _read(get, f"/repos/{repo}/compare/{base}...{head}")
    files = answer.get("files") if isinstance(answer, Mapping) else None
    if not isinstance(files, list):
        raise Unread(f"the comparison {base}...{head} lists no files")
    if len(files) >= COMPARE_FILES:
        raise Unread(f"the comparison {base}...{head} changes {COMPARE_FILES} files or more")
    found: dict[tuple[str, str], object] = {}
    for item in files:
        path = item.get("filename") if isinstance(item, Mapping) else None
        if not isinstance(path, str) or not path:
            raise Unread(f"the comparison {base}...{head} names a file without a path")
        key = (path, str(item.get("previous_filename") or path))
        patch = item.get("patch")
        if isinstance(patch, str):
            lines = [line for line in patch.splitlines() if line[:1] in ("+", "-")]
            found[key] = sorted(lines)
        else:
            found[key] = ("blob", str(item.get("sha") or ""))
    return found


def change_reasons(
    get: Get, repo: str, built_on: str, queue_commit: str, pr_head: str
) -> list[str]:
    """Why the queue commit's change against the commit it was built on is not exactly its pull
    request's own change (the head against its merge base with main): the same files, each with
    the same ``+/-`` lines. Context lines are not compared, so a change that applies on a moved
    base is still the same change."""
    queued = _change(get, repo, built_on, queue_commit)
    own = _change(get, repo, "main", pr_head)
    reasons: list[str] = []
    for key in sorted(set(queued) | set(own)):
        path = key[0]
        if key not in own:
            reasons.append(f"the queue commit changes `{path}`, which its pull request does not")
        elif key not in queued:
            reasons.append(f"the queue commit leaves out its pull request's change to `{path}`")
        elif queued[key] != own[key]:
            reasons.append(f"the queue commit changes `{path}` otherwise than its pull request")
    return reasons


def decide_queue(
    get: Get,
    repo: str,
    run: Run,
    controller_revision: str,
    queue: Queue | None,
    *,
    ended: bool = False,
) -> Outcome:
    """A queue commit's run (the module's "A queue commit" rules). A flake-class red on attempt 1
    with time left, or one only for jobs no runner took, posts the in-place rerun's note instead
    (:func:`_rerun_plan`), and the run's last rerun attempt under that note is judged by
    :func:`rerun_reasons`. With *ended* (``decide
    --rerun-ended``, the poster's fallback or the sweep past a note's deadline), *run* is attempt 1
    under the note, and its red posts, with no rerun asked again."""
    if queue is None:
        return Outcome(why=f"run {run.id} is a queue run, judged only with the queue's read")
    named = QUEUE_BRANCH.fullmatch(run.branch)
    if named is None:
        return Outcome(why=f"run {run.id} is on {run.branch!r}, which names no queue entry")
    number, built_on, sha = int(named["number"]), named["built_on"], run.head_sha
    try:
        newest = _newest_verdict(get, repo, sha, queue.app)
    except Unread as exc:
        return Outcome(why=f"queue commit {sha}'s verdicts are unread, so none is posted: {exc}")
    note = rerun_note(newest)
    if note is not None and note.run_id != run.id:
        return Outcome(why=f"queue commit {sha}'s failed jobs rerun in place in run {note.run_id}")
    if note is not None and run.attempt == 1 and not ended:
        return Outcome(why=f"run {run.id}'s failed jobs rerun in place: its attempt 2 is judged")
    if ended and (run.attempt != 1 or (note is None and newest is not None)):
        return Outcome(why=f"queue commit {sha} has no rerun of run {run.id} waiting to end")
    if note is None and newest is not None and not _waiting(newest):
        return Outcome(why=f"queue commit {sha} has its verdict: it is never posted again")
    contract: Contract | None = None
    changed: list[str] = []
    reasons: list[str] = []
    try:
        entries = queue_entries(queue.query, repo)
        mine = [e for e in entries if e.queue_commit == sha]
        if not mine:
            return Outcome(why=f"{sha} is no entry of main's merge queue now: nothing waits on it")
        if len(mine) != 1:
            raise Unread(f"main's merge queue lists {len(mine)} entries for the one commit {sha}")
        (entry,) = mine
        base = main_tip(get, repo)
        ahead = [e for e in entries if e.position < entry.position and e.queue_commit]
        expected = ahead[-1].queue_commit if ahead else base
        if entry.number != number:
            reasons.append(f"the queue lists it for #{entry.number}, its branch names #{number}")
        if (entry.state, entry.base) != ("OPEN", "main"):
            reasons.append(
                f"#{entry.number} is {entry.state} into {entry.base}, not open into main"
            )
        parents = commit_parents(get, repo, sha)
        reasons += queue_message_reasons(get, repo, sha)
        if parents != [built_on] or entry.built_on != built_on:
            reasons.append(
                f"it is built on {', '.join(parents) or 'nothing'}, the queue says "
                f"{entry.built_on or 'nothing'} and its branch {built_on}: not one commit"
            )
        if built_on != expected:
            reasons.append(
                f"it is built on {built_on}, which is neither main's tip nor the queue commit of"
                " the entry ahead, so a tree main would reach was never judged"
            )
        verdict = _newest_verdict(get, repo, entry.pr_head, queue.app)
        if verdict is None or verdict.get("conclusion") != "success":
            said = "missing" if verdict is None else repr(verdict.get("conclusion"))
            reasons.append(
                f"its pull request's head {entry.pr_head} has no green merge verdict ({said})"
            )
        reasons += change_reasons(get, repo, built_on, sha, entry.pr_head)
        tree_oid, queue_tree = api_tree(get, repo, sha)
        _, base_tree = api_tree(get, repo, base)
        comparison = trust.compare_trees(base_tree, queue_tree, base=base, head=sha)
        changed = [] if comparison.trusted else [c.path for c in comparison.changes]
        if note is not None and not ended:
            failing, labels = rerun_reasons(get, repo, run, note)
        else:
            failing, labels, _, _ = results_reasons(get, repo, run)
        reasons += failing
        if ended:
            # With no note at all, the note never posted (CORE S1): attempt 1's red posts, so the
            # entry is not left to the queue's limit with no verdict.
            reasons.append(
                f"its failed jobs' rerun in place (run {run.id}) ended with no verdict on it by"
                f" {_stamp(note.deadline)}"
                if note is not None
                else f"its failed jobs' rerun in place (run {run.id}) ended: its note never posted"
            )
        gates = queue_gate_reading(get, repo, sha, base_tree, queue_tree)
        reasons += gates.reasons
        if changed:
            contract = contract_run(get, repo, sha, base)
            if contract is not None and contract.status == "completed":
                if contract.conclusion != "success":
                    reasons.append(
                        "main's CI contract fails on its definitions: contract run "
                        f"{contract.url or contract.id} is {contract.conclusion!r}"
                    )
        records = evidence(get, repo, run) if not reasons else {}
        if not reasons and not records:
            reasons.append(f"the run has no `{RECORD_PREFIX}*` artifact, so no evidence")
        flakes = passed_flakes(get, repo, run) if not reasons else []
    except (Unread, trust.Refused) as exc:
        return Outcome(posting=_red(run, [*reasons, _unread(exc)], sha))
    # A queue commit that changes a definition: main's contract runs over it, at main's tip, and
    # its verdict waits for it, as a pull request's head's does. GitHub built it from an entry a
    # maintainer queued, so no approval gate stands before it.
    start = sha if changed and contract is None else None
    judged = changed and contract is not None and contract.status == "completed"
    cleanup = CONTRACT_PREFIX + sha if judged else None
    if changed and not judged:
        running = (
            "is started"
            if contract is None
            else f"is {contract.status!r}: contract run {contract.url or contract.id}"
        )
        reasons.append(f"{WAITING_CONTRACT}{running}")
    if reasons:
        retried = _queue_retry_note(get, repo, run, entry, built_on, failing, reasons, queue)
        detail: list[str] = []
        untaken = not ended and note is None and _untaken_red(get, repo, run)
        if (
            not ended
            and note is None
            and isinstance(retried, Retry)
            and (retried.flake_class or untaken)
        ):
            try:
                plan = _rerun_plan(get, repo, run, sha, reasons, failing, retried)
            except (Unread, trust.Refused) as exc:
                plan = _unread(exc)
            if isinstance(plan, RerunNote) and isinstance(retried, Retry):
                posting = _rerun_posting(run, sha, plan, retried, untaken=untaken)
                return Outcome(posting=posting, base=base, rerun=run.id)
            detail = [f"- no rerun in place: {plan}"]
        return Outcome(
            posting=_red(run, reasons, sha, None, retried, detail),
            dispatch=start,
            base=base,
            cleanup=cleanup,
        )
    toolchain = {
        "runner": ",".join(labels) or "unnamed",
        "definitions": base,
        **gates.passed,
        "queue_pull_request": str(entry.number),
        "queue_pull_request_head": entry.pr_head,
        "queue_built_on": built_on,
        "queue_pull_request_verdict": str(verdict.get("id") if verdict else ""),
    }
    ran = [f"- the definitions that ran are main's at `{base}`"]
    if changed and contract is not None:
        toolchain = {**toolchain, "definitions": sha, "contract": contract.url or str(contract.id)}
        ran = [
            f"- the definitions that ran are its own: it changes {len(changed)} "
            f"({_names(changed)}) against main's tip",
            f"- main's CI contract at `{base}` passed over them: contract run "
            f"{contract.url or contract.id}",
        ]
    receipt = {
        "controller_revision": controller_revision,
        "head_sha": sha,
        "tree_oid": tree_oid,
        "external_revisions": {},
        "toolchain": toolchain,
        "evidence_digests": records,
    }
    summary = "\n".join(
        [
            f"Judged by its own Merge run: every attempt of Merge run {run.url or run.id} "
            "was green.",
            f"- the queue commit of #{entry.number}, built on `{built_on}`, which is "
            + ("main's tip" if built_on == base else "the queue commit of the entry ahead"),
            "- its change is its pull request's own, file by file and line by line",
            "- its message, which is what lands, carries no marker that would start no run on main",
            f"- its pull request's head `{entry.pr_head}` has a green merge verdict, which holds"
            " its dependency review, its commit policy and CodeQL",
            *[f"- {line}, on the tree main would reach" for line in gates.lines],
            *ran,
            f"- {len(records)} job records, their digests in the receipt below",
            *(
                [
                    f"- the flake rule passed {len(flakes)} failed test(s), each of which passed"
                    " alone in a new process, in a file this change does not touch: "
                    + ", ".join(f"`{n}`" for n in flakes)
                ]
                if flakes
                else []
            ),
        ]
    )
    output = merge_verdict.render_output(
        receipt,
        title=(
            f"Green: every planned job passed on #{entry.number}'s queue commit"
            + flakes_note(flakes)
        )[:255],
        summary=summary,
    )
    posting = Posting(sha, "success", output, run.url, f"{run.id}/{run.attempt}")
    return Outcome(posting=posting, cleanup=cleanup)


# ── The contract run ──────────────────────────────────────────────────────────────────────────


def _call(api: Api, method: str, path: str, body: Mapping[str, object] | None, ok: int) -> Any:
    status, answer = api(method, path, body)
    if status != ok:
        raise RuntimeError(f"{method} {path} answered {status}: {answer!r}")
    return answer


def _branch(head: str) -> str:
    if not _SHA.fullmatch(head):
        raise ValueError(f"a contract run is made for a full commit id, not {head!r}")
    return CONTRACT_PREFIX + head


def make_contract_branch(api: Api, repo: str, head: str, base: str) -> str:
    """Point the head's contract branch at ``base``, ``main``'s tip, making it or moving it; the
    branch. No commit is made: the branch is ``main``'s tip itself, so every push trigger there is
    ``main``'s, and none starts on a branch but ``main``."""
    branch = _branch(head)
    if not _SHA.fullmatch(base):
        raise ValueError(f"--base must be a full commit id: {base}")
    status, _ = api("GET", f"/repos/{repo}/git/ref/heads/{branch}", None)
    if status == 404:
        _call(
            api,
            "POST",
            f"/repos/{repo}/git/refs",
            {"ref": f"refs/heads/{branch}", "sha": base},
            201,
        )
    elif status == 200:
        moved = {"sha": base, "force": True}
        _call(api, "PATCH", f"/repos/{repo}/git/refs/heads/{branch}", moved, 200)
    else:
        raise RuntimeError(f"the branch {branch} could not be read ({status})")
    return branch


def dispatch(api: Api, repo: str, branch: str) -> None:
    """Run ``main``'s contract.yml on the head's contract branch, naming the head."""
    head = branch.removeprefix(CONTRACT_PREFIX)
    if _branch(head) != branch:
        raise ValueError(f"{branch} is not a contract branch")
    name = CONTRACT_WORKFLOW.rsplit("/", 1)[-1]
    path = f"/repos/{repo}/actions/workflows/{name}/dispatches"
    _call(api, "POST", path, {"ref": branch, "inputs": {"head": head}}, 204)


#: The poster's own workflow, which the rerun's wake dispatches on main for its queue commit.
POSTER_WORKFLOW = "merge-verdict.yml"


def rerun_in_place(
    get: Get,
    api: Api,
    repo: str,
    run_id: int,
    app: int,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """The poster's ``rerun`` job (#5809): rerun a queue commit's failed jobs in place, wait for
    that attempt, then wake the poster on main for its queue commit. ``""`` once the wake is sent;
    else why not, and the job's fallback then posts attempt 1's red. Before it reruns anything it
    reads the run again (CORE R1): this repository's merge.yml, a ``merge_group`` run on a queue
    branch, attempt 1, completed ``failure``; the App's newest verdict on its queue commit is this
    run's note, its deadline not passed; and attempt 1's red jobs are exactly the note's. It waits
    until the note's deadline at most, and :data:`RERUN_POLL_MINUTES` (CORE's refinement): a red
    after GitHub dropped the entry would be no use. An attempt red only for jobs no runner took,
    attempt 1 included, waits :data:`RERUN_UNTAKEN_WAIT_SECONDS` before its rerun, and an attempt
    red again only for such jobs, each the note's, reruns again up to
    :data:`RERUN_LAST_ATTEMPT` (:func:`_reruns_again`), while the wait and the longest job a runner
    took on attempt 1 fit before that ceiling (:func:`_fits`); attempt 1 with no time for that
    reruns nothing, and its fallback posts its red. Any other attempt, or anyone else's rerun, is
    no rerun of the note's."""
    raw = _read(get, f"/repos/{repo}/actions/runs/{run_id}")
    if not isinstance(raw, Mapping):
        raise Unread(f"run {run_id} is not an object")
    repository = raw.get("repository")
    head = raw.get("head_sha")
    if (
        not isinstance(repository, Mapping)
        or repository.get("full_name") != repo
        or raw.get("path") != MERGE_WORKFLOW
        or raw.get("event") != QUEUE_EVENT
        or not QUEUE_BRANCH.fullmatch(str(raw.get("head_branch") or ""))
        or not isinstance(head, str)
        or not _SHA.fullmatch(head)
    ):
        return f"run {run_id} is not this repository's merge.yml run of a queue commit"
    if _int(raw.get("run_attempt")) != 1 or raw.get("status") != "completed":
        return f"run {run_id} is attempt {raw.get('run_attempt')!r}, {raw.get('status')!r}"
    if raw.get("conclusion") != "failure":
        return f"run {run_id} concluded {raw.get('conclusion')!r}, not 'failure'"
    note = rerun_note(_newest_verdict(get, repo, head, app))
    if note is None or note.run_id != run_id:
        return f"the App's newest verdict on {head} is no rerun note of run {run_id}"
    jobs = _pages(get, f"/repos/{repo}/actions/runs/{run_id}/attempts/1/jobs", "jobs")
    red = sorted(str(j.get("name") or "") for j in _red_jobs(jobs))
    if tuple(red) != note.jobs:
        return f"attempt 1's red jobs are {', '.join(red)}, not the note's"
    ceiling = min(note.deadline, _clock() + datetime.timedelta(minutes=RERUN_POLL_MINUTES))
    if _clock() >= ceiling:
        return f"the note's deadline, {_stamp(note.deadline)}, has passed"
    # Red only for jobs no runner took: the pool had none, so each rerun waits for it first.
    untaken = _untaken_only(jobs, run_id)
    need = _attempt_need(jobs, run_id)
    if untaken and not _fits(need, ceiling):
        return f"no time is left before {_stamp(ceiling)} to wait for a runner and rerun"
    attempt = 1
    while True:
        if untaken:
            sleep(RERUN_UNTAKEN_WAIT_SECONDS)
        rerun_path = f"/repos/{repo}/actions/runs/{run_id}/rerun-failed-jobs"
        status, answer = api("POST", rerun_path, None)
        if status != 201:
            if attempt == 1:
                return f"GitHub did not rerun the failed jobs ({status}): {answer!r}"
            break  # the poster judges the attempt that ran
        attempt += 1
        while True:
            sleep(RERUN_POLL_SECONDS)
            now = _read(get, f"/repos/{repo}/actions/runs/{run_id}")
            listed = _int(now.get("run_attempt")) if isinstance(now, Mapping) else None
            if listed is not None and listed > attempt:
                return f"run {run_id} is on attempt {listed}: another rerun than the note's"
            if listed == attempt and isinstance(now, Mapping) and now.get("status") == "completed":
                break
            if _clock() >= ceiling:
                return f"attempt {attempt} of run {run_id} did not complete by {_stamp(ceiling)}"
        # Again only jobs no runner took, each the note's, with time for another: once more. Else
        # the poster judges this attempt, its last.
        if not _reruns_again(get, repo, run_id, attempt, note) or not _fits(need, ceiling):
            break
        untaken = True
    path = f"/repos/{repo}/actions/workflows/{POSTER_WORKFLOW}/dispatches"
    status, answer = api("POST", path, {"ref": "main", "inputs": {"head": head}})
    if status != 204:
        return f"the poster's wake for {head} was not sent ({status}): {answer!r}"
    return ""


#: Who a rerun the poller asks with its job's token is triggered by: GitHub raises no wake when
#: such an attempt completes, while one a person asked raises its own.
_JOB_TOKEN_ACTOR = "github-actions[bot]"


def _running_attempt(raw: object) -> tuple[int, str, bool] | None:
    """Run *raw*'s latest attempt, its queue commit and whether a person asked it, when that
    attempt is one of the note's reruns (2 to :data:`RERUN_LAST_ATTEMPT`) and not completed;
    else ``None``. An attempt whose trigger is unread is taken as the poller's own."""
    if not isinstance(raw, Mapping) or raw.get("status") == "completed":
        return None
    attempt, head = _int(raw.get("run_attempt")), raw.get("head_sha")
    if attempt is None or not 2 <= attempt <= RERUN_LAST_ATTEMPT:
        return None
    if not isinstance(head, str) or not _SHA.fullmatch(head):
        return None
    actor = raw.get("triggering_actor")
    login = actor.get("login") if isinstance(actor, Mapping) else None
    return attempt, head, isinstance(login, str) and login != _JOB_TOKEN_ACTOR


def rerun_ended(
    get: Get,
    repo: str,
    run_id: int,
    controller_revision: str,
    queue: Queue | None,
    *,
    sleep: Callable[[float], None] | None = None,
    poll: Get | None = None,
) -> Outcome:
    """The poster's ``rerun-fallback`` (``decide --rerun-ended``): the rerun job did not end with
    its wake. Its last rerun attempt, when it has completed, is judged as its wake would have
    judged it; else attempt 1's red posts, saying its rerun ended. Either posts only while the
    App's newest verdict on the queue commit is the run's note (:func:`decide_queue`).

    The rerun job can end before its attempt does: a rerun asked by hand made GitHub refuse its
    own, or the job was cancelled or lost its runner. Attempt 1's red then would drop an entry
    whose rerun can still pass, so while that attempt runs before the note's deadline nothing
    posts. With *sleep* (the fallback) it waits, as the poller would have: the note read once,
    the run read again every :data:`RERUN_POLL_SECONDS` through *poll* (its own reader, so the
    judgment after the wait has every retry of *get*'s), a read that gives no answer read again.
    Once the attempt completes it is judged, unless a person asked it: its own wake judges that
    one, so nothing judges it twice. Once the note's deadline passes, or the wait's own bound of
    :data:`RERUN_POLL_MINUTES` before it, attempt 1's red posts, inside the queue's limit. While
    the note is unread, the wait ends where its deadline would fall: :data:`RERUN_FALLBACK_MINUTES`
    before the queue's limit, from the run's start (:func:`_queue_start`). With no *sleep* (the
    sweep, past a note's deadline), it never waits."""
    poll = poll or get
    path = f"/repos/{repo}/actions/runs/{run_id}"
    note: RerunNote | None = None
    until: datetime.datetime | None = None
    #: Where the note's deadline falls, read only while the note is unread.
    cap: datetime.datetime | None = None
    by_hand = False
    while True:
        try:
            raw = _read(poll, path)
            run = read_run(lambda _path: raw, repo, run_id)
        except Unread as exc:
            if until is None:
                raise
            why = f"run {run_id} is unread while its rerun ran: {exc}"
        else:
            if isinstance(run, Run) and 2 <= run.attempt <= RERUN_LAST_ATTEMPT:
                if until is not None and by_hand:
                    return Outcome(
                        why=f"run {run_id}'s attempt {run.attempt}, asked by hand, has completed:"
                        " its own wake judges it"
                    )
                return decide_queue(get, repo, run, controller_revision, queue)
            if queue is None or (running := _running_attempt(raw)) is None:
                break
            attempt, head, by_hand = running
            why = f"run {run_id}'s attempt {attempt} is {raw.get('status')!r}"
            if note is None:
                try:
                    read = rerun_note(_newest_verdict(poll, repo, head, queue.app))
                except Unread as exc:
                    why += f", its note unread: {exc}"
                else:
                    if read is None or read.run_id != run_id:
                        break
                    note = read
            if note is not None:
                if _clock() >= note.deadline:
                    break
                why += f" before its note's deadline, {_stamp(note.deadline)}"
            elif sleep is not None:
                # Unread, the note cannot end the wait: its deadline, counted as the note counts
                # it, does, so attempt 1's red still posts inside the queue's limit.
                if cap is None:
                    try:
                        limit = queue_check_minutes(poll, repo)
                        cap = _queue_start(poll, repo, run_id, raw, head) + datetime.timedelta(
                            minutes=limit - RERUN_FALLBACK_MINUTES
                        )
                    except Unread as exc:
                        why += f", the queue's limit unread: {exc}"
                if cap is not None and _clock() >= cap:
                    break
        if sleep is None:  # the sweep's call: its first read, unread, has raised above
            return Outcome(why=f"{why}: its wake or the sweep judges it")
        if until is None:
            until = _clock() + datetime.timedelta(minutes=RERUN_POLL_MINUTES)
        elif _clock() >= until:
            break
        sleep(RERUN_POLL_SECONDS)
    raw = _read(get, f"/repos/{repo}/actions/runs/{run_id}/attempts/1")
    if not isinstance(raw, Mapping) or raw.get("status") != "completed":
        return Outcome(why=f"attempt 1 of run {run_id} is not a completed run to judge")
    first = read_run(lambda _path: raw, repo, run_id)
    if not isinstance(first, Run) or first.attempt != 1 or first.event != QUEUE_EVENT:
        return Outcome(why=f"run {run_id} is no queue commit's attempt 1: {first}")
    return decide_queue(get, repo, first, controller_revision, queue, ended=True)


def delete_branch(api: Api, repo: str, branch: str) -> None:
    """Delete a judged or stale contract branch, or a trusted-run branch the old path left; one
    already gone is fine."""
    prefix = next((p for p in (CONTRACT_PREFIX, TRUSTED_PREFIX) if branch.startswith(p)), None)
    if prefix is None or not _SHA.fullmatch(branch.removeprefix(prefix)):
        raise ValueError(f"{branch} is not a contract or trusted-run branch of a full commit id")
    status, answer = api("DELETE", f"/repos/{repo}/git/refs/heads/{branch}", None)
    if status not in (204, 404, 422):
        raise RuntimeError(f"DELETE {branch} answered {status}: {answer!r}")


# ── Posting ───────────────────────────────────────────────────────────────────────────────────


def check_body(body: object) -> Mapping[str, Any]:
    """The body, if it is one completed ``merge-verdict`` check run this module wrote, or one
    in-place rerun's note (#5809): in progress, no conclusion, its external id ``<run>/1/rerun``
    and its fence what :func:`rerun_note` reads back for that run (CORE F2: the note posts)."""
    if isinstance(body, Mapping) and set(body) == _BODY_KEYS - {"conclusion"}:
        if body["name"] != merge_verdict.CHECK_NAME or body["status"] != "in_progress":
            raise ValueError("the body is not an in-progress merge-verdict check run")
        if not isinstance(body["head_sha"], str) or not _SHA.fullmatch(body["head_sha"]):
            raise ValueError("the body names no head")
        named = _RERUN_EXTERNAL.fullmatch(str(body.get("external_id") or ""))
        note = rerun_note({**body, "conclusion": None})
        if named is None or note is None or note.run_id != int(named.group(1)):
            raise ValueError("the in-progress body is no in-place rerun's note")
        output = body["output"]
        if not isinstance(output, Mapping) or not {"title", "summary"} <= set(output):
            raise ValueError("the body's output has no title or summary")
        return body
    if not isinstance(body, Mapping) or set(body) != _BODY_KEYS:
        raise ValueError("the body is not one merge-verdict check run")
    if body["name"] != merge_verdict.CHECK_NAME or body["status"] != "completed":
        raise ValueError("the body is not a completed merge-verdict check run")
    if body["conclusion"] not in ("success", "failure"):
        raise ValueError(f"the body's conclusion is {body['conclusion']!r}, not success or failure")
    if not isinstance(body["head_sha"], str) or not _SHA.fullmatch(body["head_sha"]):
        raise ValueError("the body names no head")
    output = body["output"]
    if not isinstance(output, Mapping) or not {"title", "summary"} <= set(output):
        raise ValueError("the body's output has no title or summary")
    if body["conclusion"] == "success":
        merge_verdict.read_receipt(body)
    return body


def github_api(token: str) -> Api:
    def api(method: str, path: str, body: Mapping[str, object] | None) -> tuple[int, object]:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(API + path, data=data, method=method)
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                return response.status, json.loads(response.read() or b"null")
        except urllib.error.HTTPError as error:
            try:
                return error.code, json.loads(error.read() or b"null")
            except ValueError:
                return error.code, None
        except (OSError, http.client.HTTPException) as error:
            return 0, f"{type(error).__name__}: {error}"

    return api


def github_post(token: str) -> Post:
    api = github_api(token)
    return lambda path, body: api("POST", path, body)


def github_graphql(token: str) -> Query:
    api = github_api(token)

    def query(text: str, variables: Mapping[str, object]) -> Any:
        status, answer = api("POST", "/graphql", {"query": text, "variables": dict(variables)})
        if status != 200:
            raise OSError(f"GraphQL answered {status}")
        return answer

    return query


def post(repo: str, body: Mapping[str, Any], send: Post) -> int:
    """Post the check run; its id."""
    status, answer = send(f"/repos/{repo}/check-runs", body)
    check_id = _int(answer.get("id")) if isinstance(answer, Mapping) else None
    if status != 201 or check_id is None:
        raise RuntimeError(f"the check run was not created ({status}): {answer!r}")
    return check_id


# ── The command ───────────────────────────────────────────────────────────────────────────────


def _output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as out:
            out.write(f"{name}={value}\n")


def main(
    argv: list[str] | None = None,
    *,
    get: Get | None = None,
    api: Api | None = None,
    query: Query | None = None,
) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.ci merge-controller", description=(__doc__ or "").split("\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("decide", help="judge a Merge run and write the check run to post")
    one.add_argument("--controller-revision", required=True)
    which = one.add_mutually_exclusive_group(required=True)
    which.add_argument("--run-id", type=int, help="a completed run of Merge, or one that wakes it")
    which.add_argument("--check-run-id", type=int, help="a completed CodeQL check run")
    which.add_argument(
        "--start",
        type=int,
        metavar="RUN_ID",
        help="a pull request's Merge run that has started: start its head's contract beside it;"
        " posts nothing",
    )
    which.add_argument(
        "--head", help="a head whose contract run has reported (its wake): judge it again"
    )
    which.add_argument(
        "--waiting", action="store_true", help="judge again every open head whose red still waits"
    )
    which.add_argument(
        "--rerun-ended",
        type=int,
        metavar="RUN_ID",
        help="a queue commit's run whose rerun in place ended with no wake: judge its attempt 2,"
        " or post attempt 1's red",
    )
    one.add_argument(
        "--controller-app-id",
        type=int,
        help="whose verdicts to read: with --waiting every waiting head is judged again; with a "
        f"Merge run or a wake's head, also up to {WAITING_PER_RUN} of them",
    )
    one.add_argument("--out", required=True, type=Path)
    two = sub.add_parser("post", help="post the check run with the App's token (GH_TOKEN)")
    two.add_argument("--body", required=True, type=Path)
    three = sub.add_parser(
        "contract-branch", help="point a head's contract branch at main's tip (the App's token)"
    )
    three.add_argument("--head", required=True)
    three.add_argument("--base", required=True)
    four = sub.add_parser("dispatch", help="run main's contract.yml on a contract branch")
    four.add_argument("--branch", required=True)
    five = sub.add_parser(
        "cleanup", help="delete contract and trusted-run branches (the App's token)"
    )
    five.add_argument("--branch", required=True, action="append")
    six = sub.add_parser(
        "rerun",
        help="rerun a queue commit's failed jobs in place, wait for them, then wake the poster",
    )
    six.add_argument("--run-id", required=True, type=int)
    # Read as text and checked below: an empty id (the variable read outside its environment)
    # is a refusal with its annotation, which argparse's usage error never writes.
    six.add_argument("--controller-app-id", required=True)
    for each in (one, two, three, four, five, six):
        each.add_argument("--repo", required=True)
    args = parser.parse_args(argv)
    if not _REPO.fullmatch(args.repo):
        parser.error(f"--repo must be OWNER/NAME: {args.repo}")
    token = os.environ.get("GH_TOKEN", "")
    reader = content_addressed(get or merge_verdict.github_get(API, token))
    writer = api or github_api(token)
    if args.command == "rerun":
        app = str(args.controller_app_id)
        if not (app.isascii() and app.isdigit()):
            print(
                f"::error title=no rerun in place::the controller App's id is {app!r}, not a"
                " number: the job reads it where it is not set"
            )
            return 3
        try:
            why = rerun_in_place(reader, writer, args.repo, args.run_id, int(app))
        except (Unread, trust.Refused) as exc:
            why = _unread(exc)
        if why:
            print(f"::error title=no rerun in place::{why}")
            return 3
        print(f"run {args.run_id}'s attempt 2 completed: the poster is woken for it")
        return 0
    if args.command == "decide" and args.start is not None:
        # A run that has started: at most its contract's dispatch. Nothing is posted, nothing is
        # swept and no waiting head is judged again here: only a completed run is judged.
        try:
            started = start_contract(reader, args.repo, args.start)
        except (Unread, trust.Refused) as exc:
            print(f"::warning title=no contract started::{exc}")
            started = Outcome(why=f"unread: {exc}")
        print(started.why)
        _output("dispatch", started.dispatch or "")
        _output("base", started.base or "")
        _output("cleanup", "")
        _output("rerun", "")
        _output("post", "false")
        return 0
    if args.command == "decide":
        if args.waiting and not args.controller_app_id:
            parser.error("--waiting needs --controller-app-id")
        # The one read is the live API's; a test's reader, given alone, answers every read.
        graph = query if query is not None else None if get else github_graphql(token)
        # A queue commit is judged with the queue's read and the App whose verdicts count, and
        # whether main's rules queue merges is read from those rules.
        queue = (
            Queue(graph, args.controller_app_id, queue_live(reader, args.repo))
            if graph is not None and args.controller_app_id
            else None
        )
        try:
            if args.run_id is not None:
                outcomes = [judge(reader, args.repo, args.run_id, args.controller_revision, queue)]
            elif args.rerun_ended is not None:
                outcomes = [
                    rerun_ended(
                        reader,
                        args.repo,
                        args.rerun_ended,
                        args.controller_revision,
                        queue,
                        sleep=time.sleep,
                        # The wait's reads spend a reader's retries of their own.
                        poll=get or merge_verdict.github_get(API, token),
                    )
                ]
            elif args.head is not None:
                outcomes = [wake(reader, args.repo, args.head, args.controller_revision, queue)]
            elif args.check_run_id is not None:
                outcomes = [
                    judge_check(
                        reader, args.repo, args.check_run_id, args.controller_revision, queue
                    )
                ]
            else:
                outcomes = judge_waiting(
                    reader,
                    args.repo,
                    args.controller_app_id,
                    args.controller_revision,
                    graph,
                    queue=queue,
                )
        except Unread as exc:
            print(f"::error title=merge verdict unread::{exc}")
            return 2
        try:
            now = datetime.datetime.now(datetime.timezone.utc)
            sweep = stale_branches(reader, args.repo, now, main_tip(reader, args.repo))
        except Unread as exc:
            print(f"::warning title=no sweep::the contract branches could not be read: {exc}")
            sweep = []
        # Only one head's own outcome starts a contract run; a sweep never does.
        single = outcomes[0] if len(outcomes) == 1 and not args.waiting else None
        sweeps = single is not None and (single.sweep or args.head is not None)
        if single is not None and sweeps and args.controller_app_id:
            # A Merge run's completion or a wake also judges again a few heads whose red still
            # waits: the schedule fires far less often than it says. Any other run judges its own
            # head alone (WAITING_PER_RUN).
            mine = frozenset({single.posting.head_sha} if single.posting else set())
            try:
                outcomes += judge_waiting(
                    reader,
                    args.repo,
                    args.controller_app_id,
                    args.controller_revision,
                    graph,
                    limit=WAITING_PER_RUN,
                    skip=mine,
                    queue=queue,
                )
            except Unread as exc:
                print(f"::warning title=no waiting heads::{exc}")
        dispatch_head = single.dispatch if single else None
        _output("dispatch", dispatch_head or "")
        _output("base", (single.base if single else None) or "")
        doomed = set(sweep) | {o.cleanup for o in outcomes if o.cleanup}
        if dispatch_head:
            doomed.discard(CONTRACT_PREFIX + dispatch_head)
        _output("cleanup", " ".join(sorted(doomed)))
        # A queue commit's own completed run alone asks for its failed jobs' rerun in place.
        rerun = single.rerun if single is not None and args.run_id is not None else None
        _output("rerun", str(rerun) if rerun else "")
        postings = [o.posting for o in outcomes if o.posting is not None]
        for o in outcomes:
            if o.posting is None:
                print(f"no verdict to post: {o.why}")
        if not postings:
            _output("post", "false")
            return 0
        bodies = [found.body() for found in postings]
        args.out.write_text(json.dumps(bodies, indent=2) + "\n", encoding="utf-8")
        for found in postings:
            title = found.output["title"]
            word = found.conclusion or found.status
            print(f"merge-verdict on {found.head_sha}: {word}: {title}")
        _output("post", "true")
        return 0
    if not token and api is None:
        print(f"::error title=no token::{args.command} needs GH_TOKEN")
        return 1
    try:
        if args.command == "post":
            bodies = json.loads(args.body.read_text(encoding="utf-8"))
            if not isinstance(bodies, list) or not bodies:
                raise ValueError("the body file is not a list of check runs")
            for body in [check_body(b) for b in bodies]:
                check_id = post(args.repo, body, lambda path, b: writer("POST", path, b))
                word = body.get("conclusion") or body["status"]
                said = f"{word} on {body['head_sha']} (check run {check_id})"
                print(f"posted merge-verdict {said}")
        elif args.command == "contract-branch":
            branch = make_contract_branch(writer, args.repo, args.head, args.base)
            print(f"{branch} points at main's tip {args.base}")
            _output("branch", branch)
        elif args.command == "dispatch":
            dispatch(writer, args.repo, args.branch)
            print(f"dispatched {CONTRACT_WORKFLOW} on {args.branch}")
        else:
            for branch in args.branch:
                delete_branch(writer, args.repo, branch)
                print(f"deleted {branch}")
    except (OSError, ValueError, RuntimeError, Unread, trust.Refused) as exc:
        print(f"::error title=merge controller {args.command} failed::{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
