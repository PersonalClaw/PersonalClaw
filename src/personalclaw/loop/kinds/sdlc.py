"""Code kind — SDLC stage-gated work in a workspace (the mini-IDE cockpit).

The task is classified to an SDLC entry stage; the plan is an ordered set of
stages each gated by explicit exit criteria (the supervisor runs the project's
``verify_command``/``test_command`` and a conservative judge over recent
findings — never the worker's self-report). Module named ``sdlc`` to avoid
shadowing the stdlib ``code`` module. It holds config + phase keying and the
full stage-gate + worktree behavior ported from the legacy ``code/`` engine.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass

from personalclaw.loop import files as loop_files
from personalclaw.loop import gates, posture
from personalclaw.loop.kinds import (
    LoopKindStrategy,
    attendedness_lines,
    register,
    sdlc_git,
    workspace_rules_lines,
)
from personalclaw.loop.kinds.sdlc_gate import _gate_prompt
from personalclaw.loop.loop import TERMINAL_STATUSES, Loop, LoopStatus
from personalclaw.security import redact_for_display

logger = logging.getLogger(__name__)


def _task_scope_texts(task) -> list[str]:
    """Every text on a task that might NAME a file it will touch — the input to
    sparse-worktree scoping.

    Title, description and action-plan steps, because that is where the SDLC
    decomposition puts paths when it names any. Tolerant of both action-plan shapes in
    the wild (``list[str]`` as ``tasks_link`` writes them, ``list[dict]`` as
    ``Task.action_plan`` declares them) — a scope source that raises would take the
    whole fan-out down for a cosmetic reason."""
    texts = [getattr(task, "title", "") or "", getattr(task, "description", "") or ""]
    for step in getattr(task, "action_plan", None) or []:
        if isinstance(step, str):
            texts.append(step)
        elif isinstance(step, dict):
            texts.append(str(step.get("content", "") or ""))
    return texts


def _stage_turns(ctx, loop_id: str) -> tuple[bool, int]:
    """Whether the stage worker's session has a turn running, and how many rows its chat holds.
    A turn that begins appends its first row, so a turn that began since, even one already over,
    changes one or the other."""
    from personalclaw.loop.manager import session_key

    session = ctx.state._sessions.get(session_key(loop_id))
    if session is None:
        return False, 0
    return bool(getattr(session, "running", False)), len(getattr(session, "messages", None) or [])


def _observe_stage(ws: str, base: str, stage_findings: list[dict]):
    """In a worker thread: what a stage did, as its gate observes it before it judges
    (``stage_evidence``). In a workspace git tracks, every file the run changed since *base*; in a
    folder git does not track, the files the stage's findings name."""
    from personalclaw.loop import stage_evidence, worktree

    observed = stage_evidence.Observed()
    if ws and base and worktree.tracks(ws):
        stage_evidence.observe_changes(observed, ws, base)
    elif ws:
        stage_evidence.observe_named_files(
            observed,
            ws,
            [
                str(name)
                for f in stage_findings
                if isinstance(f.get("files_touched"), list)
                for name in f["files_touched"]
            ],
        )
    return observed


_POOL_CAP = 4  # max concurrent task-workers per loop


def _ended_worker_question(loop: Loop, task, why: str) -> str:
    """What the owner is asked when a task's worker cannot run again by itself (``why`` is
    :func:`~personalclaw.triggers.nudge.why_it_ended`'s answer). It names only controls the task
    panel has: on autopilot the scheduler owns the queue, so the panel offers a steer and no
    remove."""
    then = (
        "Steer it, then resume."
        if loop.autopilot
        else "Steer it, or remove it from the queue, then resume."
    )
    if why == "errors":
        return f'Task "{task.title}" stopped: its worker\'s turns kept failing. {then}'
    return (
        f'Task "{task.title}" ran out of cycles without producing a result — it may be '
        f"under-specified or blocked. {then}"
    )


#: Who merged a task's work into the workspace, as the loop's page says it (``files.get_merges``).
MERGED_BY_OWNER = "you"
MERGED_BY_LOOP = "the loop"


def merge_decision(asks: bool, approved_tip: str, review_tip: str) -> str:
    """Who merges a task's reviewed work now: ``"loop"`` for a loop that asks nobody (*asks*
    False), ``"owner"`` when its owner approved the very commit the review read (*approved_tip*
    equal to *review_tip*, neither empty), else ``"wait"``: nothing merges until it is asked again.
    """
    if not asks:
        return "loop"
    if approved_tip and review_tip and approved_tip == review_tip:
        return "owner"
    return "wait"


def _no_identity_question(ws: str, then: str = "resume") -> str:
    """What the owner is told when git has no identity to commit as in the loop's workspace: the
    loop commits its work only under their own name, so it stops and asks for one, then *then*.
    The name PersonalClaw knows them by is no identity to commit as (it carries no email)."""
    return (
        "This loop commits its work in git under your name, and git has no name and email set "
        f'to commit as in {ws}. Set them there (git config user.name "Your Name" and git '
        'config user.email "you@example.com", or the same with --global), then '
        f"{then}. Nothing was committed."
    )


def _other_name_question(task, branch: str, identity: tuple[str, str], other: list[str]) -> str:
    """What the owner is asked when a task's branch holds commits made as someone else."""
    shown = "; ".join(other[:3]) + ("…" if len(other) > 3 else "")
    return (
        f'Task "{getattr(task, "title", "") or branch}" has commits on its branch {branch} made '
        f"under another name than yours ({shown}), and the loop merges only work committed as "
        f"git commits here, {identity[0]} <{identity[1]}>. Nothing of it was merged. Commit it "
        "again under your name on that branch, or remove the task from the queue, then resume."
    )


def _merge_question(into: str, titles: list[str]) -> str:
    """What the owner of an Attended loop is asked when finished tasks' work waits to be merged."""
    named = ", ".join(f'"{t}"' for t in titles)
    work = (
        "The work of 1 finished task is"
        if len(titles) == 1
        else (f"The work of {len(titles)} finished tasks is")
    )
    return (
        f"{work} ready to merge into {into}: {named}. Nothing of it is on {into} until you "
        "approve it: review the changes, then merge them. The loop waits for you."
    )


def _pool_cap(loop: Loop) -> int:
    """How many task workers a loop runs at once: :data:`_POOL_CAP`, or one when the loop's
    model runs on this machine.

    A model on this machine has one machine's compute: requests sent to it at once take turns,
    so a second worker is not a second pair of hands but a second queue on the same one, and
    each call waits out the others' before its own answer starts (measured: two workers' calls
    on one local model aged past their timeout while queued). An agent CLI brings its own model,
    so a loop that runs one keeps the pool. On this machine is where the entry serving the loop's
    model sends (``llm.registry.sends_to_this_machine``): an OpenAI-compatible endpoint here is
    taken as a model here too, since a second queue on one machine's model is the costly mistake
    and one worker on a proxy for a cloud model only the slower one."""
    if loop.provider:
        return _POOL_CAP
    from personalclaw.llm.registry import sends_to_this_machine
    from personalclaw.llm_helpers import use_case_chain

    ref = loop.model if ":" in (loop.model or "") else next(iter(use_case_chain("loops")), "")
    return 1 if ref and sends_to_this_machine(ref.split(":", 1)[0]) else _POOL_CAP


_STALL_FINDINGS = 5  # a stage grinding this many cycles of work w/o clearing its gate is "stuck"

#: Where the loop's run started in its work folder (``worktree.start_point``), recorded in its
#: ``kind_config`` when the run first starts: what its stages' gates read the run's changes against.
_BASE_KEY = "base_commit"


def _not_judged(criteria: list[str], why: str) -> list[dict]:
    """Every criterion as can't tell, because the gate stopped before its judge (*why*)."""
    reason = f"not judged: {why}"
    return [{"criterion": c, "verdict": "cant_tell", "reason": reason} for c in criteria]


def _gate_sentence(criteria: list[dict]) -> str:
    """What a stage gate decided, in one sentence a person can act on: which exit criteria are
    not met (and which of those for a reason outside the stage's work) and which the record could
    not show, each with its reason."""

    def _named(rows: list[dict]) -> str:
        return "; ".join(
            f"\u201c{r['criterion']}\u201d" + (f" ({r['reason']})" if r.get("reason") else "")
            for r in rows
        )

    failed = [r for r in criteria if r.get("verdict") == "fail" and not r.get("outside")]
    outside = [r for r in criteria if r.get("verdict") == "fail" and r.get("outside")]
    unknown = [r for r in criteria if r.get("verdict") == "cant_tell"]
    if not failed and not outside and not unknown:
        n = len(criteria)
        return f"All {n} exit criteria are met." if n != 1 else "The exit criterion is met."
    parts = []
    if failed:
        parts.append(f"Not met: {_named(failed)}.")
    if outside:
        parts.append(f"Not met for a reason outside this stage's work: {_named(outside)}.")
    if unknown:
        parts.append(f"Can't tell from the record: {_named(unknown)}.")
    return " ".join(parts)


# Manifests that signal a workspace is buildable by a given toolchain. A verify/test
# command only gates a stage once the project it drives actually exists — else a
# planning/pre-scaffold stage hard-fails the gate (e.g. `npm run build` → ENOENT 254).
_BUILD_MANIFESTS: dict[str, tuple[str, ...]] = {
    # token found in the command → manifest file(s) whose presence means it can run
    "npm": ("package.json",),
    "pnpm": ("package.json",),
    "yarn": ("package.json",),
    "node": ("package.json",),
    "vite": ("package.json",),
    "tsc": ("package.json", "tsconfig.json"),
    "eslint": ("package.json",),
    "vitest": ("package.json",),
    "jest": ("package.json",),
    "cargo": ("Cargo.toml",),
    "go": ("go.mod",),
    "pytest": ("pyproject.toml", "setup.py", "setup.cfg", "tox.ini"),
    "python": ("pyproject.toml", "setup.py"),
    "ruff": ("pyproject.toml", "setup.cfg"),
    "make": ("Makefile", "makefile"),
    "gradle": ("build.gradle", "build.gradle.kts"),
    "mvn": ("pom.xml",),
    "maven": ("pom.xml",),
}

_BINARY_NOT_ON_PATH = "binary_not_on_path"
_PROJECT_MANIFEST_MISSING = "project_manifest_missing"
_SHELL_BUILTINS = frozenset(
    {
        ".",
        ":",
        "[",
        "alias",
        "bg",
        "break",
        "cd",
        "command",
        "continue",
        "eval",
        "exec",
        "exit",
        "export",
        "false",
        "fc",
        "fg",
        "getopts",
        "hash",
        "jobs",
        "kill",
        "printf",
        "pwd",
        "read",
        "readonly",
        "return",
        "set",
        "shift",
        "source",
        "test",
        "times",
        "trap",
        "true",
        "type",
        "ulimit",
        "umask",
        "unalias",
        "unset",
        "wait",
    }
)
_SHELL_KEYWORDS = frozenset(
    {
        "[[",
        "case",
        "for",
        "function",
        "if",
        "select",
        "time",
        "until",
        "while",
    }
)


@dataclass(frozen=True)
class _CommandRunnability:
    runnable: bool
    reason: str = ""
    binary: str = ""

    def __bool__(self) -> bool:
        """Keep the old boolean call contract while carrying the distinct reason."""
        return self.runnable

    def to_dict(self, command: str) -> dict:
        # Masked like the `kind_config.verify_command` the same loop view carries
        # (`store.get_redacted`): the cockpit's runnability chip shows the command too.
        out = {
            "command": redact_for_display((command or "").strip()),
            "runnable": self.runnable,
            "binary": self.binary,
        }
        if self.reason:
            out["reason"] = self.reason
        return out


def _leading_command_word(cmd: str) -> str:
    """Return the first executable word without interpreting or rewriting the command.

    Leading environment assignments are shell syntax, not a binary. Shell builtins are
    returned too; the caller knows they do not need a PATH entry. If shell syntax is too
    complex to identify conservatively, return an empty word and let the real runner
    report what happened.
    """
    import re
    import shlex

    try:
        words = shlex.split(cmd or "", posix=True)
    except ValueError:
        return ""
    for word in words:
        if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", word):
            continue
        if not word or word[0] in "({!" or word in _SHELL_KEYWORDS:
            return ""
        return word
    return ""


def _command_runnable_here(cmd: str, workspace_dir: str) -> _CommandRunnability:
    """Whether a verify/test command can meaningfully run in this host + workspace.

    Two independent negatives are reported rather than collapsed:

    * ``binary_not_on_path`` — the leading executable cannot resolve on this host.
    * ``project_manifest_missing`` — the executable exists, but its recognized
      toolchain does not have a project manifest in the workspace yet.

    Unknown toolchains whose binary resolves still run and report their real exit code.
    No command text is rewritten: persisted commands remain portable, reproducible data.
    """
    import os
    import shutil

    raw_cmd = (cmd or "").strip()
    ws = (workspace_dir or "").strip()
    if not raw_cmd:
        return _CommandRunnability(True)

    binary = _leading_command_word(raw_cmd)
    if binary and binary not in _SHELL_BUILTINS:
        resolved = None
        if os.path.dirname(binary):
            if os.path.isabs(binary):
                candidate = binary
            elif ws:
                # A relative executable is resolved against the workspace where the
                # command will run, not the gateway process's own cwd.
                candidate = os.path.join(ws, binary)
            else:
                candidate = ""
            if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                resolved = candidate
        else:
            resolved = shutil.which(binary)
        if resolved is None:
            return _CommandRunnability(False, _BINARY_NOT_ON_PATH, binary)

    if not ws:
        return _CommandRunnability(True, binary=binary)

    normalized_cmd = raw_cmd.lower()
    manifests: tuple[str, ...] = ()
    for token, mans in _BUILD_MANIFESTS.items():
        # word-ish match: the toolchain token appears as a command word
        if token in normalized_cmd.split() or any(
            seg.strip().startswith(token + " ") or seg.strip() == token
            for seg in normalized_cmd.replace("&&", ";").replace("||", ";").split(";")
        ):
            manifests = mans
            break
    if not manifests:
        return _CommandRunnability(True, binary=binary)
    if not any(os.path.isfile(os.path.join(ws, m)) for m in manifests):
        return _CommandRunnability(False, _PROJECT_MANIFEST_MISSING, binary)
    return _CommandRunnability(True, binary=binary)


def command_runnability_view(kind_config: dict, workspace_dir: str) -> dict[str, dict]:
    """Computed host diagnostics for the cockpit; never persisted into ``kind_config``."""
    out: dict[str, dict] = {}
    for key in ("verify_command", "test_command"):
        command = str((kind_config or {}).get(key, "") or "").strip()
        if command:
            out[key] = _command_runnable_here(command, workspace_dir).to_dict(command)
    return out


