"""Filesystem store for the Project / TaskList hierarchy.

A **Project** is a first-class work unit. Each project owns a directory under
``PERSONALCLAW_HOME/projects/<id>/`` holding:

- ``project.json`` — the project entity (metadata).
- ``context/`` — consolidated context for continuation across features/sessions.
- ``worktrees/`` — per-workspace git worktrees when the project binds a shared
  codebase (so several projects can operate on one workspace without colliding).

Task lists stay one-JSON-per-file under ``PERSONALCLAW_HOME/tasks/task_lists/``
(tasks themselves under ``.../tasks/`` via the native task provider).

The two protected default projects — ``Personal`` (catch-all for work created
without a chosen project) and ``Repeatable`` (home for resettable lists) — are
seeded on first access and cannot be deleted. Task-list creation routes to a
project by precedence: ``repeatable`` → the Repeatable project; an explicit
``project_id``; a ``project_name`` (find-or-create); else the Personal project.

The work of an Incognito or Temporary chat makes or changes no project and no task list: each is
kept after the chat, a project's brief is put before every chat and loop in it
(``dashboard/chat_utils._project_context_preamble``, ``loop/manager._project_brief_block``), and
an agent that loads the project's context is given its brief and instructions as its rules
(``legibility/context_router``), so :meth:`HierarchyStore.create_project`, ``update_project``,
``create_task_list`` and ``update_task_list`` refuse it first (``lasting_work``). Reading,
deleting, and seeding the protected defaults, which carry nothing of any chat, are unchanged.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any

from personalclaw import lasting_work
from personalclaw.atomic_write import atomic_json_write
from personalclaw.config import loader as config_loader
from personalclaw.record_ids import UnsafeRecordId, is_safe_record_id, record_path
from personalclaw.tasks.models import (
    BUILTIN_PROJECTS,
    PERSONAL_PROJECT,
    REPEATABLE_PROJECT,
    Project,
    TaskList,
    made_for_value,
)


def config_dir() -> Path:
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()


def projects_root() -> Path:
    """The folder every project's own folder lives in: its record, its context and its worktrees.

    At the home's root rather than under ``tasks/``: a project is a top-level entity, not a
    sub-concern of the task system. Resolved, never created; the store makes it when it writes."""
    return config_dir() / "projects"


logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _current_origin_harness() -> str:
    """This home's stable `machine_id` — the origin stamped on a locally-minted project.
    REUSES `durability`'s per-machine key; never minted here, and
    never raises: an unreadable/unwritable home degrades to ``""`` (= "this harness's").
    """
    try:
        from personalclaw.durability.shards import machine_id

        return machine_id(config_dir())
    except Exception:
        return ""


#: The longest a project or task-list NAME may be.
#:
#: A name is a human label that renders in the nav breadcrumb, project-hub list rows, the peek
#: panel, every project-picker dropdown and the loop composer, so an unbounded one is a layout
#: weapon rather than merely a long stored string -- measured: a 3000-character name persisted
#: intact and rendered in all of them (#514). 200 is the same ceiling ``record_path`` already
#: enforces on an id path segment, so the two limits agree instead of each inventing a number.
MAX_NAME_LEN = 200


def require_text(value: object, *, field: str) -> str:
    """The stripped string in *value*, or raise ``ValueError`` if it is not a string.

    The type gate that was missing on BOTH sides, in opposite directions (#456): the create
    paths called ``.strip()`` on the raw body value and raised ``AttributeError`` -- an unhandled
    500 -- for every non-string scalar, while the update paths called ``str()`` first and so
    *invented* a plausible value instead of refusing one. ``None`` became the four-character name
    ``None``; a dict became Python's ``repr``, ``{'a': 1}`` (Python syntax, not JSON), written
    into ``project.json``.

    Coercion is the more damaging half: a caller sending ``{"name": null}`` meaning "clear it"
    got a project literally called "None". So neither side coerces now -- a wrong type is a
    ``ValueError``, which every one of these handlers already maps to a 400.
    """
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string, got {type(value).__name__}")
    return value.strip()


def clean_name(value: object, *, field: str = "name") -> str:
    """A validated project/task-list name: a real string, non-empty, within :data:`MAX_NAME_LEN`.

    Over-long is REFUSED, not truncated. Silently storing the first 200 characters is the same
    invent-a-value mistake as the ``str()`` coercion above -- the user never asked for a name they
    did not type, and a truncated name can collide with one that already exists.
    """
    text = require_text(value, field=field)
    if not text:
        raise ValueError(f"{field} is required")
    if len(text) > MAX_NAME_LEN:
        raise ValueError(f"{field} must be at most {MAX_NAME_LEN} characters (got {len(text)})")
    return text


class HierarchyStore:
    """Filesystem-backed CRUD for projects and task lists."""

    def _base(self) -> Path:
        return config_dir() / "tasks"

    def _projects_dir(self) -> Path:
        d = projects_root()
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _lists_dir(self) -> Path:
        d = self._base() / "task_lists"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # ── Projects ──

    def _project_dir(self, project_id: str) -> Path:
        """Resolve a project id to its subtree, refusing an id that is not one segment.

        A project is stored as a DIRECTORY, and :meth:`delete_project` ``rmtree``s
        whatever this returns — so an unguarded id here was an arbitrary recursive
        delete, not a single unlink (#455). Every other project path (``project.json``,
        ``context/``, ``worktrees/``) is built on top of this one, which is why the
        guard sits here and not on each of them.
        """
        return record_path(self._projects_dir(), project_id, suffix="", kind="project_id")

    def _project_path(self, project_id: str) -> Path:
        return self._project_dir(project_id) / "project.json"

    def context_dir(self, project_id: str) -> Path:
        """The project's context directory (created on demand). Where a project's
        cross-feature context consolidates; also the working area when no external
        workspace is bound."""
        d = self._project_dir(project_id) / "context"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def worktrees_dir(self, project_id: str) -> Path:
        """The project's worktrees directory (created on demand). Holds per-workspace
        git worktrees when the project binds a shared codebase."""
        d = self._project_dir(project_id) / "worktrees"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def _read_project(self, path: Path) -> Project | None:
        try:
            return Project.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            return None

    def _write_project(self, project: Project) -> None:
        # Materialize the project's own directory + context dir on write, so the
        # context space exists from the moment a project does (features write into
        # it immediately). project.json lives inside projects/<id>/.
        self._project_dir(project.id).mkdir(parents=True, exist_ok=True)
        self.context_dir(project.id)
        atomic_json_write(self._project_path(project.id), project.to_dict())

    def migrate_layout(self) -> None:
        """One-time, idempotent migration to the projects/<id>/ layout.

        Three things, all safe to re-run:
        1. DELETE the orphaned legacy ``config/projects/*.json`` flat files — dead
           data from the pre-cutover Projects feature (vision/phases/steps), whose
           reading code was removed in the goal-loop cutover. The new layout uses
           ``config/projects/<id>/project.json`` (a subdir per project), so these
           flat files at the projects root are unambiguously legacy.
        2. MOVE each live project from the old ``config/tasks/projects/<id>.json``
           into ``config/projects/<id>/project.json`` + create its context dir.
        3. RENAME a legacy ``Chore`` default project to ``Personal`` (the new
           catch-all name) so its existing task lists carry over unbroken.
        """
        proot = self._projects_dir()
        # (1) delete legacy flat *.json at the projects root (new layout is subdirs).
        for f in proot.glob("*.json"):
            if f.is_file():
                f.unlink(missing_ok=True)
        # (2) migrate the old tasks/projects/<id>.json store into the new layout.
        old_dir = self._base() / "projects"
        if old_dir.is_dir():
            for f in sorted(old_dir.glob("*.json")):
                proj = self._read_project(f)
                if proj is None:
                    continue
                # A legacy id may be a slug ("chore"/"repeatable") or "p-xxxx"; keep it.
                # But a legacy id is data from a file, so it may be any string — and the
                # new layout stores a project in a DIRECTORY named by its id, which a
                # path-shaped id cannot name. Skip it rather than let one bad record
                # abort the migration for every other project in the home.
                if not is_safe_record_id(proj.id):
                    logger.warning(
                        "skipping legacy project %r during layout migration: "
                        "its id is not a single path segment",
                        proj.id,
                    )
                    continue
                if not self._project_path(proj.id).exists():
                    self._write_project(proj)
            import shutil

            shutil.rmtree(old_dir, ignore_errors=True)
        # (3) fold a legacy Chore project into the new Personal name.
        for p in self._all_projects_raw():
            if p.name == "Chore":
                # Only rename if a Personal doesn't already exist (else just drop the
                # rename — find_or_create_project will route to the existing Personal).
                if not any(q.name == PERSONAL_PROJECT for q in self._all_projects_raw()):
                    p.name = PERSONAL_PROJECT
                    p.is_builtin = True
                    self._write_project(p)

    def ensure_defaults(self) -> None:
        """Seed the Personal + Repeatable projects if absent."""
        self.migrate_layout()
        existing = {p.name for p in self._all_projects_raw()}
        for name in BUILTIN_PROJECTS:
            if name not in existing:
                now = _now_iso()
                self._write_project(
                    Project(
                        id=f"p-{uuid.uuid4().hex[:8]}",
                        name=name,
                        is_builtin=True,
                        origin_harness=_current_origin_harness(),
                        created_at=now,
                        updated_at=now,
                    )
                )

    def _all_projects_raw(self) -> list[Project]:
        out: list[Project] = []
        # One directory per project: projects/<id>/project.json.
        for d in sorted(self._projects_dir().iterdir()):
            if not d.is_dir():
                continue
            p = self._read_project(d / "project.json")
            if p:
                out.append(p)
        return out

    def list_projects(self) -> list[Project]:
        self.ensure_defaults()
        return sorted(
            self._all_projects_raw(), key=lambda p: (not p.is_builtin_project(), p.name.lower())
        )

    def get_project(self, project_id: str) -> Project | None:
        return self._read_project(self._project_path(project_id))

    def get_project_by_name(self, name: str) -> Project | None:
        for p in self._all_projects_raw():
            if p.name == name:
                return p
        return None

    def project_for_path(self, path: str) -> Project | None:
        """The one ACTIVE project whose own directory holds ``path``, else ``None``.

        A project's own directories are its bound ``workspace_dir`` and its ``context/`` dir.
        The most specific directory wins, so a workspace nested inside another project's
        workspace belongs to the inner project. Two projects claiming the same directory
        equally is ambiguous and answers ``None``: filing work under a project the user did not
        choose is worse than filing it under none — the rule `artifact_save`'s project stamp
        already follows. Archived projects are skipped for the reason the pickers skip them:
        this is the system choosing a project for NEW work on the user's behalf.
        """
        raw = str(path or "").strip()
        if not raw:
            return None
        try:
            target = Path(raw).expanduser().resolve()
        except (OSError, RuntimeError):
            return None
        best_depth = -1
        best: dict[str, Project] = {}
        for project in self._all_projects_raw():
            if project.status == "archived":
                continue
            try:
                roots = [self._project_dir(project.id) / "context"]
            except UnsafeRecordId:
                continue
            if project.workspace_dir:
                roots.append(Path(project.workspace_dir).expanduser())
            for root in roots:
                try:
                    resolved = root.resolve()
                except (OSError, RuntimeError):
                    continue
                if not target.is_relative_to(resolved):
                    continue
                depth = len(resolved.parts)
                if depth > best_depth:
                    best_depth, best = depth, {project.id: project}
                elif depth == best_depth:
                    best[project.id] = project
        return next(iter(best.values())) if len(best) == 1 else None

    def find_or_create_project(self, name: str) -> Project:
        text = require_text(name, field="name")
        if not text:
            # An EMPTY name means "the default project" and stays a documented fallback. A
            # WRONG-TYPED one is a caller bug, and `require_text` above has already refused it.
            return self.find_or_create_project(PERSONAL_PROJECT)
        name = clean_name(text, field="name")
        existing = self.get_project_by_name(name)
        if existing:
            return existing
        now = _now_iso()
        project = Project(
            id=f"p-{uuid.uuid4().hex[:8]}",
            name=name,
            is_builtin=name in BUILTIN_PROJECTS,
            origin_harness=_current_origin_harness(),
            created_at=now,
            updated_at=now,
        )
        self._write_project(project)
        return project

    def _validate_workspace_dir(self, workspace_dir: str) -> str:
        """Return the sanitized ``workspace_dir``, or raise ``ValueError`` if it is an unsafe
        write root. A bound workspace becomes a WRITE target for generated agent-instruction
        files (the legibility context adapters) and the cwd of an unsandboxed worker, so a
        relative path, the home directory itself, a credential dir or an OS/system root is
        refused at bind time — defense in depth with the regenerate-time guard (#358). Empty
        clears the binding. Imported lazily to keep the tasks package import-light and free of
        any loop-package import cycle.
        """
        cleaned = str(workspace_dir or "").strip()
        if not cleaned:
            return ""
        from personalclaw.loop.validation import workspace_write_target_errors

        errs = workspace_write_target_errors(cleaned)
        if errs:
            raise ValueError(errs[0])
        return cleaned

    def create_project(
        self,
        name: str,
        agent_instructions_template: str = "",
        *,
        workspace_dir: str = "",
        name_locked: bool = False,
        brief: str = "",
        made_for: str | None = None,
    ) -> Project:
        """*made_for* is the loop's mark, given only by ``projects.resolve_project_id`` when a loop
        makes its own project; no route and no tool passes it."""
        lasting_work.refuse(lasting_work.TASKS, lasting_work.CREATE)
        name = clean_name(name, field="project name")
        if self.get_project_by_name(name):
            raise ValueError(f"a project named '{name}' already exists")
        now = _now_iso()
        project = Project(
            id=f"p-{uuid.uuid4().hex[:8]}",
            name=name,
            is_builtin=name in BUILTIN_PROJECTS,
            workspace_dir=self._validate_workspace_dir(workspace_dir),
            name_locked=bool(name_locked),
            agent_instructions_template=agent_instructions_template,
            brief=str(brief or "").strip(),
            origin_harness=_current_origin_harness(),
            made_for=made_for_value(made_for),
            created_at=now,
            updated_at=now,
        )
        self._write_project(project)
        return project

    def clear_made_for(self, project_id: str, *, unless: str = "") -> bool:
        """Take the loop's mark off *project_id*, unless it is *unless* (that loop's own). Writes
        only when there is a mark to take off, so it writes once per project. True when it did."""
        project = self.get_project(project_id)
        if project is None or project.made_for is None or project.made_for == unless:
            return False
        project.made_for = None
        project.updated_at = _now_iso()
        self._write_project(project)
        return True

    def update_project(self, project_id: str, **fields) -> Project | None:
        lasting_work.refuse(lasting_work.TASKS, lasting_work.CHANGE)
        if "defaults" in fields:
            raise ValueError("a project's defaults are set by set_project_defaults alone")
        project = self.get_project(project_id)
        if not project:
            return None
        if "name" in fields:
            # No `str()`: coercing here is what turned `{"name": null}` into a project
            # literally called "None" and a dict into Python's repr `{'a': 1}` (#456).
            # A wrong type is REFUSED, never renamed. `clean_name` owns that gate now and
            # adds the length cap the inline check lacked (#514).
            new_name = clean_name(fields["name"], field="project name")
            if project.is_builtin_project() and new_name != project.name:
                # A default's identity IS its name (task routing keys on the literal
                # "Personal"/"Repeatable", and ensure_defaults re-seeds any missing name).
                # Renaming it away would strand its task lists and spawn a duplicate default.
                raise ValueError(f"the built-in project '{project.name}' cannot be renamed")
            other = self.get_project_by_name(new_name)
            if other and other.id != project_id:
                raise ValueError(f"a project named '{new_name}' already exists")
            project.name = new_name
        if "agent_instructions_template" in fields:
            # Was assigned with NO coercion and no check, so a dict round-tripped into
            # `project.json` as a nested object where every reader expects a string (#456). Not
            # length-capped: it is a template body, not a label.
            project.agent_instructions_template = require_text(
                fields["agent_instructions_template"], field="agent_instructions_template"
            )
        if "brief" in fields:
            # `str(... or "")` here was the same invent-a-value coercion as `name`'s: a dict
            # became "{'a': 1}". Leaving it would make this the last surviving instance.
            project.brief = require_text(fields["brief"], field="brief")
        if "workspace_dir" in fields:
            project.workspace_dir = self._validate_workspace_dir(fields["workspace_dir"])
        if "status" in fields:
            status = str(fields["status"] or "").strip()
            if status not in ("active", "archived"):
                raise ValueError("status must be 'active' or 'archived'")
            project.status = status
        if "name_locked" in fields:
            project.name_locked = bool(fields["name_locked"])
        if "made_for" in fields:
            # Only the gateway's own callers name it (the project PUT clears it, never sets it):
            # the PUT's allowlist refuses it in a body.
            project.made_for = made_for_value(fields["made_for"])
        project.updated_at = _now_iso()
        self._write_project(project)
        return project

    def set_project_defaults(
        self, project_id: str, defaults: dict[str, Any], *, by: str
    ) -> Project | None:
        """Replace project *project_id*'s defaults with *defaults*, set by *by*: the ONE writer of
        them, called from the owner's route alone (``dashboard/handlers/project_defaults.py``).
        *defaults* is what that route validated; their shape is checked again here, so nothing
        else lands in the record. ``None`` when there is no such project."""
        from personalclaw.tasks import project_defaults

        lasting_work.refuse(lasting_work.TASKS, lasting_work.CHANGE)
        if not by:
            raise ValueError("a project's defaults are set by someone")
        shaped = project_defaults.validate(defaults)
        project = self.get_project(project_id)
        if not project:
            return None
        project.defaults = shaped
        project.updated_at = _now_iso()
        self._write_project(project)
        return project

    def refuse_a_built_in(self, project: Project) -> None:
        """Raise ``ValueError`` when *project* is one that can't be deleted. Whoever deletes what is
        in a project asks this first, so that a refused delete has deleted nothing."""
        # Guard on the LIVE protected names, not project.is_builtin_project() — the stored
        # is_builtin bit is sticky (from_dict keeps it, and it never clears on rename), which
        # would leave a stray duplicate carrying it permanently undeletable. Keying on the
        # current name still fully protects a genuine "Personal"/"Repeatable" while letting a
        # duplicate that no longer holds a protected name be cleaned up.
        if project.name in BUILTIN_PROJECTS:
            raise ValueError(f"the built-in project '{project.name}' cannot be deleted")

    def delete_project(self, project_id: str) -> bool:
        import shutil

        project = self.get_project(project_id)
        if not project:
            return False
        self.refuse_a_built_in(project)
        # Cascade: drop the project's task lists (tasks are re-homed by the caller
        # / left orphaned-by-list — the task provider owns task deletion).
        for tl in self.list_task_lists(project_id=project_id):
            self._list_path(tl.id).unlink(missing_ok=True)
        # Remove the whole project dir (project.json + context/ + worktrees/), each task worktree's
        # memory partition with its worktree (`loop.worktree.remove_worktree` says why).
        from personalclaw.memory_locality import drop_partition

        worktrees = self._project_dir(project_id) / "worktrees"
        held = sorted(p for p in worktrees.iterdir() if p.is_dir()) if worktrees.is_dir() else []
        shutil.rmtree(self._project_dir(project_id), ignore_errors=True)
        for worktree in held:
            drop_partition(str(worktree))
        return True

    # ── Task lists ──

    def _list_path(self, list_id: str) -> Path:
        """Resolve a task-list id to its record, refusing an id that is not one segment.

        ``list_id`` reaches here from ``/api/task-lists/{list_id}``, and the delete
        cascade in :meth:`delete_project` unlinks whatever it returns (#455).
        """
        return record_path(self._lists_dir(), list_id, kind="list_id")

    def _read_list(self, path: Path) -> TaskList | None:
        try:
            return TaskList.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            return None

    def _write_list(self, tl: TaskList) -> None:
        atomic_json_write(self._list_path(tl.id), tl.to_dict())

    def _all_lists_raw(self) -> list[TaskList]:
        out: list[TaskList] = []
        for f in sorted(self._lists_dir().glob("*.json")):
            tl = self._read_list(f)
            if tl:
                out.append(tl)
        return out

    def list_task_lists(self, project_id: str | None = None) -> list[TaskList]:
        lists = self._all_lists_raw()
        if project_id:
            lists = [tl for tl in lists if tl.project_id == project_id]
        return sorted(lists, key=lambda tl: tl.name.lower())

    def get_task_list(self, list_id: str) -> TaskList | None:
        return self._read_list(self._list_path(list_id))

    def create_task_list(
        self,
        name: str,
        *,
        project_id: str = "",
        project_name: str = "",
        repeatable: bool = False,
        agent_instructions_template: str = "",
    ) -> TaskList:
        """Create a task list, routing to a project by precedence:
        repeatable → Repeatable; explicit project_id → must exist;
        project_name → find-or-create; else → Personal."""
        lasting_work.refuse(lasting_work.TASKS, lasting_work.CREATE)
        name = clean_name(name, field="task list name")
        self.ensure_defaults()
        if repeatable:
            project = self.find_or_create_project(REPEATABLE_PROJECT)
        elif project_id:
            _p = self.get_project(project_id)
            if not _p:
                raise ValueError(f"no project with id '{project_id}'")
            project = _p
        elif project_name:
            project = self.find_or_create_project(project_name)
        else:
            project = self.find_or_create_project(PERSONAL_PROJECT)
        # Per-project name uniqueness, to match `create_project` (which rejects a duplicate
        # project name). Without it a project could hold two lists of the same name — including
        # two "General" lists, which made the auto-attach in `handlers` pick an arbitrary one
        # for a `project_id`-only task (#777). Scoped to the resolved project: the same name in a
        # DIFFERENT project stays legitimate (every project has its own "General").
        self._refuse_duplicate_list_name(name, project.id)
        now = _now_iso()
        tl = TaskList(
            id=f"tl-{uuid.uuid4().hex[:8]}",
            name=name,
            project_id=project.id,
            agent_instructions_template=agent_instructions_template,
            created_at=now,
            updated_at=now,
        )
        self._write_list(tl)
        return tl

    def _refuse_duplicate_list_name(
        self, name: str, project_id: str, exclude_list_id: str = ""
    ) -> None:
        """Refuse *name* if another list in *project_id* already carries it (#777, #2990).

        Extracted so `create_task_list`, a rename and a cross-project move all ask the
        SAME question — the shape `update_project` has had all along. Three doors that
        each decided it for themselves is how the invariant came to hold on exactly one
        of them, while two in-code comments (`handlers._attach_project_general_list` and
        `test_tasks_hierarchy`) asserted it held everywhere.
        """
        for tl in self.list_task_lists(project_id=project_id):
            if tl.name == name and tl.id != exclude_list_id:
                raise ValueError(f"a task list named '{name}' already exists in this project")

    def update_task_list(self, list_id: str, **fields) -> TaskList | None:
        lasting_work.refuse(lasting_work.TASKS, lasting_work.CHANGE)
        tl = self.get_task_list(list_id)
        if not tl:
            return None
        if "name" in fields:
            # Same as `update_project`: refuse a wrong type rather than rename it (#456).
            # `clean_name` owns the type gate and the length cap (#514).
            new_name = clean_name(fields["name"], field="task list name")
            # ══ #2990 — the per-project name uniqueness `create_task_list` enforces,
            # re-asked on RENAME. Without it a project could still end up holding two
            # "General" lists on current `main` (the PUT accepted the exact name the POST
            # had just refused), and `_attach_project_general_list` then routed two
            # identically-shaped `project_id`-only task creates into DIFFERENT lists.
            # Scoped to the list's CURRENT project and excluding self, exactly as
            # `update_project`'s rename check is.
            self._refuse_duplicate_list_name(new_name, tl.project_id, tl.id)
            tl.name = new_name
        if "project_id" in fields and fields["project_id"]:
            if not isinstance(fields["project_id"], str):
                # Before this, an int/list reached `PosixPath / <value>` and 500'd with
                # `unsupported operand type(s) for /` (#456).
                raise ValueError("project_id must be a string")
            target = self.get_project(fields["project_id"])
            if not target:
                raise ValueError(f"no project with id '{fields['project_id']}'")
            # ══ #2990's second door: a cross-project MOVE collides too. The name being
            # carried into the target project is the one just validated above when the
            # caller renamed in the same request, else the list's existing name.
            self._refuse_duplicate_list_name(tl.name, target.id, tl.id)
            tl.project_id = target.id
        if "agent_instructions_template" in fields:
            # Same ungated assignment the project path had: a dict round-tripped into the
            # list's JSON where every reader expects a string (#456).
            tl.agent_instructions_template = require_text(
                fields["agent_instructions_template"], field="agent_instructions_template"
            )
        tl.updated_at = _now_iso()
        self._write_list(tl)
        return tl

    def delete_task_list(self, list_id: str) -> bool:
        if not self._list_path(list_id).exists():
            return False
        self._list_path(list_id).unlink(missing_ok=True)
        return True
