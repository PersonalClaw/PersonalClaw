"""Canonical task entity — the unified model across all task providers. A task carries a typed
DAG of dependencies (``dependencies``: prerequisite edges with a :class:`DependencyType`), an
exit-criteria checklist, an action plan, phased notes, and an agent-instructions template.
Status propagates along the DAG via the reconciliation service (see ``reconcile.py``):
finishing every prerequisite auto-unblocks a dependent; a manual block is never auto-cleared.
Hierarchy: a task belongs to a TaskList, which belongs to a Project (Project → TaskList →
Task). ``task_list_id`` is the structural link; ``project`` is a denormalized project-id label
kept for fast grouping/filtering.
"""

import enum
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from personalclaw.safety_flags import strict_bool, yes_or_no
from personalclaw.validation import decode_json_text


def _now_iso() -> str:
    """The same spelling `native.py` stamps `created_at`/`updated_at` with, so a note's time
    is comparable to its task's and parses in the frontend's `relTime` identically.
    """
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class TaskStatus(enum.Enum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    DONE = "done"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"
    #: A branch the run declined, or work a rewind made unnecessary.
    #: ONE new member, not a status explosion: the WHY of a block lives in
    #: `Task.blocked_kind`, and per-surface display labels are configuration. Measured
    #: before adding it: `from_dict` coerced an unknown status to OPEN, so a skipped task
    #: read back as work still to do — silently, on the board the user plans from.
    SKIPPED = "skipped"


# A task in a terminal state satisfies any dependency that points at it.
TERMINAL_STATUSES = (TaskStatus.DONE, TaskStatus.CANCELLED)

#: Statuses a task can be STARTED from — the answer to "offer me the next thing to do".
#:
#: A different question from `TERMINAL_STATUSES`, whose comment above scopes it precisely: that set
#: answers *does this satisfy a dependency pointing at it*. `reconcile.ready_task_ids` had only the
#: one set, so it read "not terminal" as "startable" and offered BLOCKED and SKIPPED tasks as work
#: (issue 467) — a task the user deliberately blocked, and a branch the run declined, handed back by
#: the one projection every work-selection surface reads.
#:
#: An ALLOWLIST rather than a denylist, and the reason is recorded right above: `SKIPPED` exists
#: because `from_dict` used to coerce an unknown status to OPEN, so skipped work "read back as work
#: still to do — silently, on the board the user plans from". A denylist repeats that default. With
#: an allowlist a status nobody has classified yet is simply not offered, which is the failure a
#: planning surface can survive.
STARTABLE_STATUSES = (TaskStatus.OPEN, TaskStatus.IN_PROGRESS)

#: Statuses that are neither startable nor dependency-satisfying: work is parked, not finished.
#:
#: Named so the three sets PARTITION `TaskStatus` and a test can prove it — which is what forces a
#: decision when a status is added, instead of it defaulting into whichever set was written as a
#: denylist. Deliberately NOT folded into `TERMINAL_STATUSES`: whether a SKIPPED prerequisite should
#: satisfy its dependents is a real product question (a declined branch may or may not release the
#: work behind it) and answering it here would change dependency behaviour under cover of a
#: startability fix.
HELD_STATUSES = (TaskStatus.BLOCKED, TaskStatus.SKIPPED)


class TaskPriority(str, enum.Enum):
    CRITICAL = "critical"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    TRIVIAL = "trivial"

    @classmethod
    def normalize(cls, value: Any) -> "TaskPriority":
        """Coerce free input to a known rung; unknown → MEDIUM."""
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            return cls.MEDIUM


class DependencyType(str, enum.Enum):
    BLOCKS = "BLOCKS"  # prerequisite must finish before this task can start
    REQUIRED_FOR = "REQUIRED_FOR"  # softer link: informational, does not gate status


@dataclass
class TaskDependency:
    """A prerequisite edge: this task depends on ``depends_on_task_id``."""

    depends_on_task_id: str
    dependency_type: DependencyType = DependencyType.BLOCKS

    def to_dict(self) -> dict[str, Any]:
        return {
            "depends_on_task_id": self.depends_on_task_id,
            "dependency_type": self.dependency_type.value,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TaskDependency":
        raw_type = d.get("dependency_type", DependencyType.BLOCKS.value)
        try:
            dtype = DependencyType(raw_type)
        except ValueError:
            dtype = DependencyType.BLOCKS
        return cls(depends_on_task_id=str(d.get("depends_on_task_id", "")), dependency_type=dtype)


class ExitCriteriaStatus(str, enum.Enum):
    INCOMPLETE = "incomplete"
    COMPLETE = "complete"


class UnfinishedExitCriteria(ValueError):
    """A task cannot be marked done while an exit criterion is unmet; the refusal names each one.

    A ``ValueError``, so every door that answers a refused write with a 400 still does. Typed, so
    the agent's ``task_update`` can tell this refusal from the others: the remedy it hands the
    model, to complete the criteria first, is true of this refusal alone.
    """

    def __init__(self, unfinished: list[str]) -> None:
        self.unfinished = unfinished
        super().__init__("cannot complete: unfinished exit criteria — " + ", ".join(unfinished))


def normalize_exit_criterion(item: Any) -> dict:
    """Canonical exit criterion: ``{description, status, comment}``. Accepts a plain string, the
    legacy ``{description, met: bool}`` shape, or the canonical shape. ``met`` is emitted
    (derived from ``status``) so older readers keep working.

    ``met`` is met only on a yes (:func:`~personalclaw.safety_flags.yes_or_no`). A model sends it
    as text as often as not, and read with ``bool()`` a criterion sent as ``"met": "false"`` was
    met, so its task closed before the work was done; a no, a blank and an unrecognised value
    are all unmet.
    """
    if isinstance(item, str):
        desc, status, comment = item, ExitCriteriaStatus.INCOMPLETE.value, ""
    elif isinstance(item, dict):
        desc = str(item.get("description") or item.get("criteria") or "")
        if "status" in item:
            raw = str(item["status"]).strip().lower()
            status = (
                ExitCriteriaStatus.COMPLETE.value
                if raw in ("complete", "completed", "done", "true", "met")
                else ExitCriteriaStatus.INCOMPLETE.value
            )
        else:
            status = (
                ExitCriteriaStatus.COMPLETE.value
                if yes_or_no(item.get("met")) is True
                else ExitCriteriaStatus.INCOMPLETE.value
            )
        comment = str(item.get("comment") or "")
    else:
        desc, status, comment = "", ExitCriteriaStatus.INCOMPLETE.value, ""
    return {
        "description": desc,
        "status": status,
        "comment": comment,
        "met": status == ExitCriteriaStatus.COMPLETE.value,
    }


def normalize_action_plan_item(item: Any, index: int) -> dict:
    """Canonical action-plan item: ``{sequence, content, completed}``. Accepts a plain string,
    the legacy ``{description, completed}`` shape, or the canonical ``{sequence, content}``
    shape. ``description`` is emitted as an alias of ``content`` for older readers. A step is
    finished only on a yes, read as an exit criterion's ``met`` is.
    """
    if isinstance(item, str):
        content, completed = item, False
    elif isinstance(item, dict):
        content = str(item.get("content") or item.get("description") or "")
        completed = yes_or_no(item.get("completed")) is True
    else:
        content, completed = "", False
    seq = item.get("sequence", index) if isinstance(item, dict) else index
    try:
        seq = int(seq)
    except (TypeError, ValueError):
        seq = index
    return {"sequence": seq, "content": content, "description": content, "completed": completed}


def decode_list_text(value: Any) -> Any:
    """``value``, or the list it carries when it is the JSON TEXT of one, read by the one decoder
    of JSON sent as text (:func:`personalclaw.validation.decode_json_text`).

    A model sometimes sends an array argument serialized as a string: ``exit_criteria`` as
    ``'[{"description": "tests pass", "met": true}]'`` where the tool's schema declares the array
    itself. Wrapped as one item, that string became ONE criterion whose description was its own
    JSON, which no update could meet, so the task could never close. Read as the list it carries,
    each element is then taken exactly as an element of a real list is.

    Only a list is taken. Any other string (a sentence, the text of a JSON object or scalar, a
    malformed fragment) comes back unchanged, and each field's coercer keeps it as the one item it
    always was. Each list a task field holds is read through here, and so is each list argument of
    the task and project-run tools.
    """
    decoded = decode_json_text(value)
    return decoded if isinstance(decoded, list) else value


def text_list(value: Any) -> list[str]:
    """A list of text as a caller sent it, salvaging rather than refusing: the text of a JSON list
    is that list, a lone value is one item, and an element that is not text, or is blank, is
    dropped. For a tool argument that is not a stored task field: a search filter, a run's goals."""
    return [item for item in _as_text_list(value, strict=False) if item.strip()]


def _as_item_list(value: Any) -> list:
    """Coerce exit_criteria / action_plan input to a LIST before per-item normalize. A bare
    scalar (a single criterion/step passed as a string or dict — a plausible caller/LLM
    mistake, e.g. exit_criteria="tests pass" instead of ["tests pass"]) must be wrapped:
    iterating a bare string would treat its CHARACTERS as separate items, fabricating ~N
    single-char criteria that can never be 'met' → the task is permanently un-completable.
    The text of a JSON list is that list (`decode_list_text`). None/non-iterable → empty.
    """
    value = decode_list_text(value)
    if value is None:
        return []
    if isinstance(value, (str, dict)):
        return [value]
    if isinstance(value, list):
        return value
    try:
        return list(value)
    except TypeError:
        return []


def normalize_note(item: Any, *, stamp: bool = False) -> dict:
    """Canonical note: ``{content, timestamp}`` (carries any legacy ``phase``/ ``created_at``
    through for back-compat readers).

    ``stamp=True`` dates a note that arrives WITHOUT the ``timestamp`` key — see `_as_note_list`
    for why only a write may pass it. A present key always wins, including ``timestamp: ""`` on
    a legacy note, so re-sending an existing note (the create/edit form sends the whole lane back)
    never re-dates it.
    """
    if isinstance(item, str):
        return {"content": item, "timestamp": _now_iso() if stamp else ""}
    if isinstance(item, dict):
        timestamp_present = "timestamp" in item
        existing = str(
            (item.get("timestamp") if timestamp_present else item.get("created_at")) or ""
        )
        out = {
            "content": str(item.get("content") or ""),
            "timestamp": existing or (_now_iso() if stamp and not timestamp_present else ""),
        }
        if item.get("phase"):
            out["phase"] = item["phase"]
        return out
    return {"content": "", "timestamp": _now_iso() if stamp else ""}


@dataclass
class WorkflowTaskBinding:
    """What ties a Task to the run that owns it. `managed` is the load-bearing
    flag, and it has three real configurations rather than two: * `managed=True` — the engine
    drives the status. A user write is rejected at the façade. * `managed=False` WITH a
    binding — a task the workflow PRODUCED as output. Provenance is recorded so the board can
    show where it came from, but nobody tracks its completion. * no binding at all — a
    standalone task the user owns entirely. Collapsing the middle case into "unmanaged" would
    lose the provenance; collapsing it into "managed" would make the engine responsible for
    work it only suggested.
    """

    run_id: str
    node_id: str
    node_path: str = ""
    managed: bool = True
    #: Dedup key. Per-file JSON storage means idempotency is dedup-by-lookup, not a
    #: transaction — so a resume or rewind that re-materializes has to recognize its own
    #: earlier work by content, not by hoping the write is atomic.
    fingerprint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "node_id": self.node_id,
            "node_path": self.node_path,
            "managed": self.managed,
            "fingerprint": self.fingerprint,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "WorkflowTaskBinding":
        d = d or {}
        return cls(
            run_id=str(d.get("run_id", "") or ""),
            node_id=str(d.get("node_id", "") or ""),
            node_path=str(d.get("node_path", "") or ""),
            # Defaults to True to match the dataclass, but an EXPLICIT false is honored. A
            # produced task whose flag was dropped on read would become engine-managed and
            # have its status overwritten by a run that never tracked it.
            managed=bool(d.get("managed", True)),
            fingerprint=str(d.get("fingerprint", "") or ""),
        )


@dataclass
class Task:
    id: str
    title: str
    status: "TaskStatus" = TaskStatus.OPEN
    description: str = ""
    provider: str = ""
    project: str = ""  # denormalized project-id label (grouping/filter)
    task_list_id: str = ""  # structural parent (Project → TaskList → Task)
    dependencies: list[TaskDependency] = field(default_factory=list)
    # WHO created this task, as an attribution handle.
    # Additive with an empty default: pre-existing task JSON has no such key and
    # reads back as "" — no attribution, i.e. today's behavior. Distinct from
    # `assignee`, which is who should DO it.
    author: str = ""
    # WHICH HARNESS minted this record, as an origin-attribution handle.
    # A locally-minted task is stamped with this
    # home's `durability` `machine_id` at CREATE; a record served by a shared/
    # multi-tenant provider carries the origin of the harness that minted it.
    # Additive with an empty default: a task written before this field existed —
    # or by a provider that does not attribute origin — reads back as "", which
    # means "this harness's" (single-home behavior, unchanged). Distinct from
    # `author` (WHO) and from the id (WHICH record): it is a sidecar, never an id
    # format change, so two harnesses' stores merge attributably even when a
    # `t-<hex8>` id collides by chance.
    origin_harness: str = ""
    assignee: str = ""
    priority: TaskPriority = TaskPriority.MEDIUM
    labels: list[str] = field(default_factory=list)
    due: str = ""
    #: Whether this task's due date is announced (`tasks/due_notices.py`). On by default: a
    #: due date is a promise, and a reminder is how it is kept. `False` is the per-task opt-out —
    #: a date that is a soft target rather than a deadline.
    due_reminder: bool = True
    order: float = 0.0  # intra-column ordering for kanban reorder
    # Rich planning fields
    exit_criteria: list[dict] = field(default_factory=list)  # [{description, status, comment}]
    action_plan: list[dict] = field(default_factory=list)  # [{sequence, content, completed}]
    notes: list[dict] = field(default_factory=list)  # general notes [{content, timestamp}]
    research_notes: list[dict] = field(default_factory=list)  # research-phase notes
    execution_notes: list[dict] = field(default_factory=list)  # execution-phase notes
    agent_instructions_template: str = ""
    # Dependency-driven status bookkeeping
    blocked_reason_kind: str = ""  # "" | "auto" | "manual"
    # ── workflow projection ──
    #: The run/node this task projects, when any. `None` = standalone.
    workflow_binding: "WorkflowTaskBinding | None" = None
    #: WHY a blocked task is blocked, as a field rather than a status explosion. An unknown
    #: kind degrades to a plain `blocked` badge on every surface.
    blocked_kind: str = ""  # "" | needs_input | capability | transient | dependency
    #: A short human line about current state — what the node is doing right now.
    preview: str = ""
    #: The criterion the ENGINE runs to decide done. Copied from the node's verify clause at
    #: materialization, so a later spec edit cannot retroactively change what a finished task
    #: was judged against.
    done_criterion: str = ""
    #: What established completion. A done task with no evidence is a claim.
    evidence: list[dict] = field(default_factory=list)
    #: Per-attempt records for a retried node.
    attempts: list[dict] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    url: str = ""

    def __post_init__(self) -> None:
        # Coerce the list-valued planning fields to actual lists at the Task boundary,
        # so a bare scalar passed by a caller/LLM (exit_criteria="tests pass" instead
        # of ["tests pass"]) can't be iterated CHARACTER-by-character downstream —
        # which would fabricate single-char criteria/steps and (for exit_criteria)
        # permanently block completion. One chokepoint guards every iteration site.
        self.exit_criteria = _as_item_list(self.exit_criteria)
        self.action_plan = _as_item_list(self.action_plan)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        d["priority"] = self.priority.value
        d["dependencies"] = [dep.to_dict() for dep in self.dependencies]
        # The binding's OWN serializer, not `asdict`'s nested walk: one place decides its wire
        # shape, so adding a field there cannot silently skip this path.
        d["workflow_binding"] = (
            self.workflow_binding.to_dict() if self.workflow_binding is not None else None
        )
        d["exit_criteria"] = [normalize_exit_criterion(e) for e in self.exit_criteria]
        d["action_plan"] = [
            normalize_action_plan_item(a, i) for i, a in enumerate(self.action_plan)
        ]
        d["notes"] = [normalize_note(n) for n in self.notes]
        d["research_notes"] = [normalize_note(n) for n in self.research_notes]
        d["execution_notes"] = [normalize_note(n) for n in self.execution_notes]
        # block_reason is derived per-read by the reconcile service (needs the
        # full task set); callers that want it call attach_block_reason().
        return d

    def belongs_to(self, username: str) -> bool:
        """Whether this task is ``username``'s work. Assignee decides
        when there is one; an UNASSIGNED task falls back to its author, because "I wrote it
        and nobody picked it up" is still my work. With no username configured every task
        belongs to the owner — a single-user install must behave exactly as it does today, and
        that is also the honest answer: with no identity there is nobody else for a task to
        belong to.

        A task a workflow run manages for one of its own steps, and nobody is assigned, is
        nobody's work: its run does it and keeps its status (`workflows.materialize.managed`).
        Counted as the owner's, a run's step read on Home and in her Tasks as work she had to do.
        """
        owner = (username or "").strip().lower()
        assignee = (self.assignee or "").strip().lower()
        binding = self.workflow_binding
        if not assignee and binding is not None and binding.managed:
            return False
        if not owner:
            return True
        if assignee:
            return assignee == owner
        author = (self.author or "").strip().lower()
        # Unattributed-and-unassigned tasks are the owner's: they predate
        # attribution, so treating them as foreign would empty the counters.
        return not author or author == owner

    def can_mark_complete(self) -> bool:
        """A task may be completed only when every exit criterion is complete (a task with no
        exit criteria is freely completable).
        """
        return all(
            normalize_exit_criterion(e)["status"] == ExitCriteriaStatus.COMPLETE.value
            for e in self.exit_criteria
        )

    def incomplete_exit_criteria(self) -> list[str]:
        """Descriptions of the exit criteria not yet complete (for error messages)."""
        return [
            n["description"]
            for n in (normalize_exit_criterion(e) for e in self.exit_criteria)
            if n["status"] != ExitCriteriaStatus.COMPLETE.value
        ]

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Task":
        """Read a persisted task. NEVER raises on a field it cannot use.

        Every field goes through `coerce_task_field(..., strict=False)` — the same table the write
        path uses, in salvage mode. That is what makes this method's tolerance a rule rather than a
        per-field accident: `order` used to be coerced with a bare `float()`, which RAISED on a
        value an unguarded `PUT` had already stored, so the task answered 404 on every read while
        its file sat on disk holding its id (#387). A record with one unusable field now loads with
        that field defaulted — visible, editable, deletable — which is also how a home poisoned
        before this fix recovers without a migration.
        """
        from_field = coerce_task_field

        # Typed dependencies, migrating any legacy flat `depends_on` list on read. `depends_on` is a
        # legacy KEY rather than a field, so it is resolved here and not in the coercion table.
        deps_raw = d.get("dependencies") or d.get("depends_on")

        return cls(
            id=from_field("id", d.get("id"), strict=False),
            title=from_field("title", d.get("title"), strict=False),
            status=from_field("status", d.get("status", "open"), strict=False),
            description=from_field("description", d.get("description"), strict=False),
            provider=from_field("provider", d.get("provider"), strict=False),
            project=from_field("project", d.get("project"), strict=False),
            task_list_id=from_field("task_list_id", d.get("task_list_id"), strict=False),
            dependencies=from_field("dependencies", deps_raw, strict=False),
            author=from_field("author", d.get("author"), strict=False),  # absent pre-attribution
            # absent pre-attribution OR from a provider that does not attribute origin → "".
            origin_harness=from_field("origin_harness", d.get("origin_harness"), strict=False),
            assignee=from_field("assignee", d.get("assignee"), strict=False),
            priority=from_field("priority", d.get("priority", "medium"), strict=False),
            labels=from_field("labels", d.get("labels"), strict=False),
            due=from_field("due", d.get("due"), strict=False),
            # Absent on every task written, and on a provider's task that has no such
            # setting: both read as ON, which is the default a new task gets.
            due_reminder=from_field("due_reminder", d.get("due_reminder", True), strict=False),
            order=from_field("order", d.get("order"), strict=False),
            # `asdict` put the binding in `to_dict` while `from_dict` dropped it, so a
            # materialized task read back as STANDALONE — losing engine ownership after one
            # reload, which is exactly the state where a user's manual write would be accepted.
            # `asdict` put the binding in `to_dict` while `from_dict` dropped it, so a
            # materialized task read back as STANDALONE — losing engine ownership after one
            # reload, which is exactly the state where a user's manual write would be accepted.
            workflow_binding=from_field(
                "workflow_binding", d.get("workflow_binding"), strict=False
            ),
            blocked_kind=from_field("blocked_kind", d.get("blocked_kind"), strict=False),
            preview=from_field("preview", d.get("preview"), strict=False),
            done_criterion=from_field("done_criterion", d.get("done_criterion"), strict=False),
            evidence=from_field("evidence", d.get("evidence"), strict=False),
            attempts=from_field("attempts", d.get("attempts"), strict=False),
            exit_criteria=from_field("exit_criteria", d.get("exit_criteria"), strict=False),
            action_plan=from_field("action_plan", d.get("action_plan"), strict=False),
            notes=from_field("notes", d.get("notes"), strict=False),
            research_notes=from_field("research_notes", d.get("research_notes"), strict=False),
            execution_notes=from_field("execution_notes", d.get("execution_notes"), strict=False),
            agent_instructions_template=from_field(
                "agent_instructions_template", d.get("agent_instructions_template"), strict=False
            ),
            blocked_reason_kind=from_field(
                "blocked_reason_kind", d.get("blocked_reason_kind"), strict=False
            ),
            created_at=from_field("created_at", d.get("created_at"), strict=False),
            updated_at=from_field("updated_at", d.get("updated_at"), strict=False),
            url=from_field("url", d.get("url"), strict=False),
        )

    def prerequisite_ids(self) -> list[str]:
        """Ids this task depends on via a BLOCKS edge (the status-gating set)."""
        return [
            dep.depends_on_task_id
            for dep in self.dependencies
            if dep.dependency_type == DependencyType.BLOCKS and dep.depends_on_task_id
        ]


#: The two task fields a revision leaves out, because they move without anyone editing the task:
#: ``updated_at`` is restamped by EVERY write, one that changes nothing included, and ``project``
#: is re-derived from the task list on every read (a project rename moves it; no write sets it).
#: Covering either would refuse a save for a difference the user could never see.
_UNREVISIONED_TASK_FIELDS: frozenset[str] = frozenset({"updated_at", "project"})


def task_document(task: Task) -> dict[str, Any]:
    """The task as a whole-form save replaces it: its wire dict minus the fields no edit makes.

    What :func:`task_revision` digests and what the store compares a write's base against, so
    the value a read hands out and the value a write is checked against are built one way.
    """
    return {k: v for k, v in task.to_dict().items() if k not in _UNREVISIONED_TASK_FIELDS}


def task_revision(task: Task) -> str:
    """The revision every read of *task* reports, and a whole-form save names in ``If-Match``
    (``personalclaw/stale_write.py``)."""
    from personalclaw.stale_write import revision_of

    return revision_of(task_document(task))


@dataclass
class TaskComment:
    id: str
    task_id: str
    author: str
    body: str
    created_at: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ── Hierarchy: Project → TaskList → Task ──

# The two protected, always-present BUILT-IN projects (seeded on first access,
# never deletable). ``Personal`` is the catch-all for work created without a
# chosen project; ``Repeatable`` hosts resettable lists. "Built-in" is the wire
# and UI vocabulary too (``is_builtin``, the Built-in badge) — there is no
# single-"default" pointer among projects, so nothing here is named default.
#: The catch-all project for work created without a chosen one.
PERSONAL_PROJECT = "Personal"
#: The project whose task lists can be RESET and run again. Its name is its functional key
#: (task routing resolves ``repeatable`` to it, ``ensure_defaults`` re-seeds it by name, and
#: the reset gate matches it), which is exactly why ``update_project`` refuses to rename a
#: built-in. Named once so a third copy of the literal cannot drift from the other two.
REPEATABLE_PROJECT = "Repeatable"
BUILTIN_PROJECTS = (PERSONAL_PROJECT, REPEATABLE_PROJECT)


# ── The ONE coercion table for a task field ──────────────────────────────────
#
# **Why this exists.** A task field was coerced in some places and not others, in BOTH the read
# and the write path, and the inconsistency was the bug rather than any single missing check.
# `from_dict` coerced `order` with `float()` and `preview` with `str()`, but took `title`,
# `description` and `labels` verbatim. `update_task` had typed branches for `status`,
# `dependencies` and `priority`, and for everything else a catch-all
# `setattr(task, key, val)` with no check at all. Measured consequences, each its own report:
#
#   * `PUT {"order": "abc"}` → 200, then `float("abc")` raised on every read, so the task
#     answered 404 everywhere while its file stayed on disk (#387).
#   * `labels: "not-an-array"` persisted as a bare string through BOTH create and update, and
#     `labels.slice(...).map` took the whole Tasks page into an error boundary (#386).
#   * `PUT {"description": 12345}` → `(12345).lower()` in the search scorer, so
#     `POST /api/tasks/search` answered 500 for EVERY query, not only ones that would match
#     the poisoned task (#388).
#   * `PUT {"exit_criteria": "via put"}` iterated the string CHARACTER BY CHARACTER, fabricating
#     one criterion per letter — each un-meetable, so the task became permanently
#     un-completable. `__post_init__` guards exactly this, and only at construction (#818).
#   * a model's `task_update` sent `exit_criteria` as the TEXT of its JSON list; wrapped as one
#     item it became one criterion whose description was that JSON, so no later update could
#     meet it and the task never closed. Every list coercer reads that text as the list
#     (`decode_list_text`).
#   * a model's `task_update` sent a criterion as `"met": "false"`; read with `bool()` it was met,
#     and the task closed before its work was done. `met`, and a step's `completed`, are read as
#     the word they spell (`safety_flags.yes_or_no`). An element that was neither text nor an
#     object became an EMPTY criterion no update could meet; a write now refuses it.
#
# So the coercion is a TABLE, exhaustive over `Task`'s fields, and both paths go through it.
# `tests/test_task_field_coercion.py` asserts the exhaustiveness, which is what makes this
# extensible: a field added to `Task` without a coercer reds rather than becoming the next
# field nobody coerced.
#
# **Read salvages, write refuses.** The same function serves both, because two functions would
# drift — but the two paths want opposite things from a value they cannot use:
#
#   * a WRITE must refuse it (`strict=True` → `ValueError` → the handler's 400). Accepting junk
#     is what created every case above.
#   * a READ must salvage it (`strict=False` → the field's default). "A broken row never
#     disappears" is this store's stated rule, and a record that 404s is worse than one with a
#     defaulted field: you cannot fix, or even see, what the API says is absent. This is also
#     what recovers a task ALREADY poisoned by the bug, with no migration — the `order: "abc"`
#     record loads with `order: 0.0` and is editable and deletable again.


def _as_text(value: Any, *, strict: bool) -> str:
    """A scalar becomes its text; a CONTAINER is refused.

    `str({"a": 1})` is `"{'a': 1}"` — technically a string and never what anyone meant, and it is
    what put an object where the frontend expected a label (React error #31). A number, though, is
    a plausible slip with an obvious reading: `description=12345` means `"12345"`.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    if strict:
        raise ValueError(f"expected text, got {type(value).__name__}")
    return ""


def _as_flag(value: Any, *, strict: bool) -> bool:
    """A real boolean, or a refusal — never a truthy string.

    `bool("false")` is True, so coercing with `bool()` would turn a caller's `"false"` into ON. A
    READ that meets a non-boolean salvages to ON: the one flag this serves is a reminder opt-out,
    and an unreadable opt-out is not evidence that the owner opted out. A stored "false" is not
    unreadable, though: it is the opt-out, written as text, and it reads as the word it spells.
    """
    if isinstance(value, bool):
        return value
    if value is None:
        return True
    if strict:
        raise ValueError(f"expected true or false, got {type(value).__name__}")
    return yes_or_no(value) is not False


def _as_number(value: Any, *, strict: bool) -> float:
    """A number, or a refusal. Never a silently-stored string.

    This is `order`, and it is the field that proved the point: an unparseable value written by a
    200 made every later read raise inside a bare `except`, so the task was simultaneously absent
    (404) and present (on disk, holding its id).
    """
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):  # bool is an int subclass; `order: true` is not an ordering
        if strict:
            raise ValueError("expected a number, got a boolean")
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        if strict:
            raise ValueError(f"expected a number, got {value!r}") from None
        return 0.0


def _as_text_list(value: Any, *, strict: bool) -> list[str]:
    """A list of text. A bare scalar is WRAPPED, never iterated.

    Wrapping matches `_as_item_list`'s rule for the planning fields and for the same reason: a
    caller passing one label as a string means one label, and iterating it would produce one entry
    per character. The text of a JSON list is that list (`decode_list_text`). Elements are coerced
    individually, so `[{"a": 1}, 42]` cannot reach a renderer that expects strings.
    """
    value = decode_list_text(value)
    if value is None:
        return []
    if isinstance(value, (str, int, float, bool)):
        return [_as_text(value, strict=strict)]
    if isinstance(value, dict):
        if strict:
            raise ValueError("expected a list of text, got an object")
        return []
    try:
        items = list(value)
    except TypeError:
        if strict:
            raise ValueError(f"expected a list of text, got {type(value).__name__}")
        return []
    return [_as_text(v, strict=strict) for v in items]


def _json_kind(value: Any) -> str:
    """What a refusal calls a value a caller sent: its JSON kind, never its contents."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, (list, tuple)):
        return "a list"
    return f"a {type(value).__name__}"


def _as_dict_list(
    normalizer: Any, *, field: str, noun: str, text_key: str, indexed: bool = False
) -> Any:
    """Build a coercer for a checklist field from its existing per-item normalizer.

    Deliberately reuses `normalize_exit_criterion` / `normalize_action_plan_item` rather than
    restating their shapes: those ARE the canonical forms, they already accept the legacy
    spellings, and a second opinion here would let the read and the write disagree about what a
    criterion is. Notes get `_as_note_list` instead — same reuse of `normalize_note`, but they
    need `strict` forwarded so only a write dates them.

    An element is text, or an object with its text under `text_key`. Anything else (a number, a
    boolean, null, a list) is no item at all, and the normalizer made an EMPTY one of it: an empty
    criterion has no words to show and no update can meet it, so its task could never close. A
    write refuses such an element, saying where it is and what to send instead; a read drops it.
    A lone value of that kind sent as the whole field is refused the same way, because read as no
    items, `exit_criteria: true` on an update wiped the checklist and the task closed unmet.
    """
    advice = f"send each {noun} as text, or as an object with its text in {text_key!r}"

    def _coerce(value: Any, *, strict: bool) -> list[dict]:
        if isinstance(value, (bool, int, float)):
            if strict:
                raise ValueError(f"{field} is {_json_kind(value)}, not a list: {advice}")
            return []
        items: list = []
        for at, item in enumerate(_as_item_list(value), 1):
            if isinstance(item, (str, dict)):
                items.append(item)
            elif strict:
                raise ValueError(f"{field} item {at} is {_json_kind(item)}: {advice}")
        if indexed:
            return [normalizer(item, i) for i, item in enumerate(items)]
        return [normalizer(item) for item in items]

    return _coerce


def _as_note_list(value: Any, *, strict: bool) -> list[dict]:
    """A note lane, dated on WRITE only.

    Notes are an append-only log whose whole point is recency, and the detail panel renders a
    relative time per note — but nothing ever supplied one, so the field was always ``""`` and
    that render was permanently dead (#383).

    `strict` IS the write/read discriminator this table already carries (`coerce_task_field`), and
    the stamp must ride it rather than live in `normalize_note` unconditionally: `to_dict` and
    `from_dict` normalize on EVERY read, so an unconditional stamp would mint a fresh "now" each
    time a response is serialized — two reads of one task would disagree — and would date a
    legacy undated note with the moment it was first read, which is a fabrication. A note written
    before this landed therefore stays undated (honest: we do not know when it was added) and the
    frontend's existing `(n.timestamp || n.created_at) &&` guard keeps hiding it.
    """
    return [normalize_note(item, stamp=strict) for item in _as_item_list(value)]


def _as_open_dict_list(value: Any, *, strict: bool) -> list[dict]:
    """A list of dicts whose SHAPE this module does not own.

    `evidence` and `attempts` carry whatever the engine records — `{"kind": "gate", "node": …}`
    for a gate, a per-attempt record for a retry — so they get the list-ification every planning
    field gets and nothing more. Normalizing them the way notes are normalized DESTROYS the record:
    the first draft of this table routed them through `normalize_note` and
    `test_the_ENGINE_completion_path_persists_evidence` caught it, rewriting
    `{"kind": "gate", "node": "check"}` to `{"content": "", "timestamp": ""}`.

    Which is the general point: a coercion table is only safe where the shape is actually known.
    """
    items = _as_item_list(value)
    out: list[dict] = []
    for item in items:
        if isinstance(item, dict):
            out.append(item)
        elif strict:
            raise ValueError(f"expected a list of objects, got {type(item).__name__}")
    return out


def _as_dependencies(value: Any, *, strict: bool) -> list["TaskDependency"]:
    """Typed prerequisite edges, for create and update alike. The text of a JSON list is that list
    (`decode_list_text`); a lone id, edge dict or edge is wrapped, never iterated (a string's
    characters would be prerequisites on tasks that do not exist, blocking it forever)."""
    value = decode_list_text(value)
    if value is None:
        return []
    if isinstance(value, (str, dict, TaskDependency)):
        value = [value]
    out: list[TaskDependency] = []
    try:
        items = list(value)
    except TypeError:
        if strict:
            raise ValueError("expected a list of dependencies")
        return []
    for item in items:
        if isinstance(item, TaskDependency):
            out.append(item)
        elif isinstance(item, dict):
            out.append(TaskDependency.from_dict(item))
        elif isinstance(item, str) and item.strip():
            # The legacy flat `depends_on` spelling: a bare id means a BLOCKS edge.
            out.append(
                TaskDependency(
                    depends_on_task_id=item.strip(), dependency_type=DependencyType.BLOCKS
                )
            )
        elif strict:
            raise ValueError(f"not a dependency: {item!r}")
    return out


def _as_status(value: Any, *, strict: bool) -> "TaskStatus":
    if isinstance(value, TaskStatus):
        return value
    try:
        return TaskStatus(value)
    except ValueError:
        if strict:
            raise ValueError(
                f"invalid status {value!r} — use one of: " + ", ".join(s.value for s in TaskStatus)
            ) from None
        return TaskStatus.OPEN


def _as_priority(value: Any, *, strict: bool) -> "TaskPriority":
    return value if isinstance(value, TaskPriority) else TaskPriority.normalize(value)


def _as_binding(value: Any, *, strict: bool) -> "WorkflowTaskBinding | None":
    if value is None:
        return None
    if isinstance(value, WorkflowTaskBinding):
        return value
    if isinstance(value, dict):
        return WorkflowTaskBinding.from_dict(value)
    if strict:
        raise ValueError("workflow_binding must be an object or null")
    return None


#: EXHAUSTIVE over `Task`'s fields — `tests/test_task_field_coercion.py` asserts it.
TASK_FIELD_COERCERS: dict[str, Any] = {
    "id": _as_text,
    "title": _as_text,
    "status": _as_status,
    "description": _as_text,
    "provider": _as_text,
    "project": _as_text,
    "task_list_id": _as_text,
    "dependencies": _as_dependencies,
    "author": _as_text,
    "origin_harness": _as_text,
    "assignee": _as_text,
    "priority": _as_priority,
    "labels": _as_text_list,
    "due": _as_text,
    "due_reminder": _as_flag,
    "order": _as_number,
    "exit_criteria": _as_dict_list(
        normalize_exit_criterion, field="exit_criteria", noun="criterion", text_key="description"
    ),
    "action_plan": _as_dict_list(
        normalize_action_plan_item,
        field="action_plan",
        noun="step",
        text_key="content",
        indexed=True,
    ),
    "notes": _as_note_list,
    "research_notes": _as_note_list,
    "execution_notes": _as_note_list,
    "agent_instructions_template": _as_text,
    "blocked_reason_kind": _as_text,
    "workflow_binding": _as_binding,
    "blocked_kind": _as_text,
    "preview": _as_text,
    "done_criterion": _as_text,
    "evidence": _as_open_dict_list,
    "attempts": _as_open_dict_list,
    "created_at": _as_text,
    "updated_at": _as_text,
    "url": _as_text,
}


def coerce_task_field(name: str, value: Any, *, strict: bool = True) -> Any:
    """Coerce one task field to its declared type. The ONE place that decides.

    `strict=True` (a WRITE) raises `ValueError` on a value it cannot use, which the handlers
    already map to a 400. `strict=False` (a READ) falls back to the field's default so a record
    already written by an unguarded caller still loads — see the section comment above.

    An unknown field name is always a `ValueError`: `update_task` used `hasattr` to decide what to
    set, so a typo'd key silently did nothing, and a caller could not tell a rejected edit from an
    applied one.
    """
    coercer = TASK_FIELD_COERCERS.get(name)
    if coercer is None:
        raise ValueError(f"unknown task field {name!r}")
    return coercer(value, strict=strict)


# ── What a RESET clears, as a table ──────────────────────────────────────────
#
# A Repeatable list is reset to be run AGAIN, so every field that records what happened on the
# LAST run has to go, and every field that records what the task IS has to stay. That sounds
# obvious and was got wrong exactly the way an ad-hoc mutation gets things wrong: the handler
# cleared three fields, its docstring enumerated those same three, and `action_plan` — whose
# items each carry their own `completed` flag — was in neither. So a weekly checklist came back
# with every step ticked and struck through (#389), and the user either unticked them by hand or
# worked from a plan claiming it was already done.
#
# The cure is the shape this module already uses for coercion: a TABLE, exhaustive over `Task`'s
# fields, with a test that reds when a field is added to `Task` and given no verdict here. A
# per-run field that nobody remembered is then a failing test rather than the next silent
# omission.
#
# CLEARED — this run's progress:
_RESET_CLEARED: dict[str, Any] = {
    "status": "open",
    "execution_notes": [],
    #: What established completion. Carrying it into a fresh run is the same lie as a ticked
    #: step, one level up: "a done task with no evidence is a claim", and evidence from a run
    #: that already finished is not evidence about this one.
    "evidence": [],
    #: Per-attempt records of the run that just ended.
    "attempts": [],
    #: "What the node is doing right now" — nothing, until it runs again.
    "preview": "",
    #: Status went back to `open`, so a leftover blocked kind renders a blocked badge on a task
    #: nothing is blocking. A fresh run re-derives both from its real dependencies.
    "blocked_kind": "",
    "blocked_reason_kind": "",
}

# PRESERVED — what the task IS, or what outlives a run. The reason matters: this is the half a
# future field is most likely to belong to, and the half that is wrong to widen carelessly.
_RESET_PRESERVED: dict[str, str] = {
    "id": "identity",
    "title": "the definition of the work",
    "description": "the definition of the work",
    "provider": "identity",
    "project": "structural placement",
    "task_list_id": "structural placement",
    "dependencies": "the plan's shape, not this run's progress",
    "author": "who created it — unchanged by a re-run",
    "origin_harness": "which harness minted the record — origin attribution, not run progress",
    "assignee": "who should do it — a repeated chore keeps its owner",
    "priority": "the definition of the work",
    "labels": "the definition of the work",
    "due": "a reset must not invent a new date; the owner sets it",
    "due_reminder": "the owner's choice about this task's reminders, not this run's progress",
    "order": "board placement the user arranged",
    "notes": "knowledge that outlives one run (the issue grants this explicitly)",
    "research_notes": "knowledge that outlives one run",
    "agent_instructions_template": "how to do it",
    "done_criterion": "what completion MEANS — copied from the node at materialization",
    "workflow_binding": "the engine owns this projection; severing it is not reset's call",
    "created_at": "identity",
    "updated_at": "the store stamps it on write",
    "url": "identity",
    # exit_criteria and action_plan are rewritten item-wise below, not replaced wholesale:
    # their CONTENT is the definition of the work and only their per-item flags are progress.
    "exit_criteria": "content preserved; per-item met/status cleared",
    "action_plan": "content preserved; per-item completed cleared",
}


def task_reset_payload(task: "Task") -> dict[str, Any]:
    """The fields to write to return ``task`` to its not-yet-run state.

    One authority for both the handler and its tests, so "what reset means" is stated once and
    verified once. Item-wise for the two planning lists: the steps and criteria themselves are
    the work, only their flags are progress.
    """
    payload = dict(_RESET_CLEARED)
    payload["exit_criteria"] = [
        {**c, "status": "incomplete", "met": False} for c in task.exit_criteria
    ]
    payload["action_plan"] = [{**a, "completed": False} for a in task.action_plan]
    return payload


@dataclass
class Project:
    """A first-class work unit at the top of the hierarchy. A project ties together everything a
    user does on one logical effort — Goal Loops, Code projects, manually-created Tasks (and
    optionally Artifacts) — and owns a **context directory** (``projects/<id>/``) where that
    context consolidates for continuation across features and sessions. It MAY bind an
    existing ``workspace_dir`` (a codebase on disk); when bound, the project's per-workspace
    git worktrees live under its context dir so several projects can operate on one workspace
    without colliding. With no workspace bound, the context dir itself is the working area.
    Names are unique and LLM-generated/maintained until the user renames manually
    (``name_locked``). ``Personal``/``Repeatable`` are protected defaults.
    """

    id: str
    name: str
    is_builtin: bool = False
    status: str = "active"  # active | archived
    workspace_dir: str = ""  # bound codebase dir; "" = context dir is the workspace
    name_locked: bool = False  # user renamed manually → LLM stops auto-renaming
    agent_instructions_template: str = ""
    # User-authored project brief — the goal/scope/background of this effort. Stored on
    # the project and injected as shared CONTEXT for every agent working on any session
    # or loop scoped under it (distinct from agent_instructions_template, which is
    # operating-procedure guidance; the brief is the WHAT/WHY of the project).
    brief: str = ""
    # WHICH HARNESS minted this project. Stamped with this
    # home's `durability` `machine_id` at CREATE; empty on a project written before the field
    # existed, which reads as "this harness's". A sidecar for cross-harness attribution — the
    # `p-<hex8>` id format is untouched.
    origin_harness: str = ""
    # The loop this project was made for, ``"loop:<id>"``: stamped when a loop makes its own
    # project with none chosen (``loop.tasks_link.ensure_project``), and None once the owner makes
    # it theirs (a rename, a locked name, a brief, a chat or another loop started in it) or for any
    # other project. The gateway stamps and clears it; no request body sets it, and an import
    # never reads it from an archive (an export copies ``project.json`` whole).
    # A file written before the field existed has no key, and the gateway's boot gives it its
    # answer once (``projects.backfill_made_for``).
    made_for: str | None = None
    # How a new chat in this project starts (``tasks.project_defaults``): its agent, model,
    # effort, permission mode, extra folders and starters, every key optional. Only
    # ``HierarchyStore.set_project_defaults`` writes it, from the owner's route; no request body to
    # the project routes, no tool and no import sets it, and the project reads omit it.
    defaults: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""

    def is_builtin_project(self) -> bool:
        return self.is_builtin or self.name in BUILTIN_PROJECTS

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["is_builtin"] = self.is_builtin_project()
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Project":
        name = d.get("name", "")
        return cls(
            id=d.get("id", ""),
            name=name,
            is_builtin=strict_bool(
                d.get("is_builtin", d.get("is_default")), field="project is_builtin", default=False
            )
            or name in BUILTIN_PROJECTS,
            status=str(d.get("status") or "active"),
            workspace_dir=str(d.get("workspace_dir") or ""),
            name_locked=strict_bool(
                d.get("name_locked"), field="project name_locked", default=False
            ),
            agent_instructions_template=d.get("agent_instructions_template", ""),
            brief=str(d.get("brief") or ""),
            origin_harness=str(d.get("origin_harness") or ""),
            made_for=made_for_value(d.get("made_for")),
            defaults=_project_defaults(d.get("defaults"), d.get("id", "")),
            created_at=d.get("created_at", ""),
            updated_at=d.get("updated_at", ""),
        )


def _project_defaults(raw: Any, project_id: Any) -> dict[str, Any]:
    from personalclaw.tasks import project_defaults

    return project_defaults.read(raw, project_id=str(project_id or ""))


#: What a project's ``made_for`` starts with when a loop made it.
MADE_FOR_LOOP = "loop:"


def made_for_value(raw: Any) -> str | None:
    """A stored ``made_for`` as the model holds it: ``"loop:<id>"``, or None for anything else (a
    hand edit, a value from a newer build, ``null``)."""
    if isinstance(raw, str) and raw.startswith(MADE_FOR_LOOP) and len(raw) > len(MADE_FOR_LOOP):
        return raw
    return None


@dataclass
class TaskList:
    """A mid-level container belonging to a :class:`Project`. Tasks belong to a task list
    (``Task.task_list_id``); the list belongs to a project (``project_id``).
    """

    id: str
    name: str
    project_id: str
    agent_instructions_template: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "TaskList":
        return cls(
            id=d.get("id", ""),
            name=d.get("name", ""),
            project_id=d.get("project_id", ""),
            agent_instructions_template=d.get("agent_instructions_template", ""),
            created_at=d.get("created_at", ""),
            updated_at=d.get("updated_at", ""),
        )