def _stage_commands(
    loop: Loop, stage: str, *, tests_changed: bool = False
) -> list[tuple[str, str]]:
    """The checks a stage's gate runs: the build check always, and the tests at the verification
    stage, where they decide the gate. A stage before it that changed a test file runs the tests
    too, as evidence for its judge: a criterion that the stage's new test passes is shown that
    run, rather than nothing a judge could confirm it on (:func:`_decides` says which decide). A
    test command that is the build check itself runs once."""
    cfg = loop.kind_config or {}
    checks: list[tuple[str, str]] = []
    verify_command = str(cfg.get("verify_command", "") or "").strip()
    test_command = str(cfg.get("test_command", "") or "").strip()
    if verify_command:
        checks.append(("build", verify_command))
    if (
        test_command != verify_command
        and test_command
        and (stage == "verification" or tests_changed)
    ):
        checks.append(("tests", test_command))
    return checks


def _decides(label: str, stage: str) -> bool:
    """Whether a check's failure holds its stage outright, without the judge: the build check at
    every stage, the tests at the verification stage. A test run another stage makes is evidence
    its judge reads, and fails only the criteria it bears on."""
    return label == "build" or stage == "verification"


def _refused_stage_check(loop: Loop, phase: dict, stage: str) -> str:
    """Why the shell denylist refuses a check this stage's gate runs, or "". Only a stage that
    declares exit criteria runs its checks (`_stage_gate_passed`), so only one can be refused."""
    if not any(str(c).strip() for c in (phase.get("exit_criteria") or [])):
        return ""
    from personalclaw.loop.loop import effective_dir

    where = effective_dir(loop) or ""
    return next(
        (why for _, cmd in _stage_commands(loop, stage) if (why := gates.refusal(cmd, cwd=where))),
        "",
    )


class CodeKind(LoopKindStrategy):
    kind = "code"
    label = "Code"
    description = "SDLC work in a codebase — staged plan, gated execution, mini-IDE."
    wants_workspace = True
    default_agent = "personalclaw-coder"
    provisions_tasks = True  # task-driven: stages → per-stage TaskLists + seeded tasks at launch
    tracks_phases = True  # on_new_cycle advances the SDLC stage (set_phase_status below)

    def __init__(self) -> None:
        # "<loop>:<stage>" → the cycles of work the stage had when it was last escalated as
        # stalled. It escalates again only after as many more cycles of work without clearing,
        # so a steer that does not unstick it is not followed by cycles spun to the budget.
        self._stall_notified: dict[str, int] = {}
        # "<loop>:<stage>" → the resolved-task count observed the last time the stall
        # check ran for that stage. A stage that keeps RESOLVING tasks (model→store→
        # service→cli, one per cycle) is making real forward progress, not spinning —
        # so the stall counter resets on progress rather than escalating a working loop
        # (observed: a multi-module build tripped the 5-finding spin cap while every
        # cycle actually completed + committed a task).
        self._stall_progress: dict[str, int] = {}
        # Loops whose stage worker this scheduler stood down while their task workers run
        # (`_one_writer`), so it stands back up only the ones it stood down. In memory: after
        # a restart the stage worker is armed afresh and the next poll decides again.
        self._stood_down: set[str] = set()
        # What an Attended loop's owner approved merging: loop id → {task id: the commit its
        # branch was at in the review they approved} (:meth:`approve_merge`). In memory, and
        # set only by the owner's own approval route: nothing a loop's workers can write (its
        # folder is theirs to write) stands for it, and after a restart the loop asks again.
        self._merge_approvals: dict[str, dict[str, str]] = {}
        # Loops a task's work landed in during this poll's scheduling (:meth:`_reap_merge_done`),
        # so the stage is judged then (:meth:`_judge_on_drain`). Read and cleared by `schedule`.
        self._landed: set[str] = set()
        # Loops whose run has no start point to record (:meth:`_note_start_point`), so a poll
        # does not ask git again. In memory: after a restart the next poll asks once more.
        self._no_start_point: set[str] = set()
        # Loops whose scheduling pass is under way (:meth:`schedule`). A pass waits on git in a
        # worker thread, so a second one that came meanwhile would find no worker for the tasks
        # being cut and cut them again; it does nothing instead.
        self._scheduling: set[str] = set()

    def _is_parallel(self, loop: Loop) -> bool:
        """Parallel mode: queued work, in a workspace where git can cut worktrees (the poll asked
        git that, :meth:`_poll_git`). Set PERSONALCLAW_CODE_PARALLEL=0 to force sequential
        everywhere (escape hatch)."""
        import os

        if os.environ.get("PERSONALCLAW_CODE_PARALLEL") == "0":
            return False
        return bool((loop.kind_config or {}).get("queued_task_ids"))

    def _poll_git(self, loop: Loop, ws: str) -> sdlc_git.PollGit:
        """Everything a poll asks git before it schedules anything, in one worker thread: whether
        *ws* is a repository, whether git has an identity to commit as there, whether it can cut
        worktrees there, whether a branch is checked out there, and, at the run's first poll, where
        the run starts (:meth:`_note_start_point`). Each is a git process, seconds apart under
        load."""
        from personalclaw.loop import worktree
        from personalclaw.loop.loop import effective_dir

        repo = bool(ws) and worktree.is_git_repo(ws)
        named = repo and worktree.commit_identity(ws) is not None
        base = ""
        if self._start_point_unknown(loop) and not loop_files.cycles_completed(loop.id):
            base = worktree.start_point(effective_dir(loop) or "")
        head = "" if not repo or worktree.base_branch(ws) else worktree.merge_target(ws)
        return sdlc_git.PollGit(repo, named, repo and worktree.git_available(), base, head)

    def _live_task_workers(self, loop: Loop, svc) -> list[str]:
        """Queued task ids that currently have an armed worker loop (occupying a pool
        slot) — loop existence, not session.running (a worker idles between cycles)."""
        from personalclaw.loop.manager import task_session_key

        return [
            tid
            for tid in ((loop.kind_config or {}).get("queued_task_ids", []) or [])
            if svc.get_by_session(task_session_key(loop.id, tid)) is not None
        ]

    def default_kind_config(self) -> dict:
        return {
            "entry_stage": "ideation",
            "project_kind": "greenfield",  # greenfield | brownfield
            "verify_command": "",
            "test_command": "",
            "queued_task_ids": [],
        }

    def validate_config(self, config: dict) -> tuple[list[str], list[str]]:
        """Code-kind pre-flight: entry_stage/project_kind validity, brownfield needs a
        workspace, and screening the unattended verify/test commands. Returns
        (errors, warnings) folded into the shared validator's result."""
        from personalclaw.loop.sdlc_meta import ENTRY_STAGES, PROJECT_KINDS
        from personalclaw.security import audit_bash_command
        from personalclaw.shell_denylist import denied_command

        errors: list[str] = []
        warnings: list[str] = []
        cfg = _kc if isinstance((_kc := config.get("kind_config")), dict) else config
        entry_stage = (str(cfg.get("entry_stage", "ideation")).strip() or "ideation").lower()
        if entry_stage not in ENTRY_STAGES:
            errors.append(f"Unknown entry stage {entry_stage!r}.")
        project_kind = (str(cfg.get("project_kind", "greenfield")).strip() or "greenfield").lower()
        if project_kind not in PROJECT_KINDS:
            errors.append(f"Unknown project kind {project_kind!r}.")
        if project_kind == "brownfield" and not str(config.get("workspace_dir") or "").strip():
            warnings.append("Brownfield project — pick the codebase workspace before starting.")
        for key, label in (("verify_command", "Verify"), ("test_command", "Test")):
            cmd = str(cfg.get(key) or "").strip()
            if cmd:
                danger = audit_bash_command(cmd, cwd=str(config.get("workspace_dir") or ""))
                if (denied := denied_command(cmd)) is not None:
                    errors.append(f"{label} command rejected — {denied.why()}.")
                elif danger:
                    errors.append(f"{label} command rejected — {danger}.")
        # Stages collide when they share an effective key (stage id, or title for a
        # stageless row) — the store keys one TaskList + status entry per key at launch,
        # so a duplicate is SILENTLY dropped, losing a stage the plan author shaped. The
        # FE Plan Review warns + blocks on this, but a chat-tool / direct-API create
        # bypasses that surface — warn here (the shared validator path) so the dropped
        # stage isn't a silent surprise. A warning, not an error (matches the FE: launch
        # still proceeds, keeping the first of each key).
        plan = config.get("plan")
        if isinstance(plan, list):
            seen: set[str] = set()
            dups: list[str] = []
            for ph in plan:
                if not isinstance(ph, dict):
                    continue
                k = self.phase_key(ph).lower()
                if not k:
                    continue
                if k in seen:
                    dups.append(self.phase_key(ph))
                else:
                    seen.add(k)
            if dups:
                uniq = list(dict.fromkeys(dups))
                warnings.append(
                    f"Duplicate stage{'s' if len(uniq) > 1 else ''} ({', '.join(uniq)}) — "
                    "only the first of each is kept at launch; give each a distinct type or title."
                )
        return errors, warnings

    def launch_blocker(self, loop: Loop) -> str | None:
        """A brownfield code loop can't run without a bound workspace that EXISTS on
        disk (the codebase it changes) — the worker would otherwise launch into an
        empty project files dir, or start() would silently recreate a deleted dir
        empty and run against nothing. Greenfield provisions its own fresh dir, so
        it's fine. Returns a user-facing reason to block ``start``, or None to allow.
        Ported from the legacy launch-time ``require_workspace=True`` re-validation +
        the reaper's workspace-existence guard."""
        import os

        from personalclaw.loop import worktree

        ws = (loop.workspace_dir or "").strip()
        if str((loop.kind_config or {}).get("project_kind", "greenfield")) == "brownfield":
            if not ws:
                return "This brownfield code loop needs a workspace — pick the codebase directory before starting."  # noqa: E501
            if not os.path.isdir(ws):
                return f"The workspace folder {ws!r} is missing (moved or deleted) — re-pick the codebase directory."  # noqa: E501
        # Its workers commit in the repository, under the owner's name, and with none to commit
        # as one would make one up: nothing starts until git has one there.
        if ws and worktree.is_git_repo(ws) and worktree.commit_identity(ws) is None:
            return _no_identity_question(ws, then="start the loop")
        return None

    def active_stage_index(self, loop: Loop) -> int:
        """Index of the stage the UPCOMING cycle belongs to — the first not-done
        stage, staying on the last once all are done; -1 with no plan. Keyed by the
        SAME stage-or-title key the rest of the engine writes with (phase_key)."""
        plan = loop.plan or []
        if not plan:
            return -1
        status = loop.phase_status or {}
        for i, phase in enumerate(plan):
            if status.get(self.phase_key(phase)) != "done":
                return i
        return len(plan) - 1

    def turn_capabilities(self, loop: Loop) -> tuple[list[str], list[str]]:
        """Skills + workflows for the UPCOMING cycle: the ACTIVE stage's per-stage ids
        ∪ the always-on baseline (loop.skill_ids/workflow_ids). Bare baseline with no
        plan. Order-stable, deduped (baseline first)."""
        skills = list(loop.skill_ids or [])
        workflows = list(loop.workflow_ids or [])
        idx = self.active_stage_index(loop)
        plan = loop.plan or []
        if 0 <= idx < len(plan):
            stage = plan[idx]
            for sid in stage.get("skill_ids") or []:
                if sid not in skills:
                    skills.append(str(sid))
            for wid in stage.get("workflow_ids") or []:
                if wid not in workflows:
                    workflows.append(str(wid))
        return skills, workflows

    def turn_directive(self, loop: Loop) -> str:
        """The active stage's directive, prepended to the cycle nudge (the generic name
        chat_runner calls across kinds — alias of stage_directive)."""
        return self.stage_directive(loop)

    def stage_directive(self, loop: Loop) -> str:
        """A one-block directive naming the CURRENT stage + objective + exit
        criteria, prepended to the cycle nudge. Empty when there's no plan.
        Ported faithfully from code.project.stage_directive.

        Once the stage's gate has held it, the directive says what the gate found, so a worker
        stood back up works on what was not met rather than re-checking what was
        (:meth:`_last_gate`; the gate re-arms the message after each evaluation that holds)."""
        plan = loop.plan or []
        idx = self.active_stage_index(loop)
        if idx < 0:
            return ""
        phase = plan[idx]
        stage = str(phase.get("stage", "")).strip()
        title = str(phase.get("title", "")).strip()
        objective = str(phase.get("objective", "")).strip()
        agent_name = str(phase.get("agent_name", "")).strip()
        exit_criteria = [
            str(c).strip() for c in (phase.get("exit_criteria") or []) if str(c).strip()
        ]
        if not (stage or objective):
            return ""
        label = f"stage {idx + 1}/{len(plan)}" + (
            f" — {title or stage}" if (title or stage) else ""
        )
        deliverable = str(phase.get("deliverable", "")).strip()
        gate_said = self._last_gate(loop.id, self.phase_key(phase)) if exit_criteria else ""
        from personalclaw.prompt_providers.runtime import render_snippet_block

        rendered = render_snippet_block(
            "loop-code-stage-directive",
            {
                "label": label,
                "objective": objective,
                "criteria_joined": "; ".join(exit_criteria),
                "deliverable": deliverable,
                "agent_name": agent_name,
                "gate_said": gate_said,
            },
        )
        if rendered:
            return rendered
        body = f"You are in {label}."
        if objective:
            body += f" Objective: {objective}"
        if exit_criteria:
            body += " This stage is done when: " + "; ".join(exit_criteria) + "."
        if deliverable:
            body += f" Produce: {deliverable}."
        if agent_name:
            body += (
                f" Delegate this stage's work to the `{agent_name}` agent via "
                "subagent_run, then synthesize its result into your cycle finding."
            )
        if gate_said:
            body += (
                f" The supervisor's gate last found: {gate_said} Work on what it found not met; "
                "what it found met needs no re-check."
            )
        return f"[Stage plan — {body}]"

    async def classify(self, task: str, ask, *, skills=None, workflows=None, agents=None) -> dict:
        """Wrap the SDLC classifier (entry stage / greenfield-vs-brownfield / stage
        plan / verify+test commands) and normalize: stage_plan → plan; entry_stage/
        project_kind/verify_command/test_command → kind_config."""
        from personalclaw.loop import code_classify as code_classify

        c = await code_classify.classify(
            task, ask, skills_catalog=skills, workflows_catalog=workflows, agents_catalog=agents
        )
        d = c.to_dict()
        return {
            "title": d.get("title", ""),
            "summary": d.get("summary", ""),
            "classified": d.get("classified", True),
            "intake_rigor": d.get("intake_rigor", "auto"),
            "execution": d.get("execution", "solo"),
            "roster": d.get("roster", []),
            "strategy_id": d.get("strategy_id", "orchestrator"),
            # The planner's rationale for its entry-stage / rigor picks — the Plan Review
            # surfaces them (RigorChip tooltip etc.) so the user sees WHY before approving.
            "entry_reason": d.get("entry_reason", ""),
            "rigor_reason": d.get("rigor_reason", ""),
            "clarifying_questions": d.get("clarifying_questions", []),
            "suggested_skill_ids": d.get("suggested_skill_ids", []),
            "suggested_workflow_ids": d.get("suggested_workflow_ids", []),
            "marketplace_suggestions": d.get("marketplace_suggestions", []),
            "success_criteria": d.get("success_criteria", ""),
            "plan": d.get(
                "stage_plan", []
            ),  # already phase-shaped (stage/title/exit_criteria/tasks)
            "kind_config": {
                "entry_stage": d.get("entry_stage", "ideation"),
                "project_kind": d.get("project_kind", "greenfield"),
                "verify_command": d.get("verify_command", ""),
                "test_command": d.get("test_command", ""),
                "queued_task_ids": [],
            },
        }

    def walkthrough(self):
        """The code stepwise planning walkthrough — a DYNAMIC step list (the planner
        designs the SDLC steps for THIS target first, then produces one artifact per
        step), projecting the approved decomposition into the unified ``plan``."""
        return _CodeWalkthrough()

    def build_brief(self, loop: Loop, context_dir: str = "") -> str:
        """Ported from code/manager.write_brief — the stage-plan/workspace/DoD brief.
        Pure: takes the resolved project ``context_dir`` instead of looking it up."""
        cfg = loop.kind_config or {}
        entry_stage = str(cfg.get("entry_stage", "ideation"))
        project_kind = str(cfg.get("project_kind", "greenfield"))
        verify_command = str(cfg.get("verify_command", "")).strip()
        test_command = str(cfg.get("test_command", "")).strip()
        lines = ["# Code Project Brief", "", f"**Task:** {loop.task}", ""]
        if loop.summary:
            lines += [f"**Summary:** {loop.summary}", ""]
        lines += [
            f"**Entry stage:** {entry_stage}",
            f"**Project kind:** {project_kind}",
            f"**Workspace:** {loop.workspace_dir or '(none — operate from the project files dir)'}",
            f"**Max cycles:** {loop.max_cycles}",
        ]
        if loop.workspace_dir:
            lines += [
                "",
                "Work INSIDE the workspace directory above — that is the codebase. Read "
                "before you write; verify after you edit.",
            ]
        if loop.plan:
            lines += [
                "",
                "**Stage plan — work through these IN ORDER.** A stage is done when its "
                "exit criteria are met; the supervisor advances you to the next stage. "
                "Each stage tracks its work in its own TaskList (see below).",
            ]
            for i, ph in enumerate(loop.plan):
                if not isinstance(ph, dict):
                    continue
                title = (
                    str(ph.get("title", "")).strip()
                    or str(ph.get("stage", "")).strip()
                    or "(stage)"
                )
                objective = str(ph.get("objective", "")).strip()
                lines.append(
                    f"{i+1}. **{title}** — {objective}" if objective else f"{i+1}. **{title}**"
                )
                for crit in ph.get("exit_criteria") or []:
                    lines.append(f"   - done when: {crit}")
                deliverable = str(ph.get("deliverable", "")).strip()
                if deliverable:
                    lines.append(f"   - deliverable: {deliverable}")
        if loop.task_list_ids:
            lines += [
                "",
                "**Per-stage task tracking.** Each stage has a TaskList in the Tasks "
                "system. Use the task tools to keep them honest: `task_list` to see the "
                "current stage's tasks, `task_update {id, status}` to mark in_progress / "
                "done as you work. Do not leave finished work marked open.",
            ]
        if context_dir:
            lines += [
                "",
                f"**Project context dir:** `{context_dir}`",
                "Shared, durable context for the PROJECT this work belongs to (other "
                "loops on the same project share it). READ it for prior context at the "
                "start; WRITE concise notes there (e.g. `context/decisions.md`, "
                "`context/conventions.md`) when you make a durable decision or learn "
                "something future work needs. High-signal long-term memory — not this "
                "run's scratch (that goes in your finding).",
            ]
        lines += attendedness_lines(loop, subject="task")
        if verify_command:
            lines += [
                "",
                f"**Build check:** `{verify_command}` should pass. Drive your work toward "
                "keeping it green; the supervisor may run it.",
            ]
        if test_command:
            lines += [
                "",
                f"**Test check:** `{test_command}` is the test runner. The verification "
                "stage is done when it passes.",
            ]
        if loop.success_criteria:
            lines += ["", f"**Definition of Done:** {loop.success_criteria}"]
        lines += workspace_rules_lines()
        lines += [
            "",
            "Grind through obstacles rather than stopping at the first one.",
        ]
        return "\n".join(lines)

    @staticmethod
    def _strip_stage_ordinal(s: str) -> str:
        """Strip a leading ordinal the stage directive induces — e.g. ``1 — Scaffold``,
        ``1. Scaffold``, ``Stage 1: Scaffold``, ``2/3 Implementation`` → ``scaffold`` /
        ``implementation``. The directive names the active stage as ``stage N/M — <title>``,
        so the worker faithfully records ``"<N> — <title>"`` OR the whole ``"N/M <title>"``
        chip in its finding; without this the bare title/key never matches and the stage's
        findings read as empty → the gate can't pass → the stage never advances (observed:
        a fully-built+green Code loop wedged in 'implementation' because every finding was
        tagged ``"2/3 Implementation"``). Lowercased + ordinal-stripped + separator-folded
        (see ``_norm_stage``) for comparison.

        Handles two ordinal shapes: ``N/M`` (a progress chip like ``2/3``, optionally then
        a separator) and ``N<sep>`` (``1.`` / ``1 —`` / ``Stage 1:``)."""
        import re

        t = (s or "").strip()
        # First drop a leading "N/M" progress chip (the directive's "stage N/M …" shape),
        # with or without a following separator: "2/3 Implementation", "2/3 — Impl".
        t = re.sub(r"^\s*(?:stage\s*)?\d+\s*/\s*\d+\s*[.–—:)\-]?\s*", "", t, flags=re.I)
        # Then the plain "N<sep>" ordinal: "1.", "1 —", "Stage 1:", "2) ".
        t = re.sub(r"^\s*(?:stage\s*)?\d+\s*[.–—:)\-]\s*", "", t, flags=re.I)
        return CodeKind._norm_stage(t)

    @staticmethod
    def _norm_stage(s: str) -> str:
        """Canonicalize a stage id/title for comparison: lowercase + fold every run of
        separators (whitespace, ``_``, ``-``) to a single space. Without this an LLM that
        slugifies the directive's title "Test suite" → ``test_suite`` (or ``test-suite``)
        never matches the plan's ``verification`` id NOR its ``test suite`` title → the
        stage's findings read as empty → ``_observe_stage_metric`` scores nothing → the tick
        metric gate + rollback go SILENTLY INERT for that stage (observed live: greenfield
        code loop 4fb50978 completed with quality_scores=None / verdicts=0 because every
        verification finding was tagged ``test_suite``). Folding separators makes the id,
        the title, and any slug variant of the title collapse to one canonical key."""
        import re

        return re.sub(r"[\s_\-]+", " ", (s or "").strip().lower()).strip()

    def _findings_for_stage(
        self, loop: Loop, idx: int, findings: list[dict], *, explicit_only: bool = False
    ) -> list[dict]:
        """Findings attributed to the stage at ``idx`` — matched by stage id OR title
        (the worker records either, since the cycle directive shows the title), tolerant
        of the ``"N — title"`` ordinal prefix the directive induces AND of separator-slug
        variants (``test_suite`` ≡ ``test-suite`` ≡ ``test suite``).

        A finding whose recorded stage matches NO plan stage — empty, or an LLM label the
        engine can't reconcile (e.g. ``test_suite_and_verification`` where the worker
        expanded the ``&`` in "Test suite & verification" to "and") — falls to the ACTIVE
        stage: the finding was written during a cycle, and a cycle always operates on the
        active stage, so that is its true home. This makes attribution robust to arbitrary
        LLM label drift (string-normalization alone is whack-a-mole: fold ``_``/``-`` and
        the model substitutes a synonym next) — the metric gate / rollback can't silently
        go inert just because the worker phrased the stage differently than the plan."""
        plan = loop.plan or []
        if idx < 0 or idx >= len(plan):
            return []

        def _norm_ids(phase: dict) -> set[str]:
            return {
                self._norm_stage(self.phase_key(phase)),
                self._norm_stage(str(phase.get("title", ""))),
            } - {""}

        def _cands(f: dict) -> tuple[str, str]:
            raw = str(f.get("stage", ""))
            return self._norm_stage(raw), self._strip_stage_ordinal(raw)

        def _exact(f: dict, accept: set[str]) -> bool:
            norm, stripped = _cands(f)
            return norm in accept or stripped in accept

        def _prefix_len(f: dict, accept: set[str]) -> int:
            """Longest accepted id that the finding's label starts with on a separator
            boundary — tolerates a TRAILING per-item decoration the worker appends to
            the stage title, e.g. "Build All Modules — store.py" / "Build All Modules:
            tests" for the "Build All Modules" stage. 0 = no prefix match. Without this
            the decorated label folds to a key matching NO plan stage, so every
            implementation finding falls through to the ACTIVE stage (observed: a
            fully-built multi-module loop wedged in 'decomposition' because every
            "Build All Modules — <file>" finding was attributed to stage 0, polluting
            its gate + starving the implementation/verification stages of evidence)."""
            best = 0
            for cand in _cands(f):
                for a in accept:
                    if a and cand.startswith(a) and cand[len(a) : len(a) + 1] in ("", " "):
                        best = max(best, len(a))
            return best

        active_idx = self.active_stage_index(loop)
        stage_ids = [_norm_ids(p) for p in plan]

        def _owner(f: dict) -> int:
            """The plan-stage index that OWNS finding ``f`` (or -1 → falls to active).

            Priority: (1) an EXACT stage match; (2) else the MOST SPECIFIC trailing-
            decoration prefix match (longest matching title, so a stage titled "Build"
            can't steal "Build All Modules — x" from "Build All Modules"); (3) else -1
            (unrecognized/empty label → the active stage owns it)."""
            for j, s in enumerate(stage_ids):
                if _exact(f, s):
                    return j
            best_j, best_len = -1, 0
            for j, s in enumerate(stage_ids):
                pl = _prefix_len(f, s)
                if pl > best_len:
                    best_j, best_len = j, pl
            return best_j  # -1 when nothing prefixed

        out = []
        for f in findings:
            owner = _owner(f)
            if owner == idx or (not explicit_only and owner < 0 and idx == active_idx):
                out.append(f)
        return out

    @staticmethod
    def _last_gate(loop_id: str, stage: str) -> str:
        """The sentence of the last gate evaluation of *stage* that did not pass (which criteria
        are not met, and which the record could not show), or ``""``."""
        for v in reversed(loop_files.get_verdicts(loop_id)):
            if v.get("gate") == "stage" and v.get("stage") == stage:
                return "" if v.get("passed") else str(v.get("done_reason") or "")
        return ""

    async def _cycles_of_work(self, loop: Loop, stage: str, stage_findings: list[dict]) -> int:
        """How many of a stage's cycles did work toward it, for the stall counter.

        Each of the stage worker's own cycles counts, and so does each finding of a task still
        open. A task that is done counts once: its further findings re-check finished work (a
        worker asked again after its task was done), and busywork must never read as a stage
        that is stuck."""
        from personalclaw.loop import tasks_link

        done = {
            t.id
            for t in await tasks_link.stage_tasks(loop, stage)
            if tasks_link._is_resolved(t.status)
        }
        worked = 0
        counted_done: set[str] = set()
        for f in stage_findings:
            tid = str(f.get("task_id") or "")
            if tid in done:
                if tid in counted_done:
                    continue
                counted_done.add(tid)
            worked += 1
        return worked

    async def _escalate_stall_if_stuck(
        self, loop: Loop, idx: int, stage: str, findings: list[dict], ctx, *, cause: str = "gate"
    ) -> bool:
        """A stage that has produced _STALL_FINDINGS+ findings without ever advancing is
        stuck. ONCE per stuck stage: publish stage_stalled, pause the worker's nudge loop
        (stop spinning), and flip the loop to BLOCKED so the cockpit prompts a steer instead
        of nudging cycles to budget. Recoverable — a steer or resume re-arms. Returns True
        iff it escalated. Never raises into the cycle hook.

        ``cause`` tailors the steer message to WHY it stalled: ``"gate"`` = the structural
        exit criteria never cleared (busywork the gate rejects); ``"metric"`` = the exit
        criteria are met but the quality metric keeps holding below the stage's pass bar
        (refinement that can't clear the quality gate). A gate stall is refined to
        ``"binary"`` when its configured command cannot resolve on this host, because
        editing the command — not relaxing an exit criterion — is the remedy. Ported
        from the legacy code watchdog's _note_stall/_escalate_stall."""
        if not stage:
            return False
        key = f"{loop.id}:{stage}"
        from personalclaw.loop import tasks_link

        stage_findings = self._findings_for_stage(loop, idx, findings)
        floor = self._stall_notified.get(key, 0) + _STALL_FINDINGS
        if len(stage_findings) < floor:
            return False
        worked = await self._cycles_of_work(loop, stage, stage_findings)
        if worked < floor:
            return False
        # Progress guard: a stage that keeps RESOLVING tasks (each module task
        # completing, one per cycle) is making real forward progress, not spinning.
        # A "stall" is findings piling up with NO ground-truth progress. So before
        # escalating, observe the stage's resolved-task count: if it has advanced
        # since the last check, the stage is progressing — re-baseline and defer the
        # stall rather than false-pausing a working multi-task build. Only when the
        # count is flat across _STALL_FINDINGS findings is the stage genuinely stuck.
        # (A stage with no queued tasks — e.g. a doc-only stage — reports 0 and is
        # gated by the finding count alone, exactly as before.)
        resolved_now = await tasks_link.resolved_stage_task_count(loop, stage)
        if resolved_now > self._stall_progress.get(key, 0):
            self._stall_progress[key] = resolved_now
            logger.info(
                "code: stage %r for %s deferring stall — %d task(s) resolved "
                "(real progress, not spinning)",
                stage,
                loop.id,
                resolved_now,
            )
            return False
        missing_command: tuple[str, str, _CommandRunnability] | None = None
        if cause == "gate":
            from personalclaw.loop.loop import effective_dir

            ws = effective_dir(loop)
            for label, command in _stage_commands(loop, stage):
                runnable = _command_runnable_here(command, ws)
                if runnable.reason == _BINARY_NOT_ON_PATH:
                    missing_command = (label, command, runnable)
                    cause = "binary"
                    break
        self._stall_notified[key] = worked
        title = str((loop.plan[idx] or {}).get("title", "")).strip() or stage
        logger.info(
            "code: stage %r stalled (%s) after %d findings for %s",
            stage,
            cause,
            _STALL_FINDINGS,
            loop.id,
        )
        stall_event = {
            "loop_id": loop.id,
            "stage": stage,
            "title": title,
            "findings": _STALL_FINDINGS,
            "cause": cause,
        }
        if missing_command is not None:
            label, command, runnable = missing_command
            stall_event.update(
                {
                    "label": label,
                    "command": redact_for_display(command),
                    "binary": runnable.binary,
                }
            )
        ctx.publish(
            loop.id,
            "stage_stalled",
            stall_event,
        )
        if missing_command is not None:
            _label, command, runnable = missing_command
            error_message = (
                f"Stage '{title}' produced {_STALL_FINDINGS}+ cycles without clearing because "
                f"`{runnable.binary}` is not on PATH here, so `{command}` cannot run. "
                "Edit the stored command, then resume."
            )
        elif cause == "gate":
            judged = self._last_gate(loop.id, stage)
            why = f" {judged}" if judged else ""
            error_message = (
                f"Stage '{title}' produced {_STALL_FINDINGS}+ cycles of work without clearing its "
                f"exit criteria — paused to avoid spinning.{why} Steer it (or relax a "
                "criterion), then resume."
            )
        else:
            error_message = (
                f"Stage '{title}' produced {_STALL_FINDINGS}+ cycles without clearing its quality "
                "bar — the work meets the exit criteria but keeps scoring below the stage's "
                "quality gate. Paused to avoid spinning; steer it (or relax the bar), then resume."
            )
        await self._block(loop, stage, ctx, error_message)
        return True

    async def _block(self, loop: Loop, stage: str, ctx, message: str) -> None:
        """Pause *loop* for its owner, Blocked with *message*: its stage worker's cycles are
        switched off so it stops spending turns while it waits (a steer or a resume arms them
        again), and the loop's page and its bell are told. Never raises into the cycle hook."""
        from personalclaw.loop import store
        from personalclaw.loop.manager import session_key

        try:
            nl = ctx.svc.get_by_session(session_key(loop.id))
            if nl is not None:
                await ctx.svc.update(nl.id, active=False)
        except Exception:
            logger.debug("code: pausing the stage worker of %s failed", loop.id, exc_info=True)
        try:
            store.update_status(loop.id, LoopStatus.BLOCKED, error_message=message)
        except (KeyError, store.TransitionError):
            pass
        ctx.publish(loop.id, "blocked", {"loop_id": loop.id, "stage": stage, "reason": message})

    async def _asks_its_owner(self, loop: Loop, idx: int, stage: str, ctx) -> bool:
        """Pause for the owner at once when the stage's gate is held only by what no worker of the
        stage can change, rather than stand its worker back up to re-check finished work until the
        anti-spin pause. That is: its judge answered, and every criterion it did not pass is one
        the record cannot show or one held by something outside the stage's work (a fail it marked
        ``outside``), never a plain fail its workers can fix; and every task of the stage is done,
        or every one of those criteria is held from outside. Another cycle of its workers shows
        the gate nothing new; its owner can look at the work, and a steer that says a criterion is
        met, or what to change, reaches the gate. True iff it paused."""
        gate = next(
            (
                v
                for v in reversed(loop_files.get_verdicts(loop.id))
                if v.get("gate") == "stage" and v.get("stage") == stage
            ),
            None,
        )
        if gate is None or gate.get("passed") or not gate.get("judged"):
            return False
        unmet = [c for c in gate.get("criteria") or [] if c.get("verdict") != "pass"]
        if not unmet or any(c.get("verdict") == "fail" and not c.get("outside") for c in unmet):
            return False
        held_from_outside = all(c.get("outside") for c in unmet)
        if not held_from_outside:
            from personalclaw.loop import tasks_link

            tasks = await tasks_link.stage_tasks(loop, stage)
            if not tasks or not all(tasks_link._is_resolved(t.status) for t in tasks):
                return False
        title = str((loop.plan[idx] or {}).get("title", "")).strip() or stage
        held = (
            f"Stage '{title}' is held at its gate by something outside its work"
            if held_from_outside
            else f"Every task of stage '{title}' is done, but its gate can't confirm every exit "
            "criterion from what it observed"
        )
        looked = "; ".join(gate.get("observed") or [])
        message = (
            f"{held}, and another cycle of its workers would show it nothing new, so the loop "
            f"waits for you. {gate.get('done_reason') or ''}"
            + (f" The gate looked at {looked}." if looked else "")
            + " Steer the loop to tell it a criterion is met, or what to change, and it checks "
            "again."
        )
        await self._block(loop, stage, ctx, message)
        return True

    def _tick_decide(
        self, loop: Loop, idx: int, findings: list[dict], *, gate_passed: bool, metric: float | None
    ):
        """Build the immutable TickState snapshot for the ACTIVE stage and return the
        pure ``tick.evaluate`` Decision — the single authority for advance/hold/rollback/
        complete. The snapshot is derived entirely from persisted state (plan + phase
        timings + findings + the metric the adapter just observed), so a restarted
        supervisor re-derives the same Decision (the tick restartability guarantee).

        ``prior_step_floor`` is the metric bar the PRIOR stage cleared (its
        ``metric_pass``): a metric that regresses below it means the just-done upstream
        work broke → rollback. ``step_started_at`` uses the loop's current-run start
        (the finest per-stage clock persisted today); dwell is opt-in and coarse, so this
        is sufficient and honest rather than inventing a per-stage timestamp column."""
        from personalclaw.loop import tick

        plan = loop.plan or []
        tcfg = tick.tick_config_from_plan(plan, max_cycles=loop.max_cycles or 0)
        prior_floor = None
        if idx - 1 >= 0:
            prior_floor = tick.step_config_from_phase(plan[idx - 1]).metric_pass
        stage_findings = len(self._findings_for_stage(loop, idx, findings))
        _rb = (loop.kind_config or {}).get("rollbacks_on_stage") or {}
        rollbacks = int(_rb.get(str(idx), 0)) if isinstance(_rb, dict) else 0
        state = tick.tick_state_from_snapshot(
            step_index=idx,
            step_started_at=loop.started_at or 0.0,
            findings_total=stage_findings,
            findings_at_step_start=0,  # stage_findings is ALREADY per-stage → delta is itself
            gate_passed=gate_passed,
            metric=metric,
            prior_step_floor=prior_floor,
            rollbacks_on_step=rollbacks,
            # The tick's own `total_cycles` counter, fed from the ledger projection this method
            # was handed (the cached `loops.total_cycles` column is retired; it
            # additionally lagged by one progress poll — see design.py's note).
            total_cycles=len(findings),
        )
        return tick.evaluate(tcfg, state, time.time())

    async def _observe_stage_metric(
        self, loop: Loop, idx: int, stage: str, findings: list[dict], ctx
    ) -> float | None:
        """The graded quality metric for a METRIC-GATED stage — the scored judge's
        ``quality_score`` (0-5) for the latest stage finding, persisted to the quality
        trail (mirroring goal.py) so the tick metric gate + rollback reason over a real,
        restartable signal instead of the binary structural gate. Returns None (→ the
        tick metric branch stays inert) for a stage with no ``metric_pass`` OR when the
        judge can't score — never fabricates a number, and never raises into the cycle."""
        from personalclaw.loop import store, tick

        plan = loop.plan or []
        if not (0 <= idx < len(plan)):
            return None
        if tick.step_config_from_phase(plan[idx]).metric_pass is None:
            return None  # stage not metric-gated → structural gate is the whole gate
        stage_findings = self._findings_for_stage(loop, idx, findings)
        if not stage_findings:
            return None
        try:
            from personalclaw.loop import judge as judge_mod
            from personalclaw.loop.loop import effective_dir

            cfg = loop.kind_config or {}
            deliverable = str((plan[idx] or {}).get("deliverable", "")).strip()
            verdict = await judge_mod.assess_cycle(
                loop.task,
                "\n".join(str(c) for c in (plan[idx].get("exit_criteria") or [])),
                stage_findings[-1],
                stage_findings[:-1],
                loop_id=loop.id,
                verify_command=str(cfg.get("verify_command", "")),
                workspace=effective_dir(loop) or None,
                deliverables=[deliverable] if deliverable else None,
            )
        except Exception:
            logger.debug("loop %s: stage-metric judge failed (non-fatal)", loop.id, exc_info=True)
            return None
        if self._still_ours(loop) is None:
            return None  # it stopped, paused or went while the stage was scored: nothing is written
        if verdict is None:
            return None
        cycle = int((stage_findings[-1] or {}).get("cycle", len(findings)))
        store.record_quality_score(loop.id, verdict.quality_score)
        loop_files.write_verdict(
            loop.id, cycle, {"cycle": cycle, "stage": stage, **verdict.to_dict()}
        )
        ctx.publish(
            loop.id,
            "cycle_verdict",
            {
                "loop_id": loop.id,
                "cycle": cycle,
                "stage": stage,
                "quality_score": verdict.quality_score,
                "done": bool(verdict.done),
                "marginal_value": verdict.marginal_value,
                "regressed": bool(verdict.regressed),
            },
        )
        return float(verdict.quality_score)

    async def _apply_advance(
        self, loop: Loop, idx: int, stage: str, decision, metric: float | None, ctx
    ) -> bool:
        """Apply an ADVANCE/COMPLETE Decision: mark the stage done, reconcile its tasks,
        then either COMPLETE the loop (last stage) or activate the next stage + re-arm the
        brief/nudge. The stage-advance side-effects the pure engine can't own."""
        from personalclaw.loop import store, tasks_link
        from personalclaw.loop.manager import write_brief

        cid = loop.id
        plan = loop.plan or []
        store.set_phase_status(cid, stage, "done")
        # Cleared its gate → drop any stall flag + progress baseline so the in-memory
        # state doesn't leak (and a later re-entry of this key starts fresh).
        self._stall_notified.pop(f"{cid}:{stage}", None)
        self._stall_progress.pop(f"{cid}:{stage}", None)
        # The supervisor (not the worker) is the authority the stage is met — close its
        # still-open tasks so the cockpit doesn't show a done stage with open tasks.
        await tasks_link.reconcile_phase_done(cid, stage)
        from personalclaw.loop import tick

        if decision.action is tick.Action.COMPLETE or idx >= len(plan) - 1:
            await ctx.complete(cid, "all stages complete")
            return True
        next_stage = self.phase_key(plan[idx + 1])
        if next_stage:
            store.set_phase_status(cid, next_stage, "active")
        refreshed = store.get(cid)
        if refreshed is not None:
            write_brief(refreshed)  # re-arm the brief so the worker targets the new stage
        # Refresh the live worker's autonudge MESSAGE (cycle_nudge embeds the stage
        # directive, set once at start) so it names the new stage, not the old one.
        from personalclaw.loop.manager import rearm_nudge_message

        await rearm_nudge_message(ctx.svc, cid)
        ctx.publish(
            cid,
            "stage_advance",
            {"loop_id": cid, "completed_stage": stage, "next_stage": next_stage, "metric": metric},
        )
        return False

    async def _apply_rollback(self, loop: Loop, idx: int, stage: str, decision, ctx) -> bool:
        """Apply a ROLLBACK Decision: the stage's quality metric regressed below the prior
        stage's floor → step back to that prior stage to re-fix the upstream work. Flip the
        current stage back to pending, re-activate the prior stage, bump the per-stage
        rollback counter (tick's rollback_cap turns runaway rollbacks into COMPLETE-blocked),
        re-arm the brief/nudge, and emit the ``rolled_back`` SSE the cockpit listens for."""
        from personalclaw.loop import store
        from personalclaw.loop.manager import rearm_nudge_message, write_brief

        cid = loop.id
        plan = loop.plan or []
        prior_idx = max(0, decision.step_index)
        prior_stage = self.phase_key(plan[prior_idx]) if 0 <= prior_idx < len(plan) else ""
        # Current stage → pending (it must be re-earned after the upstream fix); prior → active.
        store.set_phase_status(cid, stage, "pending")
        if prior_stage:
            store.set_phase_status(cid, prior_stage, "active")
        # Per-stage rollback counter (kind_config) so tick's rollback_cap can bound it.
        cfg = dict(loop.kind_config or {})
        counts = dict(cfg.get("rollbacks_on_stage", {}) or {})
        counts[str(idx)] = int(counts.get(str(idx), 0)) + 1
        store.merge_kind_config(cid, {"rollbacks_on_stage": counts})
        self._stall_notified.pop(f"{cid}:{stage}", None)
        self._stall_progress.pop(f"{cid}:{stage}", None)
        refreshed = store.get(cid)
        if refreshed is not None:
            write_brief(refreshed)
        await rearm_nudge_message(ctx.svc, cid)
        logger.info("loop %s: ROLLBACK stage %d→%d (%s)", cid, idx, prior_idx, decision.reason)
        ctx.publish(
            cid,
            "rolled_back",
            {
                "loop_id": cid,
                "from_stage": stage,
                "to_stage": prior_stage,
                "reason": decision.reason,
                "metric": decision.metric,
            },
        )
        return False

    async def _stage_gate_passed(
        self, loop: Loop, idx: int, findings: list[dict], ctx
    ) -> bool | None:
        """Whether the ACTIVE stage's exit criteria are met — the supervisor's own
        verification (never the worker's self-report). Needs work-evidence (≥1 stage
        finding); applies a STAGE-APPROPRIATE gate; then a conservative judge over the
        exit criteria + evidence. Defaults to NOT passed on any ambiguity.

        The judge is shown what the stage did, as the supervisor observed it
        (:mod:`personalclaw.loop.stage_evidence`): every file the loop changed in a workspace git
        tracks (the diff, and each changed file as it is now), or in a folder git does not track
        the files the stage's findings name, read from disk; every file its deliverable names; and
        the checks it ran, with what they printed, each test named where the runner can be asked
        to. A criterion about a second file, or about one named test passing, is judged on that,
        not on a worker's word for it.

        Stage-appropriate gating (the durable fix for the planning-stage hard-fail):
        a build/test command is the done-ness signal for stages that produce buildable
        CODE, NOT for a planning/scaffold-DESIGN stage whose deliverable is a doc and
        which runs before any buildable project exists. Running `npm run build` there
        exits 254 (ENOENT, no package.json) → a permanent FALSE → the stage never
        advances. So a verify/test command only gates a stage when its project is
        actually buildable in the workspace yet (a manifest exists); otherwise the
        command is skipped (can't run) and the stage gates on the judge + an independent
        deliverable-existence check (ground truth, not the worker's self-report). None when the
        loop stopped, paused or went while the gate waited (on git's read of what the stage changed,
        on a check, on the read of the stage's tasks, on the judge): nothing more is run, judged or
        recorded."""
        plan = loop.plan or []
        if idx < 0 or idx >= len(plan):
            return False
        phase = plan[idx]
        stage = self.phase_key(phase)
        exit_criteria = [
            str(c).strip() for c in (phase.get("exit_criteria") or []) if str(c).strip()
        ]
        stage_findings = self._findings_for_stage(loop, idx, findings)
        work_done = len(stage_findings) >= 1
        if not exit_criteria:
            return work_done  # no explicit gate → advance once work happened
        if not work_done:
            return False
        # The dir the worker actually wrote to — workspace_dir when a codebase was bound,
        # else the project context dir. Reading loop.workspace_dir directly would miss the
        # deliverable for a context-dir loop (no explicit workspace) and silently skip the
        # ground-truth check. `effective_dir` is the one resolver both gate paths share.
        from personalclaw.loop import stage_evidence
        from personalclaw.loop.gates import (
            CheckReport,
            criteria_verdicts,
            judge_verdict,
            run_verify_command,
        )
        from personalclaw.loop.loop import effective_dir

        ws = effective_dir(loop)
        base = str((loop.kind_config or {}).get(_BASE_KEY) or "")
        # Git reads what the stage changed in a worker thread, a process a read, so the gateway
        # keeps answering; a loop that stopped, paused or went meanwhile is judged on nothing.
        # No git lock: the land's merge, the one git that writes this tree, runs earlier in this
        # same pass.
        observed = await asyncio.to_thread(_observe_stage, ws, base, stage_findings)
        if self._still_ours(loop) is None:
            return None
        if not self._deliverable_is_there(loop, phase, ws, exit_criteria, observed, findings, ctx):
            return False
        checks = _stage_commands(loop, stage, tests_changed=observed.tests_changed())
        passed_a_command = False  # a deterministic check that decides the gate RAN and PASSED
        for label, cmd in checks:
            # Two distinct can't-run states both fall through to the judge, exactly as
            # before; only their observable reason differs. A missing binary is an
            # operator-fixable command defect. A missing manifest means a planning /
            # pre-scaffold stage is not buildable yet.
            runnable = _command_runnable_here(cmd, ws)
            if not runnable:
                skipped = (
                    f"binary `{runnable.binary}` not on PATH"
                    if runnable.reason == _BINARY_NOT_ON_PATH
                    else "project not buildable yet"
                )
                ctx.publish(
                    loop.id,
                    "gate_check",
                    {
                        "loop_id": loop.id,
                        "label": label,
                        "command": redact_for_display(cmd),
                        "ok": None,
                        "stage": stage,
                        "skipped": skipped,
                        "runnability_reason": runnable.reason,
                        **({"binary": runnable.binary} if runnable.binary else {}),
                    },
                )
                stage_evidence.observe_check(
                    observed, label, cmd, None, CheckReport(not_run=skipped)
                )
                continue
            report = CheckReport(watch=observed.watch())
            ok = await run_verify_command(
                cmd, ws or None, label=label, report=report, per_test=True
            )
            if self._still_ours(loop) is None:
                return None  # it stopped, paused or went while the check ran: no judge is asked
            stage_evidence.observe_check(observed, label, cmd, ok, report)
            if ok is False and _decides(label, stage):
                failed = f"the stage's {label} command failed" + (
                    f" (exit {report.exit_code})" if report.exit_code is not None else ""
                )
                ctx.publish(
                    loop.id,
                    "gate_check",
                    {
                        "loop_id": loop.id,
                        "label": label,
                        "command": redact_for_display(cmd),
                        "ok": False,
                        "stage": stage,
                        "output": report.output,
                    },
                )
                self._record_gate(
                    loop,
                    stage,
                    findings,
                    _not_judged(exit_criteria, failed),
                    observed=observed.seen,
                )
                return False
            # ok is None → couldn't run; the judge is told so, and why.
            if ok is True and _decides(label, stage):
                passed_a_command = True
        if checks:
            ctx.publish(loop.id, "gate_check", {"loop_id": loop.id, "ok": True, "stage": stage})
        evidence, evidence_note = await self._gate_evidence(loop, stage, stage_findings, observed)
        if self._still_ours(loop) is None:
            return None  # it stopped, paused or went while the stage's tasks were read: no judge
        prompt = _gate_prompt(phase, stage, exit_criteria, evidence, evidence_note)
        raw = await judge_verdict(prompt, loop_id=loop.id)
        if self._still_ours(loop) is None:
            return None  # it stopped, paused or went while the judge ruled: nothing is recorded
        verdicts, rendered = criteria_verdicts(raw, exit_criteria)
        passed = all(v["verdict"] == "pass" for v in verdicts)
        # A judge that rendered NO verdict (empty/prose — provider unavailable or the stream
        # errored, e.g. a model timeout) is a can't-judge, not a FAIL, when a deterministic
        # check already PASSED: otherwise a flaky judge permanently blocks a stage whose build/
        # test gate is green + tasks done + no queued work (observed: a complete engine stage
        # stuck for cycles on judge timeouts). Fall back to the deterministic pass; only block
        # when there's no deterministic pass to stand on. Either way the criteria are recorded.
        fallback = not rendered and passed_a_command
        self._record_gate(
            loop,
            stage,
            findings,
            verdicts,
            ctx=ctx,
            passed=passed or fallback,
            note="judge unavailable; passed on deterministic checks" if fallback else "",
            observed=observed.seen,
            judged=rendered,
        )
        return passed or fallback

    def _deliverable_is_there(
        self, loop: Loop, phase: dict, ws: str, exit_criteria: list[str], observed, findings, ctx
    ) -> bool:
        """Independent ground-truth check (no self-report): if the stage declares a document
        deliverable, it MUST exist on disk before the stage can pass. This gives a doc/planning
        stage a real gate (not transcript-only) and is the observe-don't-trust requirement. Every
        file it names is read for the judge (into *observed*). False, with the gate recorded, when
        it names a file and none is in the work folder."""
        from personalclaw.loop import stage_evidence

        stage = self.phase_key(phase)
        deliverable = str(phase.get("deliverable", "")).strip()
        found = stage_evidence.observe_deliverable(observed, ws, deliverable) if ws else None
        if found is None:
            return True
        ctx.publish(
            loop.id,
            "gate_check",
            {
                "loop_id": loop.id,
                "label": "deliverable",
                "deliverable": deliverable,
                "ok": bool(found),
                "stage": stage,
                **({"content_bytes": sum(size for _, size in found)} if found else {}),
            },
        )
        if not found:
            # A concrete file was named and none is in the work folder → block.
            self._record_gate(
                loop,
                stage,
                findings,
                _not_judged(
                    exit_criteria, f"the deliverable `{deliverable}` is not in the work folder"
                ),
                observed=observed.seen,
            )
        return bool(found)

    async def _gate_evidence(
        self, loop: Loop, stage: str, stage_findings: list[dict], observed
    ) -> tuple[str, str]:
        """What a stage's judge reads, and a note on what was left out.

        First what the supervisor observed: the stage's tasks and their status, then what it
        observed of the stage's work (*observed*, a ``stage_evidence.Observed``: the changes, the
        files, the deliverable, the checks it ran); then what the loop's owner told it, in their
        own words; then the workers' findings, their own account, each with its summary, key
        insight, the files it says it touched and the evidence it recorded. A record too long for
        one judge call keeps the newest findings and the middle of a long evidence block, and the
        note says what is not shown, so a criterion that depends on it is answered can't tell
        rather than guessed."""
        from personalclaw.loop import stage_evidence, tasks_link
        from personalclaw.loop.loop import effective_dir

        tasks = await tasks_link.stage_tasks(loop, stage)
        titles = {t.id: str(t.title or "") for t in tasks}
        parts: list[str] = []
        if tasks:
            parts.append(
                "Tasks of this stage, from its task list (observed by the supervisor):\n"
                + "\n".join(f"- [{getattr(t.status, 'value', t.status)}] {t.title}" for t in tasks)
            )
            done = sum(1 for t in tasks if tasks_link._is_resolved(t.status))
            count = f"{len(tasks)} task" + ("s" if len(tasks) != 1 else "")
            observed.seen.insert(
                0,
                f"the stage's {count}, "
                + ("all done" if done == len(tasks) else f"{done} of them done"),
            )
        seen = list(observed.blocks)
        if observed.checks:
            seen.append(
                f"Checks the supervisor ran itself, in {effective_dir(loop)}:\n"
                + "\n".join(observed.checks)
            )
        if seen:
            parts.append(
                "Observed directly by the supervisor (not reported by a worker):\n\n"
                + "\n\n".join(seen)
            )
        owner = stage_evidence.owner_block(loop_files.get_nudges(loop.id))
        if owner:
            parts.append(owner)
        workers, notes = stage_evidence.findings_block(stage_findings, titles)
        if workers:
            parts.append(workers)
        notes = [*observed.cut, *notes]
        if notes:
            notes.append(
                "If a criterion depends on evidence that is not shown, answer cant_tell and say "
                "what is missing."
            )
        return "\n\n".join(parts), " ".join(notes)

    def _record_gate(
        self,
        loop: Loop,
        stage: str,
        findings: list[dict],
        verdicts: list[dict],
        *,
        ctx=None,
        passed: bool = False,
        note: str = "",
        observed: list[str] | None = None,
        judged: bool = False,
    ) -> None:
        """Record one stage-gate evaluation on the loop's ledger: a verdict for each exit
        criterion (pass, fail or can't tell, each with its reason) and the sentence that sums it
        up, which the loop's page shows and a Blocked message quotes; what the gate looked at
        (*observed*, one line each, which the page and a pause say too); and whether its judge
        gave an answer (*judged*). With *ctx* it is told to the page live too; without, the
        evaluation stopped at a check that already said so."""
        from personalclaw.workflows.judge_contract import Verdict

        sentence = _gate_sentence(verdicts) if not passed or not note else note
        record = {
            "gate": "stage",
            "stage": stage,
            "verdict": (Verdict.PASS if passed else Verdict.REJECT).value,
            "passed": passed,
            "done_reason": sentence,
            "criteria": verdicts,
            "shortfalls": [v["criterion"] for v in verdicts if v["verdict"] != "pass"],
            "observed": list(observed or []),
            "judged": judged,
        }
        if note:
            record["note"] = note
        try:
            loop_files.write_verdict(loop.id, len(findings), record)
        except Exception:
            logger.warning("code: recording the gate of %s failed", loop.id, exc_info=True)
        if ctx is not None:
            ctx.publish(
                loop.id,
                "gate_check",
                {
                    "loop_id": loop.id,
                    "label": "exit criteria",
                    "ok": passed,
                    "stage": stage,
                    "criteria": verdicts,
                    "output": "" if passed else sentence,
                },
            )

    async def _check_work_post_gate(self, loop: Loop, idx: int, findings: list[dict], ctx) -> bool:
        """Post-gate hook — the unattended half of check-work.

        Runs only when ``loops.check_work_stages`` is on (default off). The stage gate
        above verifies the DECLARED deliverable and the configured verify/test command;
        it cannot see the case where the worker's own findings claim MORE than the gate
        command covers ("also wrote `docs/x.md`" when nothing wrote it). So this
        re-derives 2-4 executable checks from what the stage actually claimed and runs
        them against the filesystem — the same ``personalclaw.check_work`` module the
        bundled ``check-work`` skill uses, so there is one behavior under one name.

        Returns the (possibly downgraded) gate verdict: ``False`` when a derived check
        FAILED, which holds the stage exactly as a failed exit criterion would.
        Unverifiable and underivable checks never downgrade a pass — the hook adds
        ground truth, it does not invent doubt.
        """
        try:
            from personalclaw.config import AppConfig

            if not bool(AppConfig.load().loops.check_work_stages):
                return True
        except Exception:
            logger.debug("check_work_stages config unreadable; hook skipped", exc_info=True)
            return True
        try:
            from personalclaw.check_work import derive_and_run
            from personalclaw.loop.loop import effective_dir

            ws = effective_dir(loop)
            if not ws:
                return True
            plan = loop.plan or []
            phase = plan[idx] if 0 <= idx < len(plan) else {}
            stage = self.phase_key(phase)
            claim_text = "\n".join(
                [
                    str(phase.get("deliverable", "") or ""),
                    *(
                        str(f.get("summary", "") or f.get("key_insight", "") or "")
                        for f in self._findings_for_stage(loop, idx, findings)
                    ),
                ]
            )
            report = derive_and_run(claim_text, root=ws)
            if not report.results:
                return True
            ctx.publish(
                loop.id,
                "gate_check",
                {
                    "loop_id": loop.id,
                    "label": "check_work",
                    "stage": stage,
                    "ok": report.verdict != "fail",
                    "verdict": report.verdict,
                    "checks": [
                        {
                            "label": r.check.label,
                            "how": r.check.how,
                            "status": r.status,
                            "evidence": r.evidence[:300],
                        }
                        for r in report.results
                    ],
                },
            )
            if report.failed:
                logger.info(
                    "check-work post-gate held stage %s of %s: %s",
                    stage,
                    loop.id,
                    "; ".join(f"{r.check.label}: {r.evidence}" for r in report.failed)[:500],
                )
                return False
            return True
        except Exception:
            # Fail OPEN: the hook is an extra observation, never a new way to wedge a
            # loop. A broken hook must not hold a stage the real gate passed.
            logger.debug("check-work post-gate hook failed for %s", loop.id, exc_info=True)
            return True

    async def autopilot_queue(self, loop: Loop) -> Loop | None:
        """Autopilot tick: queue every not-terminal task of the ACTIVE stage that
        isn't already queued, so the scheduler always has the full stage to drive.
        Respects the phase barrier (only the active stage's tasks are queued). Returns
        the refreshed loop if it queued anything, else None. Never raises. Ported from
        code/watchdog._autopilot_queue."""
        from personalclaw.loop import store, tasks_link

        cid = loop.id
        try:
            idx = self.active_stage_index(loop)
            if idx < 0:
                return None
            stage = self.phase_key(loop.plan[idx])
            list_id = tasks_link.phase_list_id(loop, stage)
            if not list_id:
                return None
            from personalclaw.tasks import registry

            tasks, _ = await registry.collect_tasks(task_list_id=list_id)
            queued = set((loop.kind_config or {}).get("queued_task_ids", []) or [])
            to_queue = [
                t.id for t in tasks if t.id not in queued and not tasks_link._is_resolved(t.status)
            ]
            if not to_queue:
                return None
            store.queue_tasks(cid, to_queue)
            return store.get(cid)
        except Exception:
            logger.debug("autopilot_queue failed for %s", cid, exc_info=True)
            return None

    async def schedule(self, loop: Loop, ctx, *, judge_on_drain: bool = True) -> bool:
        """Keep the active stage's work moving with ONE writer at a time — the watchdog asks this
        every poll, and :meth:`on_new_cycle` asks it before it judges a stage.

        (Autopilot) queue the stage's tasks; in parallel mode reap finished task workers and
        start ready ones in their own worktrees; then stand the stage worker down while any task
        worker runs, and stand it back up when none does (:meth:`_one_writer`). Asked every poll,
        not only when a finding lands, so a stage fans out before the stage worker's first cycle
        on it rather than after the stage worker has already done the work in the main tree.
        When the last of a stage's task workers is reaped, the stage is judged then and there
        (:meth:`_judge_on_drain`; *judge_on_drain* is off for :meth:`on_new_cycle`, which judges
        next anyway). Returns True iff the loop stopped running: it paused for its owner (a merge
        the scheduler could not settle, a task that ran out of cycles, no branch to merge into), it
        stopped, paused or went while the poll's git ran, the pass read its tasks or git readied
        their worktrees (:meth:`_still_ours`), or that judgement ended it."""
        from personalclaw.loop import store

        # Git answers in a worker thread, so the gateway keeps answering meanwhile; a loop that
        # stopped, paused or went while it did is asked nothing.
        ws = (loop.workspace_dir or "").strip()
        polled = await asyncio.to_thread(self._poll_git, loop, ws)
        if self._still_ours(loop) is None:
            return True
        # Every commit of the loop's, the stage worker's in the workspace itself as much as a
        # task's, is made under the owner's name: with git holding none there, the loop stops
        # and asks before any worker's next cycle, rather than leave a worker to make one up.
        if polled.repo and not polled.named:
            self._ask_for_identity(loop, ws, ctx)
            return True
        loop = self._note_start_point(loop, polled.base)
        if loop.autopilot:
            refreshed = await self.autopilot_queue(loop)
            if refreshed is not None:
                now = self._still_ours(loop)
                if now is None:
                    return True  # the loop stopped running while its tasks were read
                loop = now
        idx = self.active_stage_index(loop)
        if idx < 0:
            return False
        if polled.parallel and self._is_parallel(loop):
            if loop.id in self._scheduling:
                return False  # another pass for this loop is under way
            stage = self.phase_key((loop.plan or [])[idx])
            working = bool(self._live_task_workers(loop, ctx.svc))
            self._landed.discard(loop.id)
            self._scheduling.add(loop.id)
            try:
                # No branch checked out (the poll read it): the work would land on no branch.
                if polled.head:
                    self._ask_for_a_branch(loop, ws, polled.head, ctx)
                    return True
                if await self._schedule_parallel(
                    loop, stage, (loop.workspace_dir or "").strip(), ctx
                ):
                    return True
            finally:
                self._scheduling.discard(loop.id)
            loop = store.get(loop.id) or loop
            # The stage's work is in when its last task worker is reaped, or when work its owner
            # approved merging lands (an Attended loop's tasks wait for that, their workers gone).
            drained = working or loop.id in self._landed
            self._landed.discard(loop.id)
            if judge_on_drain and drained and await self._judge_on_drain(loop, idx, stage, ctx):
                return True
            loop = store.get(loop.id) or loop
        await self._one_writer(loop, ctx)
        return False

    def _start_point_unknown(self, loop: Loop) -> bool:
        return not ((loop.kind_config or {}).get(_BASE_KEY) or loop.id in self._no_start_point)

    def _note_start_point(self, loop: Loop, base: str) -> Loop:
        """Record where the loop's run starts in its work folder (``worktree.start_point``), once,
        at its first poll: its stages' gates read what the run changed against it. Its first
        cycle has not landed yet then (a worker's first turn waits out its first idle period,
        longer than a poll), so nothing of the run's work is before it. A loop already at work
        when it is first asked, or in a folder git does not track, records none: its gates read
        the files its findings name instead. *base* is what the poll read (:meth:`_poll_git`)."""
        if not self._start_point_unknown(loop):
            return loop
        from personalclaw.loop import store

        if not base:
            self._no_start_point.add(loop.id)
            return loop
        store.merge_kind_config(loop.id, {_BASE_KEY: base})
        return store.get(loop.id) or loop

    async def _judge_on_drain(self, loop: Loop, idx: int, stage: str, ctx) -> bool:
        """The stage's last task worker was just reaped: judge the stage now, on its tasks' work.

        A task worker writes its finding and ends its turn, and is reaped a poll or two later,
        once that turn is over; the finding's own cycle found it still at work and left the stage
        unjudged. Nothing judged it after that until the stage worker, stood back up, spent a
        turn re-checking finished work and wrote a finding of its own, and a loop whose every
        task was done spun on like that. Judged only for a running loop, when every task of the
        stage is resolved and no finding is still to be credited (the watchdog judges that cycle
        itself, in this same poll). True iff the loop is no longer running: it completed, or its
        gate paused it."""
        from personalclaw.loop import store, tasks_link

        if loop.status != LoopStatus.RUNNING.value:
            return False
        if self._live_task_workers(loop, ctx.svc) or self.active_stage_index(loop) != idx:
            return False
        tasks = await tasks_link.stage_tasks(loop, stage)
        if not tasks or not all(tasks_link._is_resolved(t.status) for t in tasks):
            return False
        loop_files.record_cycle_findings(loop.id)
        findings = loop_files.get_findings(loop.id)
        if len(findings) > loop_files.credited_cycles(loop.id):
            return False
        await self._judge_from(loop, findings, ctx)
        now = store.get(loop.id)
        return now is None or now.status != LoopStatus.RUNNING.value

    async def _one_writer(self, loop: Loop, ctx) -> None:
        """The stage worker and the task workers never write at once.

        While a task worker runs, the stage worker's cycles stand down (its nudge loop is
        deactivated, not removed); once none runs, it stands back up to carry the stage — its
        remaining tasks, a gate its work has to clear. Only a stand-down this scheduler made is
        undone here: a stage worker that ran out of cycles, or that a stall paused, is left as
        it is. Two writers on one tree is how a stage worker's uncommitted edit and a task
        worker's copy of the same task (cut from HEAD, without it) both landed, and how two
        sessions queued on one local model until every call timed out."""
        from personalclaw.loop.manager import session_key

        stage_worker = ctx.svc.get_by_session(session_key(loop.id))
        if stage_worker is None:
            return
        if self._live_task_workers(loop, ctx.svc):
            if getattr(stage_worker, "active", False):
                self._stood_down.add(loop.id)
                await ctx.svc.update(stage_worker.id, active=False)
        elif loop.id in self._stood_down:
            self._stood_down.discard(loop.id)
            await ctx.svc.update(stage_worker.id, active=True)

    async def on_new_cycle(self, loop: Loop, findings: list[dict], ctx) -> bool:
        """Per-cycle SDLC orchestration: schedule the stage's work (:meth:`schedule`); gate the
        active stage; on pass, mark it done, advance (re-arm the brief for the next stage) or
        COMPLETE on the last stage. Returns True iff the loop completed. Owns this cycle's
        done-ness (the watchdog skips its generic signal)."""
        from personalclaw.loop import store

        cid = loop.id
        # The scheduler first, so a task worker that just finished is merged before its stage
        # is judged. A merge conflict it can't auto-resolve pauses the loop.
        if await self.schedule(loop, ctx, judge_on_drain=False):
            return False  # it stopped running: paused for its owner, or ended meanwhile
        loop = store.get(cid) or loop
        if self.active_stage_index(loop) < 0:
            # No stage plan: complete once a finding lands AND any verify/test passes
            # (the project-level "prove it" gate). Otherwise keep going.
            return await self._no_stage_done(loop, findings, ctx)
        return await self._judge_from(loop, findings, ctx)

    async def _judge_from(self, loop: Loop, findings: list[dict], ctx) -> bool:
        """Judge the active stage, and each stage it hands over to. True iff the loop completed.

        A stage that advances hands over to the next at once, which is judged in the same cycle
        when its work is already there: a worker that ran ahead into it, or its tasks all done.
        Without that a loop whose every task was done waited for one more finding per stage, and
        spun re-checking finished work instead."""
        from personalclaw.loop import store

        for ahead in range(len(loop.plan or [])):
            judged = await self._judge_active_stage(loop, findings, ctx, ahead=bool(ahead))
            if judged is not None:
                return judged
            loop = store.get(loop.id) or loop
        return False

    async def _judge_active_stage(self, loop: Loop, findings: list[dict], ctx, *, ahead: bool):
        """Judge the active stage once: True when the loop completed, False when it keeps
        cycling (or paused), None when the stage advanced and the next is to be judged now.

        *ahead* is the stage just handed over by an advance in this same cycle: it is judged only
        when its work is already there — findings that name it, or every task of it done — so an
        untouched stage is never passed on the evidence of the stage before it."""
        plan = loop.plan or []
        idx = self.active_stage_index(loop)
        if idx < 0:
            return False
        stage = self.phase_key(plan[idx])
        # A check this stage's gate runs that the shell denylist refuses can never pass it: say so
        # and pause now, rather than judge the stage without it or cycle on toward the budget.
        if refused := _refused_stage_check(loop, plan[idx], stage):
            gates.pause_for_refusal(loop.id, refused, ctx.publish)
            return False  # paused NEEDS_INPUT — watchdog stops the cycle
        # Don't let a lenient gate advance a stage while it still has READY QUEUED
        # tasks the worker hasn't run — that would skip the user's other queued work.
        # (Only bites when work is actually queued; an empty queue = the old free-run.)
        from personalclaw.loop import tasks_link

        if await tasks_link.ready_queued_tasks(loop, stage):
            return False  # real queued work pending → keep cycling
        if self._live_task_workers(loop, ctx.svc):
            return False  # task-workers still running → wait for them
        if ahead and not await self._stage_work_is_there(loop, idx, stage, findings):
            return False
        # ── the stepwise lifecycle decision IS the one pure tick.evaluate ────────────
        # Observe the two inputs the decision needs — the adapter's I/O, per the tick
        # purity contract (loop/tick.py): the STRUCTURAL gate (the supervisor runs the
        # verify command + judges the exit criteria over observed ground truth, never the
        # worker's self-report) and, only for a metric-gated stage, a graded QUALITY
        # metric (the scored judge, persisted to the quality trail so the metric gate +
        # rollback have a live signal). Then tick.evaluate turns (gate, metric, timing,
        # budget) into ONE Decision — no advance/hold logic is duplicated here. For a
        # plan that declares no tick keys (every plan by default) evaluate degrades to the
        # exact prior behavior: gate passed → advance/complete, else → keep executing.
        from personalclaw.loop import tick

        gate_passed = await self._stage_gate_passed(loop, idx, findings, ctx)
        if gate_passed is None:
            return False  # it stopped, paused or went while its gate waited
        if gate_passed:
            gate_passed = await self._check_work_post_gate(loop, idx, findings, ctx)
        metric = (
            await self._observe_stage_metric(loop, idx, stage, findings, ctx)
            if gate_passed
            else None
        )
        if self._still_ours(loop) is None:
            return False  # it stopped, paused or went while its stage was judged: no decision
        decision = self._tick_decide(loop, idx, findings, gate_passed=gate_passed, metric=metric)
        if decision.action is tick.Action.ROLLBACK:
            return await self._apply_rollback(loop, idx, stage, decision, ctx)
        if decision.action in (tick.Action.ADVANCE, tick.Action.COMPLETE):
            if await self._apply_advance(loop, idx, stage, decision, metric, ctx):
                return True
            return None  # the next stage is judged now, if its work is there
        # EXECUTE / HOLD / WAITING → keep cycling this stage. A stage that grinds
        # _STALL_FINDINGS+ cycles without ever advancing is stuck — whether it's failing
        # the STRUCTURAL gate (busywork the gate rejects) OR persistently HOLDing below
        # its quality metric_pass (refinement that never clears the bar). Both burn to
        # budget silently otherwise, so escalate either way and let the user steer / relax
        # the bar, and again if as many more cycles of work pass without clearing (a steer
        # that did not unstick it). The escalation's own cycles-of-work threshold prevents it
        # firing on a stage that's only briefly holding. (WAITING — a worker turn still in flight —
        # is transient and shouldn't accrue toward a stall; escalate only on EXECUTE/HOLD.)
        if decision.action in (tick.Action.EXECUTE, tick.Action.HOLD):
            # HOLD is always a quality-metric hold (the structural gate passed but the
            # metric is below pass); EXECUTE here means the structural gate didn't clear.
            cause = "metric" if decision.action is tick.Action.HOLD else "gate"
            # A gate held only by what no worker can change asks its owner now, rather than
            # cycles of re-checking finished work until the stall below.
            if cause == "gate" and await self._asks_its_owner(loop, idx, stage, ctx):
                return False
            if not await self._escalate_stall_if_stuck(
                loop, idx, stage, findings, ctx, cause=cause
            ):
                # Its worker's next cycle reads what the gate found (`stage_directive`).
                from personalclaw.loop.manager import rearm_nudge_message

                await rearm_nudge_message(ctx.svc, loop.id)
        return False

    async def _stage_work_is_there(
        self, loop: Loop, idx: int, stage: str, findings: list[dict]
    ) -> bool:
        """Whether a stage just handed over already holds work to judge: findings that name it
        (a worker that ran ahead into it), or tasks that are all done."""
        if self._findings_for_stage(loop, idx, findings, explicit_only=True):
            return True
        from personalclaw.loop import tasks_link

        tasks = await tasks_link.stage_tasks(loop, stage)
        return bool(tasks) and all(tasks_link._is_resolved(t.status) for t in tasks)

    async def _get_task(self, task_id: str):
        from personalclaw.tasks import registry

        try:
            return await registry.get_task(task_id, provider_name="native")
        except Exception:
            return None

    async def _schedule_parallel(self, loop: Loop, phase_key: str, ws: str, ctx) -> bool:
        """Run the active phase's ready tasks concurrently — one worker per task in its
        own worktree, at most :func:`_pool_cap` at once. Reap+merge finished workers (freeing
        slots), then fill free slots with ready tasks. Returns True iff the loop stopped running:
        it paused for its owner, or it stopped, paused or went while the pass reaped its tasks or
        git readied their worktrees (:meth:`_still_ours`).

        A worker whose turn is still running is not reaped (it may be writing its worktree,
        which a merge removes), and no worktree is cut while the stage worker is mid-turn or its
        tree carries uncommitted changes: a worktree is cut from HEAD, so it would miss them and
        its merge back would collide with them. Those tasks stay the stage worker's, one writer
        on the one tree (:meth:`_one_writer`)."""
        from personalclaw.loop import store, tasks_link, worktree
        from personalclaw.loop.manager import session_key, task_session_key, teardown_task_worker
        from personalclaw.triggers.nudge import why_it_ended

        # 1. Reap finished task-workers, and land their work (`_land`).
        for tid in list((loop.kind_config or {}).get("queued_task_ids", []) or []):
            skey = task_session_key(loop.id, tid)
            sess = ctx.state._sessions.get(skey)
            if sess is not None and getattr(sess, "running", False):
                continue  # its turn is still writing
            if sess is None:
                task = await self._get_task(tid)
                if (
                    task is not None
                    and tasks_link._is_done(task.status)
                    and await asyncio.to_thread(worktree.branch_exists, ws, tid)
                ):
                    await teardown_task_worker(ctx.svc, loop.id, tid)
                    if await self._land(loop, tid, task, ws, ctx):
                        return True
                continue
            task = await self._get_task(tid)
            if task is not None and not tasks_link._is_done(task.status):
                worker = ctx.svc.get_by_session(skey)
                # A worker that cannot run again by itself: the nudge service switches its loop
                # off (and keeps it) once it spends its budget or its turns keep failing; one that
                # wrote a finding did its task. A loop that is GONE was torn down by something
                # else (a redo its owner chose, kept work she discarded, the ask below after she
                # steers), so its task is not finished, whatever an attempt set aside wrote: step 2
                # starts it afresh.
                ended = why_it_ended(worker) if worker is not None else ""
                if ended and loop_files.task_finding_count(loop.id, tid) > 0:
                    await tasks_link.mark_task_done(tid)
                    task = await self._get_task(tid) or task
                elif ended:
                    await teardown_task_worker(ctx.svc, loop.id, tid)
                    loop_files.write_question(loop.id, _ended_worker_question(loop, task, ended))
                    store.update_status(loop.id, LoopStatus.NEEDS_INPUT)
                    ctx.publish(loop.id, "needs_input", {"loop_id": loop.id})
                    return True
            if task is not None and tasks_link._is_done(task.status):
                await teardown_task_worker(ctx.svc, loop.id, tid)
                if not await asyncio.to_thread(worktree.branch_exists, ws, tid):
                    # Its branch is gone (its own merge removed it): settled, nothing to land or
                    # to ask about. Its chat was still in memory, which is all that brought it here.
                    store.unqueue_tasks(loop.id, [tid])
                    continue
                if await self._land(loop, tid, task, ws, ctx):
                    return True
        now = self._still_ours(loop)
        if now is None:
            return True  # the loop stopped running while the pass reaped its tasks
        loop = now
        # An Attended loop's finished work waits for its owner's merge, and nothing new starts on
        # top of it: a worktree is cut from the branch, which does not have that work yet. Once
        # the stage's running workers finish too, all of it is put to the owner in one review.
        waiting = await self._awaiting_merge(loop, ws, ctx)
        if waiting:
            if self._live_task_workers(loop, ctx.svc):
                return False
            return await self._ask_to_merge(loop, waiting, ws, ctx)
        # 2. Fill free slots with ready, not-yet-running tasks.
        slots = _pool_cap(loop) - len(self._live_task_workers(loop, ctx.svc))
        if slots <= 0:
            return False
        ready = await tasks_link.ready_queued_tasks(loop, phase_key)
        if ready:
            ready = await self._merged_prerequisites(loop, phase_key, ws, ready)
        if not ready:
            return False
        stage_worker = ctx.state._sessions.get(session_key(loop.id))
        if stage_worker is not None and getattr(stage_worker, "running", False):
            return False  # the stage worker is writing; fan out once its cycle ends
        return await self._fan_out(loop, ready[:slots], ws, ctx)

    async def _fan_out(self, loop: Loop, ready: list, ws: str, ctx) -> bool:
        """Cut a worktree for each of *ready* and start its task worker. Returns True iff the
        loop stopped running meanwhile.

        Every git step runs in a worker thread, so the gateway keeps answering while git works.
        Its owner's routes, nudge fires and turn callbacks run meanwhile, so after each wait the
        pass reads again what it acts on: a stage-worker turn that began during the checks, even
        one already over, may have left edits git did not see, so the tasks stay its own; a loop
        stopped, paused or deleted meanwhile starts no worker (:meth:`_still_ours`) and, when it
        cannot resume, keeps no fresh checkout (:meth:`_keep_or_sweep`); a task taken off the
        queue, cancelled or done meanwhile gets no worker."""
        from personalclaw.loop import manager, tasks_link, worktree
        from personalclaw.loop.manager import session_key, spawn_task_worker, task_session_key

        turns = _stage_turns(ctx, loop.id)
        # Every task's work is committed and merged as git is configured to commit here, so the
        # loop asks for an identity before it cuts a worktree whose work it could not commit.
        # An unborn HEAD gets a first commit to branch from, but only an Unattended loop makes
        # it: an Attended one puts nothing on its owner's branch unasked, so its tasks stay the
        # stage worker's, in the tree, where each edit is asked for.
        based = worktree.has_base_commit if posture.of(loop).asks else worktree.ensure_base_commit
        can_cut = await asyncio.to_thread(based, ws)
        if can_cut:
            can_cut = not await asyncio.to_thread(worktree.has_uncommitted_changes, ws)
        if self._still_ours(loop) is None:
            return True  # the loop ended while git read the tree, whatever git found
        if not can_cut or _stage_turns(ctx, loop.id) != turns:
            return False  # no base, a dirty tree, or a turn began while git read the tree
        # The stage worker stands down BEFORE the first task worker starts, so its next cycle
        # cannot fire in between (`_one_writer` stands it back up when the task workers drain).
        stage_nudge = ctx.svc.get_by_session(session_key(loop.id))
        if stage_nudge is not None and getattr(stage_nudge, "active", False):
            self._stood_down.add(loop.id)
            await ctx.svc.update(stage_nudge.id, active=False)
        # Create this phase's worktrees as ONE batch. Creation was serial
        # here, and a measurement found ~5.2 s per worktree on a 10K-file repo — a fan-out of
        # 4 spent ~21 s before any worker started. The pool is bounded
        # (min(cpu_count, 4)); each task's `scope` narrows its hydration to the paths
        # its plan names, or is empty for a full checkout when no scope resolves (or
        # when loops.worktree_sparse is off — scope_for_task is the config chokepoint).
        batch = [
            t for t in ready if ctx.svc.get_by_session(task_session_key(loop.id, t.id)) is None
        ]

        def cut() -> dict[str, str | None]:
            specs = [(t.id, worktree.scope_for_task(ws, *_task_scope_texts(t))) for t in batch]
            return worktree.add_worktrees(ws, specs, loop.tasks_project_id)

        async with manager.git_lock(loop.id):
            paths = await asyncio.to_thread(cut)
        for i, t in enumerate(batch):
            # The task first: nothing may wait between the loop's re-read and the spawn.
            fresh = await self._get_task(t.id)
            now = self._still_ours(loop)
            if now is None:
                await self._keep_or_sweep(loop, ws, [b.id for b in batch[i:]])
                return True
            wt_path = paths.get(t.id)
            queued = (now.kind_config or {}).get("queued_task_ids", [])
            if (
                wt_path is None
                or t.id not in queued
                or fresh is None
                or tasks_link._is_resolved(fresh.status)
            ):
                continue  # off the queue, cancelled or done meanwhile
            await spawn_task_worker(ctx.state, ctx.svc, loop, fresh, wt_path)
            ctx.publish(
                loop.id, "task_started", {"loop_id": loop.id, "task_id": t.id, "title": t.title}
            )
        return False

    def _still_ours(self, loop: Loop) -> Loop | None:
        """The loop as it is now, or None if this pass may no longer act for it: its row is gone,
        its status is no longer the one this pass began with (a Stop, a Pause, an ending), or its
        delete has begun (a delete sets no status before the row goes)."""
        from personalclaw.loop import manager, store

        now = store.get(loop.id)
        if now is None or now.status != loop.status or manager.being_deleted(loop.id):
            return None
        return now

    def _still_queued(self, loop: Loop, task_id: str) -> Loop | None:
        """The loop as it is now when this pass may still act for it (:meth:`_still_ours`) and
        *task_id* is still on its queue, else None."""
        now = self._still_ours(loop)
        if now is None or task_id not in (now.kind_config or {}).get("queued_task_ids", []):
            return None
        return now

    async def _keep_or_sweep(self, loop: Loop, ws: str, task_ids: list[str]) -> None:
        """The checkouts just cut for *task_ids* of a loop that ended meanwhile: one that cannot
        resume (gone, being deleted, or ended for good) keeps none that holds no work; a paused
        or failed one keeps them, since its Resume takes each worktree back as it is."""
        from personalclaw.loop import manager, store, worktree

        now = store.get(loop.id)
        if (
            now is None
            or manager.being_deleted(loop.id)
            or LoopStatus(now.status) in TERMINAL_STATUSES
        ):
            async with manager.git_lock(loop.id):
                await asyncio.to_thread(
                    worktree.sweep_finished, ws, task_ids, loop.tasks_project_id
                )

    def approve_merge(self, loop_id: str, tips: dict[str, str]) -> None:
        """Its owner approved merging each task in *tips* at the commit named (the review they
        read, ``POST /api/loops/{id}/merge``); the scheduler merges each there, or asks again."""
        self._merge_approvals.setdefault(loop_id, {}).update(tips)

    def _approved_tip(self, loop_id: str, task_id: str) -> str:
        return self._merge_approvals.get(loop_id, {}).get(task_id, "")

    def _drop_approval(self, loop_id: str, task_id: str) -> None:
        approved = self._merge_approvals.get(loop_id)
        if approved is not None:
            approved.pop(task_id, None)
            if not approved:
                self._merge_approvals.pop(loop_id, None)

    def _ask_for_identity(self, loop: Loop, ws: str, ctx) -> None:
        """Pause *loop* for its owner, since git has no identity to commit as in *ws* (the poll
        asked, :meth:`_poll_git`), rather than commit under an invented one."""
        from personalclaw.loop import store

        loop_files.write_question(
            loop.id, _no_identity_question(ws), asked_by=loop_files.SCHEDULER_QUESTION
        )
        store.update_status(loop.id, LoopStatus.NEEDS_INPUT)
        ctx.publish(loop.id, "needs_input", {"loop_id": loop.id})

    def _ask_for_a_branch(self, loop: Loop, ws: str, head: str, ctx) -> None:
        """Pause *loop* for its owner, since no branch is checked out in *ws* (*head*: where it is
        instead, which the poll read): its tasks' work would land on no branch."""
        from personalclaw.loop import store

        question = (
            f"This loop merges each finished task's work into the branch checked out in {ws}, and "
            f"no branch is checked out there: it is on {head}. Nothing was merged and no new task "
            "was started. Check out a branch there, then resume."
        )
        loop_files.write_question(loop.id, question, asked_by=loop_files.SCHEDULER_QUESTION)
        store.update_status(loop.id, LoopStatus.NEEDS_INPUT)
        ctx.publish(loop.id, "needs_input", {"loop_id": loop.id})

    async def _land(self, loop: Loop, tid: str, task, ws: str, ctx) -> bool:
        """A finished task's work goes into the workspace's checked-out branch: at once for an
        Unattended loop, and for an Attended one only at the commit its owner approved merging
        (:meth:`approve_merge`). Until then its work stays on its own branch, committed
        there so that what its owner reviews is what would land. Returns True iff the loop
        stopped running: it paused for its owner, or it stopped, paused or went meanwhile.

        Git reads and commits the task's work in a worker thread, so the gateway keeps
        answering meanwhile, and an Attended loop's review, which commits and may remove the
        worktree, under the loop's git lock, once the pass has read the loop again with the lock
        held: an ending whose settle went first leaves the review no git to run. After the git,
        the pass reads the loop again (:meth:`_still_queued`): a loop that ended meanwhile is asked
        nothing, and a task taken off its queue meanwhile is not merged. Its work stays on its
        branch either way, for its owner."""
        if posture.of(loop).asks:
            from personalclaw.loop import manager

            # It commits the task's work and may remove its worktree: under the loop's git lock,
            # and only for a loop still running once the lock is held, since an ending's settle
            # that took the lock first has kept or removed what the review would touch.
            async with manager.git_lock(loop.id):
                if self._still_queued(loop, tid) is None:
                    return self._still_ours(loop) is None
                review = await asyncio.to_thread(sdlc_git.review, ws, tid, loop.tasks_project_id)
        else:
            review = await asyncio.to_thread(sdlc_git.other_names, ws, tid)
        if self._still_queued(loop, tid) is None:
            return self._still_ours(loop) is None
        if review.nothing_new:
            # The task changed nothing the branch lacks (nothing at all, or a change already
            # there, the same patch another task landed): nothing to merge or to ask about.
            from personalclaw.loop import store

            store.unqueue_tasks(loop.id, [tid])
            ctx.publish(
                loop.id,
                "task_done",
                {
                    "loop_id": loop.id,
                    "task_id": tid,
                    "merged": False,
                    "already_on_base": review.already,
                },
            )
            return False
        if not review.committed:
            return False  # nothing to review yet; the next poll tries again
        if review.other and review.identity is not None:
            self._ask_about_another_name(loop, tid, task, review.identity, review.other, ctx)
            return True
        decision = merge_decision(
            posture.of(loop).asks, self._approved_tip(loop.id, tid), review.tip
        )
        if decision == "wait":
            return False
        by = MERGED_BY_LOOP if decision == "loop" else MERGED_BY_OWNER
        return await self._reap_merge_done(loop, tid, task, ws, ctx, by=by)

    def _ask_about_another_name(
        self, loop: Loop, tid: str, task, identity: tuple[str, str], other: list[str], ctx
    ) -> None:
        """Pause *loop* for its owner, since task *tid*'s branch holds commits made as someone
        other than *identity*, the one git commits as there, rather than merge them into the
        owner's branch or put them up for merging."""
        from personalclaw.loop import store, worktree

        loop_files.write_question(
            loop.id,
            _other_name_question(task, worktree.branch_name(tid), identity, other),
            asked_by=loop_files.SCHEDULER_QUESTION,
        )
        store.update_status(loop.id, LoopStatus.NEEDS_INPUT)
        ctx.publish(loop.id, "needs_input", {"loop_id": loop.id})

    async def _awaiting_merge(self, loop: Loop, ws: str, ctx) -> list[tuple[str, object]]:
        """The finished tasks of an Attended *loop* whose work waits for its owner to merge it:
        queued, done, no worker turn running, and a branch of their own. Empty for an Unattended
        loop, whose scheduler merges each as it finishes."""
        from personalclaw.loop import tasks_link, worktree
        from personalclaw.loop.manager import task_session_key

        if not posture.of(loop).asks:
            return []
        waiting: list[tuple[str, object]] = []
        for tid in list((loop.kind_config or {}).get("queued_task_ids", []) or []):
            sess = ctx.state._sessions.get(task_session_key(loop.id, tid))
            if sess is not None and getattr(sess, "running", False):
                continue
            task = await self._get_task(tid)
            if task is None or not tasks_link._is_done(task.status):
                continue
            if await asyncio.to_thread(worktree.branch_exists, ws, tid):
                waiting.append((tid, task))
        return waiting

    async def _ask_to_merge(
        self, loop: Loop, waiting: list[tuple[str, object]], ws: str, ctx
    ) -> bool:
        """Put the work waiting in an Attended loop to its owner: the loop pauses with a merge
        review its page shows (each task's branch, its commits and its diff,
        ``GET /api/loops/{id}/merge``), and the bell and the Inbox say it is waiting. Always
        True: the loop paused, or it stopped, paused or went while git read the branches (and is
        asked nothing)."""
        from personalclaw.loop import store, worktree

        def read() -> tuple[str, dict[str, str]]:
            return worktree.merge_target(ws), {
                tid: worktree.branch_tip(ws, tid) for tid, _ in waiting
            }

        into, tips = await asyncio.to_thread(read)
        if self._still_ours(loop) is None:
            return True
        tasks = [
            {
                "task_id": tid,
                "title": str(getattr(task, "title", "") or tid),
                "branch": worktree.branch_name(tid),
                "tip": tips[tid],
            }
            for tid, task in waiting
        ]
        loop_files.write_question(
            loop.id,
            _merge_question(into, [t["title"] for t in tasks]),
            asked_by=loop_files.SCHEDULER_QUESTION,
            merge={"into": into, "tasks": tasks},
        )
        store.update_status(loop.id, LoopStatus.NEEDS_INPUT)
        ctx.publish(loop.id, "needs_input", {"loop_id": loop.id})
        return True

    async def _merged_prerequisites(self, loop: Loop, phase_key: str, ws: str, ready: list) -> list:
        """The ready tasks whose done prerequisites' work is merged into the workspace.

        A task's worktree is cut from the workspace's HEAD. A prerequisite marked done is merged
        only once its worker's turn is over, so a task started in between was cut without that
        work and did it again: one task's work in two workers, and the workspace given the same
        change twice. Such a task waits for the merge (the next poll, as a rule)."""
        from personalclaw.loop import tasks_link, worktree

        done = {
            t.id
            for t in await tasks_link.stage_tasks(loop, phase_key)
            if tasks_link._is_done(t.status)
        }

        def waits(task) -> bool:  # in a worker thread: each is a git process
            return any(
                d.depends_on_task_id in done and worktree.branch_exists(ws, d.depends_on_task_id)
                for d in (task.dependencies or [])
            )

        waiting = await asyncio.to_thread(lambda: [waits(t) for t in ready])
        return [t for t, w in zip(ready, waiting) if not w]

    async def _reap_merge_done(self, loop: Loop, tid: str, task, ws: str, ctx, *, by: str) -> bool:
        """Merge a done task's branch into base, as git is configured to commit there, and note it
        on the loop's page (*by*: who merged it). Clean → unqueue + task_done. A merge that does not
        go in is undone and the task's work stays as it is, on its branch and in its worktree, and
        the loop pauses for its owner: a conflict asks how to resolve it (``loop.conflicts``), any
        other git failure asks her to check the workspace's git state. Both are the scheduler's
        questions, so a Resume tries the merge again. Returns True iff the loop stopped running:
        the merge did NOT integrate (caller stops + awaits the user), or the loop stopped, paused
        or went while git merged."""
        from personalclaw.loop import conflicts, manager, store, worktree

        branch = worktree.branch_name(tid)
        title = str(getattr(task, "title", "") or tid)

        def merge() -> tuple[str, list[str], worktree.MergeResult, str]:
            into = worktree.merge_target(ws)
            commits = worktree.branch_commits(ws, tid)
            result = worktree.merge_worktree(ws, tid, loop.tasks_project_id)
            return into, commits, result, "" if result.ok else worktree.branch_tip(ws, tid)

        # The stage worker stands down first: no cycle of its starts in the tree git merges into.
        stage = ctx.svc.get_by_session(manager.session_key(loop.id))
        if stage is not None and getattr(stage, "active", False):
            self._stood_down.add(loop.id)
            await ctx.svc.update(stage.id, active=False)
        # In a worker thread, so the gateway keeps answering while git merges (~22 git calls), and
        # under the loop's git lock, so an ending's settle waits for the merge.
        async with manager.git_lock(loop.id):
            into, commits, result, tip = await asyncio.to_thread(merge)
        self._drop_approval(loop.id, tid)
        if result.ok:
            store.unqueue_tasks(loop.id, [tid])
            self._landed.add(loop.id)
            if not result.already:
                loop_files.record_merge(
                    loop.id,
                    {
                        "task_id": tid,
                        "title": title,
                        "branch": branch,
                        "into": into,
                        "commits": commits,
                        "head": result.head,
                        "by": by,
                    },
                )
            ctx.publish(
                loop.id,
                "task_done",
                {
                    "loop_id": loop.id,
                    "task_id": tid,
                    "merged": True,
                    # Its change was already on the base: nothing was committed for it.
                    "already_on_base": result.already,
                },
            )
            # What landed is recorded whatever happened meanwhile; a loop that stopped, paused
            # or went while git merged is asked nothing more.
            return self._still_ours(loop) is None
        if self._still_ours(loop) is None:
            return True  # its ending keeps the work on its branch, for its owner
        if result.conflicts:
            conflicts.ask(loop, tid, title, ws, result.conflicts, into=into, tip=tip)
            out = (
                f"Merge conflict in {conflicts.named(result.conflicts)}: the work is kept on "
                f"{branch} until you choose how to resolve it."
            )
        else:
            said = await asyncio.to_thread(worktree.why_not_merged, ws, result)
            loop_files.write_question(
                loop.id,
                f'Task "{title}" finished but its branch {branch} could not be merged (a git '
                "error, not a content conflict), so nothing of it was merged and its work is "
                f"kept as it is. {said + ' ' if said else ''}Check the workspace's git state, "
                "then resume.",
                asked_by=loop_files.SCHEDULER_QUESTION,
            )
            out = "Merge failed (not a content conflict) — check git state, then resume." + (
                f" {said}" if said else ""
            )
        store.update_status(loop.id, LoopStatus.NEEDS_INPUT)
        ctx.publish(
            loop.id,
            "gate_check",
            {"loop_id": loop.id, "ok": False, "label": "merge", "output": out},
        )
        ctx.publish(loop.id, "needs_input", {"loop_id": loop.id})
        return True

    async def _no_stage_done(self, loop: Loop, findings: list[dict], ctx) -> bool:
        """Completion for a code loop with NO stage plan (free-running off its brief):
        ≥1 finding AND every configured verify/test command passes, and then the loop is
        completed here (``ctx.complete``), as the stage path completes it. True iff it was. The
        project-level 'prove it' gate; no judge (no stage criteria to judge against). A command
        the shell denylist refuses proves nothing, so it pauses the loop with the rule instead.
        A command that could not run (:func:`~personalclaw.loop.gates.run_verify_command`'s
        ``None``: refused, timed out, a program not installed) is no pass either: it holds
        completion, and the loop keeps cycling with what the check said. Each command's outcome
        is published as a stage's is (``gate_check``). The commands run where the work is
        (`effective_dir`: the bound workspace, else the loop's own folder a greenfield worker
        builds in), as the stage gate's do."""
        if not findings:
            return False
        from personalclaw.loop.gates import CheckReport, run_verify_command
        from personalclaw.loop.loop import effective_dir

        cfg = loop.kind_config or {}
        ws = effective_dir(loop)
        checked = False
        for label, cmd in (
            ("verify", str(cfg.get("verify_command", "")).strip()),
            ("test", str(cfg.get("test_command", "")).strip()),
        ):
            if refused := gates.refusal(cmd, cwd=ws or ""):
                gates.pause_for_refusal(loop.id, refused, ctx.publish)
                return False
            if not cmd:
                continue
            report = CheckReport()
            ok = await run_verify_command(cmd, ws or None, label=label, report=report)
            if self._still_ours(loop) is None:
                return False  # it stopped, paused or went while the check ran
            said = {
                "loop_id": loop.id,
                "label": label,
                "command": redact_for_display(cmd),
                "ok": ok,
                "output": report.output,
            }
            if ok is None:
                said["skipped"] = report.not_run or "the check could not run"
            ctx.publish(loop.id, "gate_check", said)
            if ok is not True:
                return False  # a failure, or a check that could not run, holds completion
            checked = True
        await ctx.complete(
            loop.id, "its checks passed" if checked else "a finding landed, and it has no check"
        )
        return True

    def cycle_nudge(self, loop: Loop, loop_dir: str) -> str:
        """Ported from the legacy code manager: path-qualified per-cycle trigger.
        brief/status/guidance live in loop_dir, which for a brownfield project is
        NOT the worker's cwd (the bound workspace) — so qualify each path."""
        lines = [
            f"Run the next autonomous cycle for code project {loop.id} "
            f"(project files dir: {loop_dir}). Steps: (1) check {loop_dir}/status.json — "
            f"if not 'running', stop; (2) read {loop_dir}/brief.md; (3) apply a USER STEERING "
            "part of this message, if any (its file is the gateway's: leave it be); (4) do ONE "
            "adaptive step toward the CURRENT stage's objective.",
        ]
        directive = self.stage_directive(loop)
        if directive:
            lines += ["", directive]
        lines += [
            "",
            f"Before you end this turn you MUST write {loop_files.finding_file(loop_dir)} "
            "(next sequential N) — the deliverable of this cycle, not optional. The finding "
            "is {cycle, stage, summary, key_insight, files_touched, evidence}. Keep the "
            "stage's TaskList honest with the task_list/task_update tools as you work "
            "(mark tasks in_progress when you start them, done when complete). Report what "
            "you DID and the EVIDENCE; do NOT self-certify the stage is done — the "
            "supervisor decides that against the stage's exit criteria.",
            "",
            "Actually write the code/files (use your file-write/editor tools); do not just "
            "describe them. Then end the turn.",
        ]
        return "\n".join(lines)


class _CodeWalkthrough:
    """Code-kind planning walkthrough — a DYNAMIC step list (design pass first).
    Wraps the legacy code plan-walkthrough's pure briefs/parsers; projects the
    approved decomposition into the UNIFIED ``plan`` + ``summary``."""

    step_mode = "dynamic"

    def __init__(self) -> None:
        from personalclaw.agents.defaults import CODE_PLANNER_AGENT_NAME

        self.planner_agent = CODE_PLANNER_AGENT_NAME

    def default_steps(self) -> list[dict]:
        return []  # dynamic mode — the design pass authors the steps

    def build_design_brief(
        self, task: str, workspace_dir: str, design_inputs=None, *, out_dir: str
    ) -> str:
        from personalclaw.loop import code_plan_briefs as pw

        return pw.build_design_brief(task, workspace_dir, out_dir=out_dir)

    def parse_steps_sentinel(self, raw: str):
        from personalclaw.loop import code_plan_briefs as pw

        return pw.parse_steps_sentinel(raw)

    def build_step_brief(self, task, step, *, approved, workspace_dir, out_dir):
        from personalclaw.loop import code_plan_briefs as pw

        return pw.build_step_brief(
            task, step, approved=approved, workspace_dir=workspace_dir, out_dir=out_dir
        )

    def parse_artifact_sentinel(self, raw: str):
        from personalclaw.loop import code_plan_briefs as pw

        return pw.parse_artifact_sentinel(raw)

    def project_to_spec(self, session) -> dict:
        """Project the approved `decomposition` artifact into the unified ``plan``
        (phase rows) + a summary from the problem_framing step. Falls back to a
        generic implement→verify ladder if the walkthrough produced no decomposition,
        so the user always lands on a launchable Plan Review."""
        from personalclaw.loop import code_plan_briefs as pw

        decomp = next((s for s in reversed(session.steps) if s.kind == "decomposition"), None)
        stage_plan = pw.decomposition_to_stage_plan(decomp.artifact) if decomp else []
        if not stage_plan:
            from personalclaw.loop.code_classify import _fallback_classification

            stage_plan = _fallback_classification().stage_plan
            logger.info(
                "code walkthrough: no decomposition for %s — using fallback ladder",
                session.project_id,
            )
        spec: dict = {"plan": stage_plan}
        for s in session.steps:
            md = str((s.artifact or {}).get("markdown", "")).strip()
            if s.kind == "problem_framing" and md:
                spec["summary"] = md.splitlines()[0].strip()[:300]
                break
        # Lift the planner-authored CI/test commands out of the approved test_strategy
        # into kind_config so the SDLC stage gate has a DETERMINISTIC check (run the
        # build chain + the test/coverage runner) instead of resting entirely on the
        # LLM judge. Without this a verification stage — whose exit criteria ARE
        # test-execution claims a conservative judge won't take on transcript alone —
        # can never advance even when real CI is green (observed: fully-tested engine
        # stage stuck for cycles). Only set when the planner actually authored commands.
        ts = next((s for s in reversed(session.steps) if s.kind == "test_strategy"), None)
        if ts is not None:
            verify_command, test_command = pw.gate_commands_from_test_strategy(ts.artifact or {})
            if verify_command or test_command:
                # MERGE into the existing kind_config (update_spec replaces the column
                # wholesale, so a bare {verify,test} dict would clobber entry_stage/
                # project_kind/queued_task_ids set at create). session.project_id == loop id.
                from personalclaw.loop import store

                existing = dict(
                    (
                        store.get(session.project_id) or Loop(id="", name="", kind="code", task="")
                    ).kind_config
                    or {}
                )
                existing["verify_command"] = verify_command
                existing["test_command"] = test_command
                spec["kind_config"] = existing
        return spec


register(CodeKind())
