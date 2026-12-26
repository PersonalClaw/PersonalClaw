"""HTTP handlers for /api/projects and /api/task-lists (the Project → TaskList
levels of the task hierarchy)."""

import asyncio
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from personalclaw.durability.home_paths import LinkInTheWay
from personalclaw.history import RECORDED_KEY
from personalclaw.http_download import attachment_disposition
from personalclaw.http_errors import json_error
from personalclaw.record_ids import UnsafeRecordId
from personalclaw.request_validation import (
    MISSING,
    RequestValidationError,
    bool_field,
    json_object_body,
    optional_bool,
    optional_string,
    require_string,
    string_field,
)
from personalclaw.safety_flags import confirm_granted
from personalclaw.security import is_sensitive_path, is_system_path, redact_for_display
from personalclaw.stale_write import revision_of, stale_write_refusal
from personalclaw.tasks.hierarchy import HierarchyStore
from personalclaw.workflows import containers, leases
from personalclaw.workflows import store as run_store

logger = logging.getLogger(__name__)

#: TTL for a Work-board claim taken through the claim route. A claim is advisory-but-
#: recorded and short by design: long enough for a single co-tenant to pick up a leaf,
#: short enough that a crashed holder frees it without an admin step.
_CLAIM_TTL_SECS = 300

# The body keys a caller may write through the PUT routes. An ALLOWLIST, not a denylist:
# these handlers used to splat the raw body into the store as ``**body``, so every field
# ever added to Project/TaskList became writable the moment it existed, and a denylist
# would have to be edited in lockstep with the model to stay correct. An allowlist fails
# closed instead. Both sets are the fields the matching ``HierarchyStore.update_*`` method
# actually reads, minus the ones no client should name: ``id`` (identity — the URL path
# carries it), ``is_builtin`` (a delete-protection flag recomputed from the project name),
# and ``created_at``/``updated_at`` (store-owned; ``update_*`` stamps them itself).
_PROJECT_UPDATABLE = frozenset(
    {
        "name",
        "name_locked",
        "status",
        "brief",
        "workspace_dir",
        "agent_instructions_template",
    }
)
_TASK_LIST_UPDATABLE = frozenset({"name", "project_id", "agent_instructions_template"})


#: Update-door string fields, split by whether BLANK is a legal value.
#:
#: The split is the whole content of the fix and it is not cosmetic. ``name`` must clear
#: the same non-blank bar its create door sets (#456/#2992); the rest are bindings a
#: caller may legitimately CLEAR by sending ``""`` — an empty ``workspace_dir`` means "the
#: project's context dir becomes the workspace", and an empty ``project_id`` on a task-list
#: PUT means "do not move it". Validating those as non-blank would refuse a documented
#: operation, which is how a validation pass turns into a regression.
_PROJECT_NON_BLANK = ("name",)
_PROJECT_NULLABLE = ("brief", "workspace_dir")
_TASK_LIST_NON_BLANK = ("name",)
_TASK_LIST_NULLABLE = ("project_id",)
#: Free text: type-checked but never stripped, because leading/trailing whitespace in a
#: prompt template is the author's. Before this it was stored with NO coercion at all, so
#: a dict round-tripped into `project.json` as a nested object where every reader expects
#: a string (#456).
_TEMPLATE_FIELD = "agent_instructions_template"


def _revalidate_strings(body: dict, non_blank: tuple[str, ...], nullable: tuple[str, ...]) -> None:
    """Re-ask the create door's string rules for every field the caller actually SENT.

    The asymmetry this closes ran backwards from the usual shape (#456): the POST 500'd on
    a non-string scalar while the PUT ``str()``-coerced it and persisted the result, so the
    update door was the DAMAGING half — it did not reject a bad type, it *invented* a
    plausible-looking value (``null`` → the four-character name ``None``, a dict → Python's
    repr ``{'a': 1}``). A field the caller omitted is left alone, so a PUT stays a partial
    write.

    Mutates *body* in place with the validated value, so the store never re-strips.
    """
    for field in non_blank:
        value = optional_string(body, field)
        if value is not MISSING:
            body[field] = value
    for field in nullable:
        if field in body:
            body[field] = string_field(body, field)
    if _TEMPLATE_FIELD in body:
        body[_TEMPLATE_FIELD] = string_field(body, _TEMPLATE_FIELD, strip=False)


def _store() -> HierarchyStore:
    return HierarchyStore()


def _unwritable_field(body: dict, allowed: frozenset[str]) -> str | None:
    """The first key in *body* outside *allowed*, or None when every key is writable.

    A rejected key is REPORTED, never dropped: silently ignoring it answers 200 for a
    write that did not happen, so the caller reasonably believes its change landed.
    Screening here is also what keeps a key that collides with the store method's own
    parameters (``self``, ``project_id``, ``list_id``) from reaching the ``**fields``
    splat, where it surfaced as a TypeError and a bare 500 with nothing for the caller.
    """
    for key in body:
        if key not in allowed:
            return key
    return None


def _workspace_refusal(workspace_dir: str) -> web.Response | None:
    """A 403 when *workspace_dir* names a credential dir or an OS system tree, else None.

    A bound workspace becomes the cwd for an UNSANDBOXED worker that reads, writes and
    runs commands there, and a chat session opened under the project inherits the path —
    so it needs the gate the terminal endpoint already applies before spawning a PTY
    (``dashboard/handlers/terminal.py``), on the same two security helpers. Without it
    this route stored verbatim (200) exactly what that route refuses (403) for the
    identical path. Callers pass the already-stripped value the store would persist, so
    surrounding whitespace cannot carry a sensitive path past the check.
    """
    if not workspace_dir:
        return None  # clearing the binding — the project's context dir becomes the workspace
    if is_sensitive_path(workspace_dir) or is_system_path(workspace_dir):
        return web.json_response(
            {"error": "Workspace directory points to a system or sensitive location."},
            status=403,
        )
    return None


#: ``_made_for``'s *loops* when one project's read asks for its one loop.
_READ_ITS_LOOP: Any = object()


def _made_for(project, loops: dict[str, Any] | None = _READ_ITS_LOOP) -> dict | None:
    """``made_for`` as the reads serve it: ``{work, kind, name}`` with the loop's own kind and
    name, masked as the loop's reads mask them, ``""`` for both once the loop is gone, or None
    for a project no loop made for itself.

    *loops* is the list read's one pass over the loops (``{id: loop}``), or None when that pass
    could not read them; by default one project's read asks for its one loop. A loop store that
    cannot be read serves the kind as unknown, ``None``, and the name ``""``, never the deleted
    loop's form, and the rest of the read still answers."""
    from personalclaw.security import redact_for_display

    work = project.made_for
    if not work:
        return None
    loop_id = work.removeprefix("loop:")
    if loops is _READ_ITS_LOOP:
        try:
            from personalclaw.loop import store as loop_store

            loop = loop_store.get(loop_id)
        except Exception:  # noqa: BLE001 - a read that labels a project never fails on it
            logger.warning("a project's loop could not be read", exc_info=True)
            return {"work": work, "kind": None, "name": ""}
    elif loops is None:
        return {"work": work, "kind": None, "name": ""}
    else:
        loop = loops.get(loop_id)
    if loop is None:
        return {"work": work, "kind": "", "name": ""}
    name = redact_for_display(loop.name) if loop.name else redact_for_display(loop.task or "")[:60]
    return {"work": work, "kind": str(loop.kind or ""), "name": name}


def _loops_by_id(projects) -> dict[str, Any] | None:
    """Every loop by id, read once for the list; ``{}`` when no project carries a mark, and None
    when the loops cannot be read."""
    if not any(p.made_for for p in projects):
        return {}
    try:
        from personalclaw.loop import store as loop_store

        return {lp.id: lp for lp in loop_store.list_all()}
    except Exception:  # noqa: BLE001 - the list still answers; each mark reads its loop unknown
        logger.warning("loops unreadable; each project's loop mark reads its loop unknown")
        return None


def _folder_state(workspace_dir: str, sensitive: Callable[[str], bool]) -> str:
    """Whether a project's folder is there, by the rule the folder picker (``GET /api/browse-dirs``)
    answers a path with: not there or a file is ``missing`` (its 404), a location it will not open
    (a credential location or a system root, its 403) or cannot reach (its 400) is
    ``unreadable``, a folder it would open is ``ok``; ``""`` for a project bound to none.
    *sensitive* is one :class:`~personalclaw.security.SensitivePaths` for the whole list."""
    import os

    from personalclaw.file_roots import is_system_root

    bound = str(workspace_dir or "").strip()
    if not bound:
        return ""
    try:
        base = os.path.realpath(os.path.expanduser(bound))
        if not os.path.isdir(base):
            return "missing" if not os.path.exists(base) or os.path.isfile(base) else "unreadable"
        if sensitive(base) or is_system_root(base):
            return "unreadable"
    except (ValueError, OSError):  # a path the OS cannot take (an embedded NUL): this row only
        return "unreadable"
    return "ok"


def _project_payload(
    store: HierarchyStore,
    project,
    *,
    list_counts: dict | None = None,
    loops: dict[str, Any] | None = _READ_ITS_LOOP,
) -> dict:
    """Serialize a project for the API, enriched with its context dir path + a
    task-list count. ``list_counts`` lets the list endpoint pass a precomputed
    {project_id: count} map so it isn't recomputed per project.

    ``revisions`` carries the revision of the one field a PUT replaces as a whole DOCUMENT —
    the agent-instructions template, a free text the page rebuilds from what it read — which a
    PUT writing it must name in ``If-Match`` (``personalclaw/stale_write.py``). The other fields
    are one scalar each, so a write of one is the edit the user made and needs no base."""
    d = project.to_dict()
    # How the project's new chats start is the owner's to read, on its own route
    # (`/api/project-defaults`, which no app reaches); an app reads projects here.
    d.pop("defaults", None)
    d["context_dir"] = str(store.context_dir(project.id))
    if list_counts is None:
        d["task_list_count"] = len(store.list_task_lists(project_id=project.id))
    else:
        d["task_list_count"] = list_counts.get(project.id, 0)
    d["revisions"] = {_TEMPLATE_FIELD: revision_of(project.agent_instructions_template)}
    d["made_for"] = _made_for(project, loops)
    return d


def _project_folder(project) -> dict:
    """``{"folder": …}``, what one project's own read (`GET` and `PUT /api/projects/{id}`) adds to
    its payload, built at each call site so the body's shape reads there.

    ``folder`` is ``{resolved, trust}`` for the bound folder, ``None`` for none: the folder's real
    path and the decision recorded for it, judged by the two functions the guardrail itself uses
    (`project_trust.resolve_dir`, `project_trust.project_decision`), so ``~/code/garden``, a symlink
    to it and its real path read one decision. A page matching the decisions list by string would
    show a trusted folder as undecided. One project's read only: the list stays one pass over the
    projects, with no trust-store read per row.

    An app's own read carries no ``folder``: what automations may do in a folder is the owner's
    to read, as the decisions route is (``/api/guardrails/project-trust``, refused to every app).
    A decision that cannot be read reads ``unknown``, and the rest of the project still answers."""
    from personalclaw.apps.permissions import request_app
    from personalclaw.guardrails import project_trust

    if request_app():
        return {}
    bound = str(project.workspace_dir or "").strip()
    if not bound:
        return {"folder": None}
    try:
        return {
            "folder": {
                "resolved": project_trust.resolve_dir(bound),
                "trust": project_trust.project_decision(bound),
            }
        }
    except Exception:  # noqa: BLE001 - one unreadable decision must not fail the project read
        logger.debug("folder decision unreadable for project %s", project.id, exc_info=True)
        return {"folder": {"resolved": bound, "trust": project_trust.DECISION_UNKNOWN}}


# ── Projects ──


async def api_projects_list(request: web.Request) -> web.Response:
    """GET /api/projects

    Read off the event loop: it reads every project's file and every task list, and the shell
    reads it on each load (the sidebar names each loop's project from it).

    Each row carries ``folder_state`` (:func:`_folder_state`), so the list says a folder is gone
    with no probe per row. An app's read carries none: whether a folder is there is the owner's to
    read, as a project's ``folder`` is (:func:`_project_folder`)."""
    from personalclaw.apps.permissions import request_app

    for_an_app = bool(request_app())

    def read() -> list[dict]:
        from personalclaw.security import SensitivePaths

        store = _store()
        projects = store.list_projects()
        # Precompute task-list counts once (one pass over all lists) for the UI.
        counts: dict[str, int] = {}
        for tl in store.list_task_lists():
            counts[tl.project_id] = counts.get(tl.project_id, 0) + 1
        loops = _loops_by_id(projects)
        rows = [_project_payload(store, p, list_counts=counts, loops=loops) for p in projects]
        if not for_an_app:
            sensitive = SensitivePaths()
            for row, p in zip(rows, projects):
                row["folder_state"] = _folder_state(p.workspace_dir, sensitive)
        return rows

    return web.json_response({"projects": await asyncio.to_thread(read)})


async def api_projects_create(request: web.Request) -> web.Response:
    """POST /api/projects

    An app reaches this with a name, and with nothing the project's sessions are given: its brief,
    instructions or folder in the body is refused before the handler runs, whatever the app's
    manifest declares (``apps/permissions.ROUTE_AUTHZ``, ``owner_only_fields``)."""
    body = await json_object_body(request)
    name = require_string(body, "name")
    if "defaults" in body:
        # Refused, not dropped: a 201 would say they were set. Only the owner's route sets them.
        return web.json_response(
            {"error": "a project's defaults are set on /api/project-defaults/{id}"}, status=400
        )
    store = _store()
    workspace_dir = string_field(body, "workspace_dir")
    refusal = _workspace_refusal(workspace_dir)
    if refusal is not None:
        return refusal
    try:
        project = store.create_project(
            name=name,
            agent_instructions_template=string_field(
                body, "agent_instructions_template", strip=False
            ),
            brief=string_field(body, "brief"),
            workspace_dir=workspace_dir,
            # A name the user typed at creation is explicit → lock it (same as a rename),
            # so it isn't mislabeled "Auto-named" and isn't auto-renamed by the LLM. The
            # loop's auto-backing-project path (tasks_link.ensure_project) omits this, so
            # those stay correctly auto-named.
            name_locked=bool_field(body, "name_locked", default=False),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    payload = _project_payload(store, project)
    payload["pack_proposals"] = _fingerprint_proposals(project)
    return web.json_response(payload, status=201)


def _fingerprint_proposals(project: Any) -> list[dict[str, Any]]:
    """The propose-only pack cards for a just-created project.

    ONE of the two places a fingerprint scan may run (the other is the on-demand
    ``GET /api/packs/proposals``); a background loop is forbidden, and
    :func:`packs.fingerprint.scan_project` enforces that by refusing any other ``reason``.

    The scan writes nothing and is fail-soft: a project must be created even if pack discovery
    breaks, so any failure logs and returns no proposals. ``with_inspect=False`` keeps creation
    latency independent of how many packs matched — the card in the pack store fetches the full
    report from the on-demand route when the user actually looks at it.
    """
    from personalclaw.packs.fingerprint import SCAN_REASON_CREATE, scan_project

    try:
        return [
            p.to_dict()
            for p in scan_project(project, reason=SCAN_REASON_CREATE, with_inspect=False)
        ]
    except Exception:  # noqa: BLE001 - pack discovery must never fail project creation
        logger.warning("fingerprint scan failed for a new project", exc_info=True)
        return []


async def api_projects_get(request: web.Request) -> web.Response:
    """GET /api/projects/{project_id}"""
    store = _store()
    project = store.get_project(request.match_info["project_id"])
    if not project:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response({**_project_payload(store, project), **_project_folder(project)})


# ── Project settings (the user's default project) ──
#
# The DEFAULT PROJECT is the one the dashboard's create forms (a new task, a new loop) start
# on. It is the user's preference, so it lives in `entity_settings/projects.json` and follows
# them to every browser, the desktop app and the phone. It used to be a `localStorage` key while
# the project page called it "Default project": set it in one browser, open another, and the
# same project read "Make default" there and new tasks started in Personal.
#
# It is a UI default only. Agent-created work does not read it — an unscoped agent save stays
# unscoped, because filing work under a project the user did not choose is worse than filing it
# under none (`artifact_project.current`).

#: `entity_settings/<key>.json`.
_PROJECT_SETTINGS_ENTITY = "projects"


def _starts_new_work(store: HierarchyStore, pid: str) -> bool:
    """True when *pid* names a project that exists and is not archived."""
    try:
        project = store.get_project(pid)
    except UnsafeRecordId:  # a hand-edited id that is not one path segment
        return False
    return project is not None and project.status != "archived"


def _project_settings(store: HierarchyStore) -> dict[str, Any]:
    """The default project and the pins, each as it reads today.

    Both are resolved at read time rather than cleaned up at write time, so a delete, an
    archive or a hand-edited file can never leave the setting naming a project new work
    cannot start in, and a restored project is the default again, or pinned again where it
    was, which is what the user last chose. The stored file is left as written.

    Fail-OPEN, the availability-surface rule: an unreadable file reads as no default and no
    pins, whose only effects are that a create form pre-selects Personal and the Projects
    list orders every project by activity. Nothing irreversible hangs off either.
    """
    from personalclaw.providers.entity_routes import _load_entity_settings

    stored = _load_entity_settings(_PROJECT_SETTINGS_ENTITY) or {}
    default = stored.get("default_project_id")
    if not isinstance(default, str) or not default or not _starts_new_work(store, default):
        default = ""
    raw_pins = stored.get("pinned_project_ids")
    pins: list[str] = []
    for pid in raw_pins if isinstance(raw_pins, list) else ():
        if isinstance(pid, str) and pid and pid not in pins and _starts_new_work(store, pid):
            pins.append(pid)
    return {"default_project_id": default, "pinned_project_ids": pins}


def _project_refusal(store: HierarchyStore, pid: str, what: str) -> web.Response | None:
    """Why *pid* cannot be *what* (the default, or a pin), or None when it can."""
    try:
        project = store.get_project(pid)
    except UnsafeRecordId:
        return json_error("invalid_id", status=400)
    if project is None:
        return json_error("project_not_found", message=f"no project {pid!r}", status=400)
    if project.status == "archived":
        return json_error(
            "project_archived",
            message=f"{project.name!r} is archived. Restore it before making it {what}.",
            status=409,
        )
    return None


def _wanted_pins(body: dict[str, Any]) -> list[str]:
    """The body's ``pinned_project_ids``: a list of ids, in order, a repeat dropped."""
    raw = body["pinned_project_ids"]
    if not isinstance(raw, list):
        raise RequestValidationError(
            "field_not_a_list", "pinned_project_ids must be a list of project ids."
        )
    pins: list[str] = []
    for pid in raw:
        if not isinstance(pid, str) or not pid.strip():
            raise RequestValidationError(
                "field_not_a_string", "each of pinned_project_ids must be a project id."
            )
        if pid.strip() not in pins:
            pins.append(pid.strip())
    return pins


def _kept_archived_pins(store: HierarchyStore, stored: Any, wanted: list[str]) -> list[str]:
    """*wanted*, with each stored pin that names an archived project and is not in it put back at
    its stored place (or the end). The read hides an archived pin and a page writes back the list
    it read, so without this any pin change while a project is archived would unpin it for good.
    A stored id that names no project drops, as the read drops it."""
    kept = list(wanted)
    for at, pid in enumerate(stored if isinstance(stored, list) else ()):
        if not isinstance(pid, str) or not pid or pid in kept:
            continue
        try:
            project = store.get_project(pid)
        except UnsafeRecordId:
            continue
        if project is not None and project.status == "archived":
            kept.insert(min(at, len(kept)), pid)
    return kept


async def api_projects_settings_get(request: web.Request) -> web.Response:
    """GET /api/projects/settings: the default project (`""` when none) and the pins, in order."""
    now = await asyncio.to_thread(_project_settings, _store())
    return web.json_response(
        {
            "default_project_id": now["default_project_id"],
            "pinned_project_ids": now["pinned_project_ids"],
        }
    )


async def api_projects_settings_put(request: web.Request) -> web.Response:
    """PUT /api/projects/settings: set the default project, the pins, or both.

    Either key alone is a whole request and leaves the other as it was. `""` or null clears
    the default; `[]` clears the pins the read shows; an archived project's pin stays for its
    restore (:func:`_kept_archived_pins`).
    """
    from personalclaw.providers.entity_routes import (
        _load_entity_settings,
        _save_entity_settings,
    )

    body = await json_object_body(request)
    if "default_project_id" not in body and "pinned_project_ids" not in body:
        # An empty body is not a request to clear: a client that sends nothing must not wipe
        # the user's choice. Clearing is an explicit "" or [].
        return json_error(
            "field_required",
            message='default_project_id or pinned_project_ids is required ("" or [] clears).',
            status=400,
        )
    changes: dict[str, Any] = {}
    store = _store()
    if "default_project_id" in body:
        wanted = string_field(body, "default_project_id")
        refusal = wanted and _project_refusal(store, wanted, "the default")
        if refusal:
            return refusal
        changes["default_project_id"] = wanted
    if "pinned_project_ids" in body:
        pins = _wanted_pins(body)
        for pid in pins:
            refusal = _project_refusal(store, pid, "a pin")
            if refusal:
                return refusal
        changes["pinned_project_ids"] = pins

    # Read and write with no await between, so two PUTs, one per key, cannot lose either.
    stored = _load_entity_settings(_PROJECT_SETTINGS_ENTITY) or {}
    if "pinned_project_ids" in changes:
        changes["pinned_project_ids"] = _kept_archived_pins(
            store, stored.get("pinned_project_ids"), changes["pinned_project_ids"]
        )
    _save_entity_settings(_PROJECT_SETTINGS_ENTITY, {**stored, **changes})
    now = await asyncio.to_thread(_project_settings, store)
    return web.json_response(
        {
            "default_project_id": now["default_project_id"],
            "pinned_project_ids": now["pinned_project_ids"],
        }
    )


async def api_projects_linked(request: web.Request) -> web.Response:
    """GET /api/projects/{project_id}/linked — the work units scoped under this
    project: Goal Loops (loop.project_id) + Code projects (code.tasks_project_id).
    Read-only summaries (id/name/status) so the Projects detail page can show the
    integration — everything the user does on one effort, in one place.

    Also carries the project's ARTIFACTS and its run-written KNOWLEDGE — the two "what did
    work on this project leave behind" surfaces. What is in the project is the library's one
    rule (:mod:`personalclaw.project_items`), so this and ``GET /api/library?project=`` list the
    same things: a loop by its one project, an artifact by its own id before its loop's tag, and
    every knowledge item, uncapped."""
    pid = request.match_info["project_id"]
    if _store().get_project(pid) is None:
        return web.json_response({"error": "not found"}, status=404)

    from personalclaw import project_items

    projects = project_items.read_projects()
    loops: list[dict] = []
    code: list[dict] = []
    try:
        from personalclaw.loop import store as loop_store

        for lp in loop_store.list_all():
            if projects.loops.get(lp.id, "") != pid:
                continue
            # error_message lets the FE distinguish a genuine 'complete' from a
            # budget-exhausted finish (→ "Ended early"), matching the list + cockpit.
            row = {
                "id": lp.id,
                "name": lp.name or lp.task[:60],
                "status": lp.status,
                "kind": lp.kind,
                "error_message": lp.error_message or None,
            }
            (code if lp.kind == "code" else loops).append(row)
    except Exception:
        pass

    artifacts: list[dict] = []
    try:
        from personalclaw.artifacts.registry import get_provider

        prov = get_provider()
        if prov is not None:
            # Two linkage generations coexist (#639). New artifacts carry project_id
            # (artifact_save stamps the turn's bound Project). But the loop
            # deliverable convention predates that stamp: those artifacts carry a
            # `loop:<id>` tag and an EMPTY project_id — and they are exactly the
            # artifacts a project's inventory exists to show (the deliverables of
            # its loops). The rule reads both, and an artifact's own id wins over its tag.
            for a in project_items.project_artifacts(prov, pid, projects):
                artifacts.append({"slug": a.slug, "name": a.name, "kind": a.kind})
    except Exception:
        pass

    # Run-written KNOWLEDGE scoped to this project: items a run in
    # this project persisted, plus other projects' items whose `sharing_policy` is `shared`
    # (carrying `source_project` so the view can say where they came from). Another project's
    # PRIVATE items never appear — that filter is the whole point of the policy field.
    # Best-effort, like every other section here: no knowledge store, no section.
    knowledge: list[dict] = []
    try:
        from personalclaw.knowledge import project_scope
        from personalclaw.knowledge.store import KnowledgeStore, knowledge_db_path

        knowledge = project_scope.project_items(
            KnowledgeStore(db_path=str(knowledge_db_path())), project_id=pid, limit=None
        )
    except Exception:
        pass

    # Project-bound CHATS (manual sessions scoped to this project) — the vision frames
    # chats as first-class project work ("launch a new loop OR chat about it"), so the
    # detail page can list + resume them, not just loops. Worker sessions (loop-*) are
    # excluded — they already surface as loops above. Best-effort.
    chats: list[dict] = []
    try:
        state = request.app["state"]
        for s in state._sessions.values():
            if getattr(s, "project_id", "") != pid:
                continue
            if str(getattr(s, "_app", "") or ""):
                continue  # worker session (loop/code/campaign) — listed as a loop, not a chat
            chats.append(
                {
                    "key": s.key,
                    "title": getattr(s, "title", "") or s.key,
                    # What its turn is doing, as the chat list serves it: its last phase frame.
                    "run_state": s.run_state,
                }
            )
    except Exception:
        pass
    # And the ones kept only on disk: every chat, after a restart with `restore_sessions` off. At
    # rest, as the chat list serves them (`DashboardState.idle_run_state`).
    state = request.app.get("state")
    at_rest = getattr(state, "idle_run_state", None)
    for chat in await asyncio.to_thread(_project_chats_on_disk, state, pid):
        chats.append({**chat, "run_state": at_rest(chat["key"]) if callable(at_rest) else None})

    return web.json_response(
        {
            "loops": loops,
            "code": code,
            "artifacts": artifacts,
            "chats": chats,
            "knowledge": knowledge,
        }
    )


# ── Work board ──


#: loop.status → the board's own vocabulary. A run and a legacy loop answer the same
#: question on one board, so both project onto `BoardState` here rather than each surface
#: inventing a mapping. An unmapped status degrades to WORKING (visible, not hidden) —
#: never DONE, which would drop live work off the board.
_LOOP_STATE = {
    "running": containers.BoardState.WORKING,
    "intake": containers.BoardState.WORKING,
    "planning": containers.BoardState.WORKING,
    "review": containers.BoardState.REVIEW,
    "ready": containers.BoardState.QUEUED,
    "paused": containers.BoardState.SUSPENDED,
    "blocked": containers.BoardState.NEEDS_INPUT,
    "stagnant": containers.BoardState.NEEDS_INPUT,
    "needs_input": containers.BoardState.NEEDS_INPUT,
    "complete": containers.BoardState.DONE,
    "stopped": containers.BoardState.DONE,
    "failed": containers.BoardState.DONE,
}

#: task.status → the board's vocabulary. Same contract as `_LOOP_STATE`.
_TASK_STATE = {
    "in_progress": containers.BoardState.WORKING,
    "blocked": containers.BoardState.NEEDS_INPUT,
    "done": containers.BoardState.DONE,
    "cancelled": containers.BoardState.DONE,
    "skipped": containers.BoardState.DONE,
    "open": containers.BoardState.QUEUED,
}

#: How a `DONE` row from each source ended (`containers.BoardOutcome`). Keyed by exactly the
#: statuses the two maps above send to `DONE`, so a row filed there always says how it got there.
_TASK_OUTCOME = {
    "done": containers.BoardOutcome.COMPLETED,
    "cancelled": containers.BoardOutcome.CANCELLED,
    "skipped": containers.BoardOutcome.SKIPPED,
}
_LOOP_OUTCOME = {
    "complete": containers.BoardOutcome.COMPLETED,
    "stopped": containers.BoardOutcome.STOPPED,
    "failed": containers.BoardOutcome.FAILED,
}


def _loop_outcome(status: str, stop_reason: str) -> containers.BoardOutcome | None:
    """A loop's ending. A `complete` loop whose `stop_reason` names a ceiling rather than `done`
    ended early — the rule `lib/loopStatus.effectiveLoopStatus` applies on every other surface."""
    outcome = _LOOP_OUTCOME.get(status)
    if outcome is containers.BoardOutcome.COMPLETED and stop_reason not in ("", "done"):
        return containers.BoardOutcome.ENDED_EARLY
    return outcome


def _as_board_row(d: dict) -> containers.BoardRow:
    """Rebuild a `BoardRow` from its dict form, for the flatten→group pass.

    `collect_sections` hands back plain dicts (one source, one section, isolated), so the
    board grouping re-lifts the OK rows into `BoardRow` to reuse `group_board`'s ordering
    and attention arithmetic rather than duplicating it per surface.
    """
    claim_raw = d.get("claim")
    claim = None
    if isinstance(claim_raw, dict):
        claim = containers.Claim(
            holder=str(claim_raw.get("holder", "") or ""),
            expires_at=float(claim_raw.get("expires_at", 0.0) or 0.0),
            taken_at=float(claim_raw.get("taken_at", 0.0) or 0.0),
            renewals=int(claim_raw.get("renewals", 0) or 0),
        )
    try:
        state = containers.BoardState(str(d.get("state", "") or ""))
    except ValueError:
        state = containers.BoardState.WORKING
    raw_outcome = str(d.get("outcome", "") or "")
    try:
        outcome = containers.BoardOutcome(raw_outcome) if raw_outcome else None
    except ValueError:
        outcome = None
    return containers.BoardRow(
        run_id=str(d.get("run_id", "") or ""),
        title=str(d.get("title", "") or ""),
        state=state,
        origin=str(d.get("origin", "") or ""),
        project_id=str(d.get("project_id", "") or ""),
        claim=claim,
        collapsed=bool(d.get("collapsed", False)),
        attention=bool(d.get("attention", False)),
        resumable=bool(d.get("resumable", False)),
        outcome=outcome,
        source=str(d.get("source", "") or "run"),
        kind=str(d.get("kind", "") or ""),
        updated_at=str(d.get("updated_at", "") or ""),
    )


def _stamp(epoch: float | None) -> str:
    """An epoch time in the spelling the run and task stores write; `""` for none."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch)) if epoch else ""


def _loop_changed_at(lp: Any) -> str:
    """When a loop last did something: its newest cycle, else the newest of when it completed,
    started or was created. The times the sidebar starts from for the same loop (`useThreads`,
    `activeAt`); before a first cycle the sidebar also counts its workers' turns, which this
    does not read."""
    from personalclaw.loop import files as loop_files

    try:
        _, last_cycle = loop_files.findings_and_last_cycle(lp.id)
    except Exception:  # noqa: BLE001 - a ledger that cannot be read leaves the stored times
        logger.debug("loop ledger unreadable for %s", lp.id, exc_info=True)
        last_cycle = None
    stored = [t for t in (lp.completed_at, lp.started_at, lp.created_at) if t]
    return _stamp(last_cycle or (max(stored) if stored else None))


def _run_rows(pid: str, now: float) -> list[dict]:
    """Workflow runs bound to this project, as board-row dicts with their live claim.

    A run started as a loop says when its newest cycle ended, as a loop's row does
    (:func:`_loop_changed_at`, `loop_view.last_cycle_at`), else when its stamps say."""
    from personalclaw.workflows import loop_view

    runs, _ = run_store.list_runs(project_id=pid, limit=500)
    rows: list[dict] = []
    for r in runs:
        row = containers.board_row(r, claim_record=leases.read_claim(r.id), now=now).to_dict()
        if r.loop_kind:
            try:
                cycled = loop_view.last_cycle_at(r)
            except Exception:  # noqa: BLE001 - a ledger that cannot be read leaves the stamps
                logger.debug("run ledger unreadable for %s", r.id, exc_info=True)
                cycled = None
            if cycled:
                row["updated_at"] = _stamp(cycled)
        rows.append(row)
    return rows


def _loop_rows(pid: str, listed: list | None = None) -> list[dict]:
    """Legacy Goal/Code loops under this project, adapted to the board-row shape.

    Loops predate the run engine and have their own store; they are still work the user
    is running, so they share the board. Origin `manual` (a user launched them) so they
    are never collapsed as machine noise. The loops go into *listed* once every row is made,
    so the tasks source leaves out only the steps of loops whose rows are on the board.
    """
    from personalclaw.loop import store as loop_store

    loops = loop_store.list_for_project(pid)
    rows: list[dict] = []
    for lp in loops:
        state = _LOOP_STATE.get(str(lp.status), containers.BoardState.WORKING)
        # Masked as the Loops page masks the same name and task (`loop.store._redact_loop`), and
        # before the task is cut short, so a cut cannot leave half a key the screen misses.
        title = redact_for_display(lp.name) if lp.name else redact_for_display(lp.task or "")[:60]
        rows.append(
            containers.BoardRow(
                run_id=lp.id,
                title=title or "(unnamed loop)",
                state=state,
                origin="manual",
                project_id=pid,
                resumable=state is containers.BoardState.SUSPENDED,
                attention=state is containers.BoardState.NEEDS_INPUT,
                outcome=_loop_outcome(str(lp.status), str(lp.stop_reason or "")),
                source="loop",
                kind=str(lp.kind or ""),
                updated_at=_loop_changed_at(lp),
            ).to_dict()
        )
    if listed is not None:
        listed.extend(loops)
    return rows


def _task_rows(tasks: list, pid: str, steps: tuple[set[str], set[str]] | None = None) -> list[dict]:
    """Standalone tasks under this project, adapted to the board-row shape.

    A task bound to a run (`workflow_binding`) is already surfaced by the run source, so it
    is skipped here — two rows for one unit of work is a board that double-counts. So is a step
    of a loop on this board (``steps``, `tasks_link.loop_steps`: a task in one of its phase lists,
    or one of its linked sub-goals): the loop's row stands for it.
    """
    lists, linked = steps or (set(), set())
    rows: list[dict] = []
    for t in tasks:
        if getattr(t, "workflow_binding", None) is not None:
            continue
        if (getattr(t, "task_list_id", "") or "") in lists or getattr(t, "id", "") in linked:
            continue
        status = getattr(getattr(t, "status", None), "value", "") or ""
        state = _TASK_STATE.get(status, containers.BoardState.QUEUED)
        rows.append(
            containers.BoardRow(
                run_id=getattr(t, "id", "") or "",
                title=getattr(t, "title", "") or "(untitled task)",
                state=state,
                origin="task",
                project_id=pid,
                attention=state is containers.BoardState.NEEDS_INPUT,
                outcome=_TASK_OUTCOME.get(status),
                source="task",
                updated_at=str(getattr(t, "updated_at", "") or ""),
            ).to_dict()
        )
    return rows


async def api_projects_work(request: web.Request) -> web.Response:
    """GET /api/projects/{project_id}/work — the state-grouped Work board.

    One board over three heterogeneous sources — workflow runs, legacy loops, standalone
    tasks — each collected under its own try/except so a slow or broken source degrades
    ONE section rather than the whole first paint (`containers.collect_sections`). OK
    sections' rows are flattened and grouped by `containers.group_board`, which pins
    needs-input first and drops expired claims, so the board is truthful across a gateway
    kill. `completeness` tells the client a partially-failed board apart from a complete
    one; `sections` carries the per-source status the FE renders as a skeleton/degraded
    note.
    """
    store = _store()
    pid = request.match_info["project_id"]
    project = store.get_project(pid)
    if project is None:
        return web.json_response({"error": "not found"}, status=404)
    now = time.time()

    # Tasks are keyed by project NAME and read through an ASYNC provider, so they are
    # fetched HERE (in its own guard) and handed to `collect_sections` as a pre-fetched
    # list — a prefetch failure re-raises inside the source callable so that section still
    # records `status: "error"` rather than silently emptying.
    task_error: Exception | None = None
    tasks: list = []
    try:
        from personalclaw.tasks import registry as task_registry

        tasks, _ = await task_registry.collect_tasks(project=project.name)
    except Exception as exc:  # noqa: BLE001 — recorded as the tasks section's failure
        task_error = exc

    # The loops the loops source listed: only their steps leave the task rows, so a failed loops
    # section leaves its steps listed, and a list moved here keeps its tasks on this board.
    listed: list = []

    def _tasks_source() -> list[dict]:
        if task_error is not None:
            raise task_error
        from personalclaw.loop import tasks_link

        return _task_rows(tasks, pid, tasks_link.loop_steps(listed))

    sources = {
        "runs": lambda: _run_rows(pid, now),
        "loops": lambda: _loop_rows(pid, listed),
        "tasks": _tasks_source,
    }
    # Off the event loop, as GET /api/loops reads the same stores and ledgers: the sources are
    # disk reads (the run and loop stores, a ledger per loop) that would hold every other request.
    sections, completeness = await asyncio.to_thread(containers.collect_sections, sources, now=now)

    ok_rows: list[containers.BoardRow] = []
    for section in sections:
        if section.get("status") == "ok":
            ok_rows.extend(_as_board_row(d) for d in section.get("items") or [])
    board = containers.group_board(ok_rows)

    return web.json_response(
        {
            "board": board,
            "sections": sections,
            "completeness": completeness.value,
            "attention": containers.attention_count(ok_rows),
            "loadedAt": now,
        }
    )


async def _claim_body(request: web.Request) -> tuple[str, str]:
    """The `{target_id, holder}` a claim/release POST must carry.

    No longer a body reader: it reads through :func:`json_object_body` and asks
    :func:`require_string` for each field, so its three hand-rolled refusals (one
    ``invalid_json`` envelope, two bare ``{"error": str}`` bodies that no envelope rail
    covers) collapse into the shared ones and the `tuple | Response` return — which every
    caller had to `isinstance`-check — becomes a plain tuple.

    ``target_id`` and ``holder`` are refused SEPARATELY rather than by the old
    ``not target_id or not holder``, because "target_id and holder are required" does not
    tell a caller which of the two it got wrong.
    """
    body = await json_object_body(request)
    return require_string(body, "target_id"), require_string(body, "holder")


async def api_projects_work_claim(request: web.Request) -> web.Response:
    """POST /api/projects/{project_id}/work/claim — take a TTL'd claim on one board row.

    Delegates to the flock-guarded `leases.acquire_claim`. A refusal (someone else holds
    it, or the flock is contended) is a normal 200 outcome the board renders, not an error
    — `granted:false` with the reason, so the caller can show why.
    """
    if _store().get_project(request.match_info["project_id"]) is None:
        return web.json_response({"error": "not found"}, status=404)
    target_id, holder = await _claim_body(request)
    granted, reason = leases.acquire_claim(target_id, holder, ttl=_CLAIM_TTL_SECS)
    return web.json_response(
        {
            "granted": granted is not None,
            "claim": granted.to_dict() if granted else None,
            "reason": reason,
        }
    )


async def api_projects_work_release(request: web.Request) -> web.Response:
    """POST /api/projects/{project_id}/work/release — release a claim you hold.

    Only the holder may release; a foreign claim is returned unchanged with the reason.
    """
    if _store().get_project(request.match_info["project_id"]) is None:
        return web.json_response({"error": "not found"}, status=404)
    target_id, holder = await _claim_body(request)
    remaining, reason = leases.release_claim(target_id, holder)
    return web.json_response(
        {
            "released": remaining is None and not reason,
            "claim": remaining.to_dict() if remaining else None,
            "reason": reason,
        }
    )


async def api_projects_update(request: web.Request) -> web.Response:
    """PUT /api/projects/{project_id}

    A body carrying ``agent_instructions_template`` replaces that whole text, so it names the
    revision the read reported for it (``revisions.agent_instructions_template``) in
    ``If-Match``; a stale one is refused with ``409 stale_write`` and nothing is written.

    No app reaches this, whatever its manifest declares (``apps/permissions.ROUTE_AUTHZ``): the
    brief and instructions are what the project's sessions are given, and the folder is where they
    work."""
    body = await json_object_body(request)
    rejected = _unwritable_field(body, _PROJECT_UPDATABLE)
    if rejected is not None:
        return web.json_response({"error": f"'{rejected}' is not an updatable field"}, status=400)
    # The create door's rule, re-asked on every string field the caller actually sent
    # (#456). MISSING = omitted = leave it alone, so a PUT stays a partial write.
    _revalidate_strings(body, _PROJECT_NON_BLANK, _PROJECT_NULLABLE)
    # And the one boolean, a JSON true or false: the store's `bool()` reads "false" as true.
    if (name_locked := optional_bool(body, "name_locked")) is not MISSING:
        body["name_locked"] = name_locked
    if "workspace_dir" in body:
        refusal = _workspace_refusal(string_field(body, "workspace_dir"))
        if refusal is not None:
            return refusal
    store = _store()
    pid = request.match_info["project_id"]
    current = store.get_project(pid) if _TEMPLATE_FIELD in body else None
    if current is not None:
        # 🔴 THE INSTRUCTIONS ARE REPLACED ONLY OVER THE COPY THEY WERE BUILT FROM. Accepting a
        # learning proposal appends an instruction to this text
        # (`learning.project_context_review._install_instruction`), and the judge-guidance dialog
        # saves the whole text it opened with — so an accept that landed while the dialog was
        # open was erased by its Save. Nothing is awaited between this check and the write; a
        # project that does not exist is the store's `not found` below.
        stale = stale_write_refusal(
            request,
            current.agent_instructions_template,
            what=f"the agent instructions of the project {current.name!r}",
        )
        if stale is not None:
            return stale
    if (
        "name" in body
        or bool_field(body, "name_locked", default=False)
        or str(body.get("brief") or "").strip()
    ):
        # The owner named it or wrote what it is for: it is theirs now, not the loop's it was made
        # for, and it leaves the "Made for goal loops" fold.
        body["made_for"] = None
    try:
        project = store.update_project(pid, **body)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    if not project:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response({**_project_payload(store, project), **_project_folder(project)})


def _bound_work_counts(pid: str) -> tuple[int, int]:
    """(loops, code) count still bound to this project — so deleting it doesn't
    silently orphan live work (and yank its worktrees out from under git)."""
    loops = code = 0
    try:
        from personalclaw.loop import store as loop_store

        for lp in loop_store.list_all():
            if pid not in (lp.project_id, lp.tasks_project_id):
                continue
            if lp.kind == "code":
                code += 1
            else:
                loops += 1
    except Exception:
        pass
    return loops, code


def _bound_chat_sessions(state, pid: str) -> list:
    """The live project-bound CHAT sessions for a project (manual sessions with
    project_id==pid and no _app — worker/loop sessions are excluded; they're counted
    as loops). Returns the session objects so the caller can count them for the
    delete-guard AND unbind them on force-delete. Best-effort; [] on any failure."""
    out: list = []
    try:
        for s in (getattr(state, "_sessions", {}) or {}).values():
            if getattr(s, "project_id", "") != pid:
                continue
            if str(getattr(s, "_app", "") or ""):
                continue  # worker/loop/campaign session — surfaced as a loop, not a chat
            out.append(s)
    except Exception:
        logger.debug("bound-chat scan failed for %s", pid, exc_info=True)
    return out


def _project_chats_on_disk(state, pid: str) -> list[dict]:
    """The project's chats kept only on disk, ``{key, title}`` each, as the chat list reads them:
    each record whose meta names *pid*, of a chat of the owner's (a worker's or an app's has an
    origin tag and is not a chat of the project's, as a held one is not), neither closed nor
    temporary, and not one the gateway holds, which is read live. Call off the event loop: it
    lists every record. Best-effort; [] on any failure."""
    log = getattr(state, "conversation_log", None) if state is not None else None
    if log is None or not pid:
        return []
    held = set(getattr(state, "_sessions", {}) or {})
    try:
        listed = log.list_sessions_with_metadata()
    except Exception:
        logger.warning("project %s: the chats on disk could not be listed", pid, exc_info=True)
        return []
    out: list[dict] = []
    for entry, meta in listed:
        if meta.get("project_id") != pid or meta.get("app") or meta.get("closed"):
            continue
        if meta.get("memory_mode") in ("incognito", "temporary"):
            continue
        key = str(meta.get(RECORDED_KEY) or entry.get("key") or "")
        name = next((key[len(p) :] for p in ("dashboard:", "dashboard_") if key.startswith(p)), "")
        if name and name not in held:
            held.add(name)
            out.append({"key": name, "title": entry.get("title") or name})
    return out


def _unbind_bound_chats(state, pid: str) -> int:
    """Detach project-bound chats from a project being force-deleted: clear their
    project_id so they don't dangle (preamble/context-dir grant would resolve a gone
    project). Chats are the USER'S conversations — we unbind, never delete them."""
    n = 0
    for s in _bound_chat_sessions(state, pid):
        try:
            s.project_id = ""
            n += 1
        except Exception:
            logger.debug("unbind chat %s failed", getattr(s, "key", "?"), exc_info=True)
    return n


def _unbind_held_sessions(state, pid: str) -> int:
    """Clear the project from every session the gateway holds that still names a deleted project:
    a chat bound while the delete ran, and an app's, a channel's or a worker's, which the guard
    does not count. A held session writes its project back to its record at its next save, so
    each is cleared before the records are. Best-effort; returns how many were cleared."""
    n = 0
    try:
        held = list((getattr(state, "_sessions", {}) or {}).values())
    except Exception:
        logger.debug("delete-project: the held sessions could not be read", exc_info=True)
        return 0
    for s in held:
        if getattr(s, "project_id", "") != pid:
            continue
        try:
            s.project_id = ""
            n += 1
        except Exception:
            logger.debug("unbind session %s failed", getattr(s, "key", "?"), exc_info=True)
    return n


def _unbind_chats_on_disk(state, pid: str) -> int:
    """Clear the project from every chat record on disk that names a deleted project, the held
    chats' among them, so a chat kept only on disk no longer names it, and a held one does not
    take the binding back from its record on a restart. Its transcript is left as it is
    (``ConversationLog.update_metadata``). Call off the event loop: it lists every record.
    Best-effort; returns how many were cleared."""
    log = getattr(state, "conversation_log", None) if state is not None else None
    if log is None or not pid:
        return 0
    n = 0
    try:
        listed = log.list_sessions_with_metadata()
    except Exception:
        logger.warning("delete-project: the chats on disk could not be listed", exc_info=True)
        return 0
    for entry, meta in listed:
        if meta.get("project_id") != pid:
            continue
        key = str(entry.get("key") or "")
        try:
            log.update_metadata(key, {}, drop=("project_id",))
            n += 1
        except Exception:
            logger.warning(
                "delete-project: the chat on disk %s still names the project", key, exc_info=True
            )
    return n


async def _teardown_bound_loops(pid: str, state: Any) -> None:
    """Tear down every loop scoped under a project being force-deleted: stop the worker and
    its turn in flight + clean its git worktrees/branches + delete the loop row. Without this,
    force-delete rmtree'd the project dir but left bound loops orphaned — workers still running,
    their tasks_project_id pointing at a deleted project, and `.worktrees/`/`pclaw/task-*`
    branches littering the user's repo (the exact harm the 409 guard warns about, done
    anyway on force). ``state`` may be None (a task-only app), which halts no turns. Best-effort
    per loop; never raises."""
    try:
        from personalclaw.loop import manager as loop_manager
        from personalclaw.loop import store as loop_store
        from personalclaw.triggers.nudge import get_instance

        svc = get_instance()
        bound = [
            lp.id for lp in loop_store.list_all() if pid in (lp.project_id, lp.tasks_project_id)
        ]
        for lid in bound:
            try:
                if svc is not None:
                    await loop_manager.teardown_for_delete(state, svc, lid)
                loop_store.delete(lid)
            except Exception:
                logger.debug("force-delete: teardown of bound loop %s failed", lid, exc_info=True)
    except Exception:
        logger.debug("force-delete: bound-loop teardown sweep failed for %s", pid, exc_info=True)


#: How many of the tasks in its way a refused delete names.
_NAMED_IN_THE_WAY = 3

#: Why a project wasn't deleted whose tasks nobody could look at, before or after they were deleted.
_TASKS_NOT_READ = (
    "PersonalClaw couldn't read this project's tasks, so the project is still here. Try again."
)


def _still_here(left: list[str]) -> str:
    """Why a project wasn't deleted: *left*, the titles of its tasks that couldn't be."""
    if len(left) == 1:
        return f"The task '{left[0]}' couldn't be deleted, so the project is still here. Try again."
    named = [f"'{title}'" for title in left[:_NAMED_IN_THE_WAY]]
    more = len(left) - len(named)
    last = f"{more} more" if more else named.pop()
    return (
        f"{len(left)} of its tasks couldn't be deleted, so the project is still here: "
        f"{', '.join(named)} and {last}. Try again."
    )


async def api_projects_delete(request: web.Request) -> web.Response:
    """DELETE /api/projects/{project_id}[?force=true]

    Refuses (409) to delete a project that still has bound Goal Loops / Code
    projects — deleting would orphan that live work and rmtree its worktrees out
    from under git. The caller confirms + retries with ?force=true to delete anyway."""
    pid = request.match_info["project_id"]
    state = request.app.get("state")  # may be absent in task-only test apps → no chats
    force = request.query.get("force") in ("1", "true", "yes")
    asked_for = _store().get_project(pid)
    if asked_for is not None:
        # Before anything of it is looked for or touched, with force too: a refused delete leaves
        # its loops, its chats and its tasks as they are.
        try:
            _store().refuse_a_built_in(asked_for)
        except ValueError as e:
            return json_error("invalid_request", message=str(e), status=400)
    if not force:
        loops, code = _bound_work_counts(pid)
        chats = len(_bound_chat_sessions(state, pid))
        chats += len(await asyncio.to_thread(_project_chats_on_disk, state, pid))
        if loops or code or chats:
            # Chats are first-class project work (surfaced in /linked), so deleting a
            # project with active project-bound chats must warn too — else they silently
            # dangle (project_id → a gone project; preamble/context-dir grant break).
            return web.json_response(
                {
                    "error": "project has bound work",
                    "loops": loops,
                    "code": code,
                    "chats": chats,
                },
                status=409,
            )
    else:
        # Force-delete: tear down the bound loops FIRST (stop workers + clean worktrees +
        # delete rows) so they aren't orphaned, then UNBIND the project-bound chats (clear
        # their project_id) — chats are the user's conversations, detached not destroyed.
        await _teardown_bound_loops(pid, state)
        _unbind_bound_chats(state, pid)
    # Cascade the project's TASKS before the project + its lists are dropped. `delete_project`
    # removes the task LISTS but the task rows live in the native task
    # provider, keyed by task_list_id — so without this they'd survive pointing at dead list ids
    # with a blanked project label, unreachable from every scoped view (#457). Resolve by project
    # NAME (the provider's stable key) BEFORE delete_project, because the derive-label lookup the
    # provider uses to answer `project=` reads the very lists we're about to unlink. Tasks are
    # project content, not live work needing a teardown handshake (that's loops). One that can't be
    # deleted keeps the project: gone, it would leave that task where nobody finds it, while the
    # page had promised that every one is deleted.
    # The delete loop itself is shared with the task-list door below (`_cascade_delete_tasks`),
    # so the two cascades are ONE mechanism rather than two that happen to agree; only the
    # question "which tasks are doomed" differs, and each door answers it from the key it can
    # still resolve at that moment.
    _proj = _store().get_project(pid)
    try:
        if _proj is not None:
            left: list[str] = []
            try:
                from personalclaw.tasks import registry as task_registry

                # Ours on their own first, since `collect_tasks` answers none for a list that
                # can't be read.
                await task_registry.own_tasks(_proj.name)
                doomed, _ = await task_registry.collect_tasks(project=_proj.name)
                await _cascade_delete_tasks([t.id for t in doomed])
                # Asked again, not counted: what is still there is what failed. Our own tasks only,
                # since one an app lists without letting us delete it stays with that app.
                left = [t.title for t in await task_registry.own_tasks(_proj.name)]
            except Exception:
                logger.warning("delete-project: the tasks of %s can't be read", pid, exc_info=True)
                raise ValueError(_TASKS_NOT_READ) from None
            if left:
                raise ValueError(_still_here(left))
        deleted = _store().delete_project(pid)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    if not deleted:
        return web.json_response({"error": "not found"}, status=404)
    # The project is gone, on either path, so no chat names it any more: every session the
    # gateway holds first (each writes its project back at its next save), then every record kept
    # on disk, the held chats' too, so a restart binds none again. Transcripts are left as they
    # are. A refused delete (the 409 above, or the store's 400 or 404) clears no record here.
    _unbind_held_sessions(state, pid)
    await asyncio.to_thread(_unbind_chats_on_disk, state, pid)
    return web.json_response({"ok": True})


# ── Task lists ──


async def _task_list_task_counts() -> dict[str, int] | None:
    """``{task_list_id: task count}`` from ONE aggregation, or ``None`` when it cannot be computed.

    ``None`` rather than an empty map is the load-bearing part. The project hub renders the count
    badge only when the field IS a number, so omitting it hides the badge — whereas a ``0`` would
    assert "this list is empty", which is the fabricate-a-value mistake rather than a missing
    reading. Counting is best-effort decoration on an endpoint whose real job is the lists
    themselves, so a provider failure must not fail the request.

    One aggregation, not one per list: the six existing call sites of ``list_all_tasks`` each pass
    a single ``task_list_id``, and doing that per row would re-scan every provider N times.
    Inherits that helper's ceiling of 500 tasks per provider, the same ceiling those callers live
    with.
    """
    try:
        from personalclaw.tasks import registry

        tasks, _ = await registry.list_all_tasks(limit=100_000)
    except Exception:
        logger.warning("task-list counts unavailable; omitting the field", exc_info=True)
        return None
    counts: dict[str, int] = {}
    for t in tasks:
        key = getattr(t, "task_list_id", "") or ""
        if key:
            counts[key] = counts.get(key, 0) + 1
    return counts


def _task_list_payload(tl, counts: dict[str, int] | None, loop_lists: dict[str, str]) -> dict:
    """Serialize a task list, enriched with ``task_count`` when it is known, and ``loop_id``.

    The hub's badge has read ``task_count`` since the initial public commit while NO endpoint ever
    emitted it, so it could never render (#514) — the sibling project row does the same thing
    correctly with ``task_list_count``. This is the missing emitter, not a new field.

    ``loop_id`` names the loop whose phase list this is (`tasks_link.phase_list_loops`), ``""``
    for any other list, the goal loops' shared Sub-goals list included, so a project can show a
    loop's steps inside the loop rather than as its own tasks.
    """
    d = tl.to_dict()
    if counts is not None:
        d["task_count"] = counts.get(tl.id, 0)
    d["loop_id"] = loop_lists.get(tl.id, "")
    return d


async def api_task_lists_list(request: web.Request) -> web.Response:
    """GET /api/task-lists?project_id=…"""
    from personalclaw.loop import tasks_link

    project_id = request.query.get("project_id")
    lists = _store().list_task_lists(project_id=project_id)
    counts = await _task_list_task_counts()
    loop_lists = await asyncio.to_thread(tasks_link.phase_list_loops)
    return web.json_response(
        {"task_lists": [_task_list_payload(tl, counts, loop_lists) for tl in lists]}
    )


async def api_task_lists_create(request: web.Request) -> web.Response:
    """POST /api/task-lists"""
    body = await json_object_body(request)
    try:
        tl = _store().create_task_list(
            name=require_string(body, "name"),
            project_id=string_field(body, "project_id"),
            project_name=string_field(body, "project_name"),
            repeatable=bool_field(body, "repeatable", default=False),
            agent_instructions_template=string_field(
                body, "agent_instructions_template", strip=False
            ),
        )
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response(tl.to_dict(), status=201)


async def api_task_lists_get(request: web.Request) -> web.Response:
    """GET /api/task-lists/{list_id}"""
    tl = _store().get_task_list(request.match_info["list_id"])
    if not tl:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response(tl.to_dict())


async def api_task_lists_update(request: web.Request) -> web.Response:
    """PUT /api/task-lists/{list_id}"""
    body = await json_object_body(request)
    rejected = _unwritable_field(body, _TASK_LIST_UPDATABLE)
    if rejected is not None:
        return web.json_response({"error": f"'{rejected}' is not an updatable field"}, status=400)
    _revalidate_strings(body, _TASK_LIST_NON_BLANK, _TASK_LIST_NULLABLE)
    try:
        tl = _store().update_task_list(request.match_info["list_id"], **body)
    except ValueError as e:
        return web.json_response({"error": str(e)}, status=400)
    if not tl:
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response(tl.to_dict())


async def api_task_lists_delete(request: web.Request) -> web.Response:
    """DELETE /api/task-lists/{list_id}

    Cascades the list's TASKS, the way ``api_projects_delete`` above already does and for
    the identical reason: the task rows live in the native provider keyed by
    ``task_list_id``, so a bare ``delete_task_list`` left them pointing at a dead list id
    with their derived ``project`` label blanked — the #457 orphan condition through the
    sibling door (#2976). The orphan then outlived the project delete too, because that
    cascade resolves doomed tasks by project NAME and this door had already blanked it.

    Resolved by ``task_list_id`` (the live FK) rather than by label, and BEFORE the list row
    goes: tasks are project content, not live work needing a teardown handshake (that is
    loops), so there is no 409/force arm here — a per-task failure is logged and never
    blocks the delete, matching the project cascade exactly.
    """
    list_id = request.match_info["list_id"]
    doomed = await _tasks_in_list(list_id)
    if not _store().delete_task_list(list_id):
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response({"ok": True, "deleted_tasks": await _cascade_delete_tasks(doomed)})


async def _tasks_in_list(list_id: str) -> list[str]:
    """The ids of the tasks a list owns. Never raises: a cascade that cannot enumerate must
    not block the delete, exactly as the project cascade's sweep does not."""
    try:
        from personalclaw.tasks import registry as task_registry

        tasks, _ = await task_registry.collect_tasks(task_list_id=list_id)
        return [t.id for t in tasks]
    except Exception:
        logger.debug("delete-task-list: task sweep failed for %s", list_id, exc_info=True)
        return []


async def _cascade_delete_tasks(task_ids: list[str]) -> int:
    """Delete each task, counting what went. Per-task failures are logged, never fatal."""
    from personalclaw.tasks import registry as task_registry

    gone = 0
    for tid in task_ids:
        try:
            if await task_registry.delete_task(tid):
                gone += 1
        except Exception:
            logger.debug("delete-task-list: task %s cascade delete failed", tid, exc_info=True)
    return gone


async def api_task_lists_reset(request: web.Request) -> web.Response:
    """POST /api/task-lists/{list_id}/reset — reset a Repeatable-project list so it can be run
    AGAIN: every task returns to its not-yet-run state. Which fields that clears, and which are
    deliberately preserved, is stated once in `task_reset_payload` — enumerating them here is
    what let the list drift from the code (the docstring named three fields, the handler wrote
    those same three, and `action_plan`'s per-step flags were in neither). Only allowed for
    lists under the Repeatable project, and only when every task is terminal.

    ``confirm: true`` is required. The two other guards here are about whether the reset is
    LEGAL (a Repeatable list, all tasks terminal), not about whether it was INTENDED, and this
    is the only path that empties ``execution_notes`` — the record of what was actually done on
    each task. Clearing that is unrecoverable and has no undo, so intent has to be stated. It is
    the same bar ``merge_items`` sets in the knowledge handlers for the same reason.

    A task a workflow run still owns (`managed(t)`) is deferred field-wise, not skipped or
    refused: `ENGINE_OWNED_FIELDS` stays with the run (the same reason `_RESET_PRESERVED` already
    holds back `done_criterion` and `workflow_binding`), while the user-owned reset — execution
    notes, blocked reason, and the item-wise plan/criteria flags — still applies. A whole-reset
    refusal would make one filed-in managed task permanently block the list, and a silent skip
    would drop the one thing only this route does: emptying that task's `execution_notes`.
    """
    from personalclaw.tasks import registry
    from personalclaw.tasks.models import REPEATABLE_PROJECT, TaskStatus, task_reset_payload
    from personalclaw.workflows.materialize import ENGINE_OWNED_FIELDS, managed

    body = await json_object_body(request)
    if not confirm_granted(body):
        return web.json_response(
            {
                "error": {
                    "code": "confirm_required",
                    "message": (
                        "reset clears execution notes and un-completes every exit criterion "
                        "— pass confirm: true"
                    ),
                }
            },
            status=400,
        )
    store = _store()
    list_id = request.match_info["list_id"]
    tl = store.get_task_list(list_id)
    if not tl:
        return web.json_response({"error": "not found"}, status=404)
    project = store.get_project(tl.project_id)
    if not project or project.name != REPEATABLE_PROJECT:
        return web.json_response(
            {"error": "only task lists under the Repeatable project can be reset"}, status=400
        )
    tasks, _ = await registry.collect_tasks(task_list_id=list_id)
    non_terminal = [t for t in tasks if t.status not in (TaskStatus.DONE, TaskStatus.CANCELLED)]
    if non_terminal:
        return web.json_response(
            {"error": "all tasks must be complete before the list can be reset"}, status=400
        )
    reset_ids = []
    partially_reset_ids = []
    for t in tasks:
        payload = task_reset_payload(t)
        if managed(t):
            for field in ENGINE_OWNED_FIELDS:
                payload.pop(field, None)
            partially_reset_ids.append(t.id)
        await registry.update_task(t.id, **payload)
        reset_ids.append(t.id)
    return web.json_response(
        {
            "ok": True,
            "reset_task_ids": reset_ids,
            "partially_reset_task_ids": partially_reset_ids,
        }
    )


async def api_projects_export(request: web.Request) -> web.Response:
    """GET /api/projects/{project_id}/export — download one project as a manifest ZIP.

    Serves the ARCHIVE, not a JSON summary: the point of the format is that the bytes travel to
    another machine. The plan's skip list and expected-credential names ride back in response
    HEADERS, because a user who is handed a file has no other way to learn that three credentials
    must be re-entered on the far side — and the values themselves are, by design, not in the file.

    `?passphrase=` encrypts client-side (AES-GCM). Optional and off by default: an encrypted archive
    is unreadable without the passphrase the user chose, which is a real way to lose a project.
    """
    from personalclaw.artifacts import registry as artifact_registry
    from personalclaw.config.loader import config_dir
    from personalclaw.workflows import project_archive as pa
    from personalclaw.workflows import store as wf_store

    pid = request.match_info["project_id"]
    store = _store()
    project = store.get_project(pid)
    if project is None:
        return web.json_response({"error": "not found"}, status=404)

    passphrase = request.query.get("passphrase", "")
    if passphrase and not pa.encryption_available():
        return web.json_response(
            {"error": "encryption needs the `cryptography` package, which this environment lacks"},
            status=400,
        )

    artifacts: list[dict] = []
    try:
        provider = artifact_registry.get_provider()
        if provider is not None:
            artifacts = [a.to_dict() for a in provider.list(project_id=pid)]
    except Exception:  # noqa: BLE001 — an export must not fail because one store is unreadable
        logger.warning("project export: artifact metadata unavailable for %s", pid)

    runs: list[dict] = []
    try:
        rows, _total = wf_store.list_runs(project_id=pid, limit=1000)
        runs = [r.to_dict() for r in rows]
    except Exception:  # noqa: BLE001
        logger.warning("project export: run digests unavailable for %s", pid)

    project_root = config_dir() / "projects" / pid
    try:
        raw, plan = await asyncio.to_thread(
            pa.export_project_archive,
            pid,
            project_root=project_root,
            project_name=project.name,
            artifacts=artifacts,
            runs=runs,
            passphrase=passphrase,
        )
    except pa.ArchiveRefused as exc:
        return web.json_response({"error": str(exc), "reason": exc.reason}, status=400)

    filename = pa.archive_filename(project.name, pid, encrypted=bool(passphrase))
    return web.Response(
        body=raw,
        content_type="application/zip",
        headers={
            "Content-Disposition": attachment_disposition(filename),
            "Content-Length": str(len(raw)),
            # The two decisions a user must act on, in headers a download can carry.
            "X-PersonalClaw-Entities": str(len(plan.entries)),
            "X-PersonalClaw-Skipped": str(len(plan.skipped)),
            "X-PersonalClaw-Secrets-Expected": ",".join(sorted(plan.secrets_present)),
        },
    )


async def api_projects_import(request: web.Request) -> web.Response:
    """POST /api/projects/import — import a project archive (multipart `file`).

    `?preview=1` plans without writing, which is the honest default for an archive that came from
    somewhere else: the user sees what will be accepted, what is refused and under which name it
    will land BEFORE anything touches the home.

    A name collision takes an `imported-N` slot; the existing project is the one thing an import
    must not damage.

    No app reaches this, whatever its manifest declares (``apps/permissions.ROUTE_AUTHZ``): the
    brief, instructions and overview an archive carries are what the new project's sessions are
    given.
    """
    from personalclaw.config.loader import config_dir
    from personalclaw.workflows import project_archive as pa

    upload, err = await _read_project_upload(request)
    if err is not None:
        return err
    assert upload is not None

    preview = request.query.get("preview", "") in ("1", "true", "yes")
    passphrase = request.query.get("passphrase", "")
    try:
        # Asked before the store is read: reading its projects makes the ones it starts with.
        pa.projects_folder(config_dir())
    except LinkInTheWay as link:
        upload.unlink(missing_ok=True)
        return _link_refusal(link)
    store = _store()
    existing = [p.name for p in store.list_projects()]

    try:
        plan, archive = await asyncio.to_thread(
            pa.read_archive_plan, upload, existing_names=existing, passphrase=passphrase
        )
    except pa.ArchiveRefused as exc:
        return web.json_response({"error": str(exc), "reason": exc.reason}, status=400)
    except pa.EncryptionUnavailable as exc:
        return web.json_response(
            {"error": str(exc), "reason": "encryption_unavailable"}, status=400
        )
    finally:
        upload.unlink(missing_ok=True)

    payload = plan.to_dict()
    payload["summary"] = _import_summary(plan, preview=preview)
    if preview:
        payload["preview"] = True
        return web.json_response(payload)

    if not plan.ok:
        return web.json_response(
            {**payload, "error": "the archive contributed nothing importable"}, status=400
        )

    try:
        created, written, left = await asyncio.to_thread(
            pa.import_project, plan, archive, store=store, home=config_dir()
        )
    except LinkInTheWay as link:
        return _link_refusal(link)
    if left:
        logger.warning("project import %s: left unchanged: %s", created.id, "; ".join(left))
    payload.update(
        {
            "preview": False,
            "project_id": created.id,
            "written": written,
            "left_unchanged": left,
            "summary": _import_summary(plan, preview=False, written=len(written), left=left),
        }
    )
    return web.json_response(payload, status=201)


def _link_refusal(link: LinkInTheWay) -> web.Response:
    """The import's answer where the home holds a link at its projects folder: nothing written."""
    logger.warning("project import: nothing written, a link in the way: %s", link)
    return json_error(
        "link_in_the_way",
        message=f"{link}, so no project can be imported into this home until the link is gone",
        status=409,
    )


def _import_summary(
    plan, *, preview: bool, written: int | None = None, left: list[str] | None = None
) -> str:
    from personalclaw.workflows.project_export import import_summary

    return import_summary(plan, preview=preview, written=written, left=left or ())


async def _read_project_upload(request: web.Request):
    """Read a multipart `file` field into a unique temp file, refusing one past the archive cap.

    Mirrors `dashboard.handlers.durability._read_upload_file`'s shape rather than sharing it: that
    one lives in the dashboard package and importing it here would put a handler module's private
    helper on the tasks package's import path. Unlike that one it is capped
    (`project_archive.MAX_ARCHIVE_BYTES`): no project archive is larger, and the cap is counted as
    the bytes arrive, so an oversized upload is never written out in full. Both give the upload the
    content scan (`uploads.content_scan`) before it is read as an archive.
    """
    import tempfile

    from aiohttp.multipart import BodyPartReader

    from personalclaw.workflows import project_archive as pa

    ctype = request.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/"):
        return None, web.json_response(
            {"error": "multipart/form-data with a 'file' field is required"}, status=400
        )
    try:
        reader = await request.multipart()
    except (ValueError, AssertionError, RuntimeError) as exc:
        return None, web.json_response(
            {"error": f"failed to parse multipart body: {exc}"}, status=400
        )
    part = await reader.next()
    if part is None or not isinstance(part, BodyPartReader) or part.name != "file":
        return None, web.json_response({"error": "file field required"}, status=400)

    from personalclaw.uploads.content_scan import ContentRefused, scan_upload
    from personalclaw.uploads.spool import Spool

    cap = pa.MAX_ARCHIVE_BYTES
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    try:
        received = 0
        spool = Spool(tmp)
        while True:
            chunk = await part.read_chunk(65536)
            if not chunk:
                break
            received += len(chunk)
            if received > cap:
                tmp.close()
                Path(tmp.name).unlink(missing_ok=True)
                return None, json_error(
                    "request_too_large",
                    message=f"the archive is larger than {_size_words(cap)}; a project "
                    f"archive holds at most {_size_words(pa.MAX_TOTAL_EXTRACTED)} of files",
                    status=413,
                )
            await spool.write(chunk)
        await spool.flush()
        tmp.close()
        # Before it is read as an archive: the content scan every stored upload gets.
        await scan_upload(Path(tmp.name), "archive", surface="project_import")
        return Path(tmp.name), None
    except ContentRefused as exc:
        Path(tmp.name).unlink(missing_ok=True)
        return None, exc.response()
    except Exception:
        tmp.close()
        Path(tmp.name).unlink(missing_ok=True)
        raise


def _size_words(n: int) -> str:
    """``n`` bytes as the largest whole binary unit that divides it (the caps are powers of 2)."""
    for unit, size in (("GiB", 1 << 30), ("MiB", 1 << 20), ("KiB", 1 << 10)):
        if n >= size and n % size == 0:
            return f"{n // size} {unit}"
    return f"{n} bytes"


def register_hierarchy_routes(app: web.Application) -> None:
    """Register /api/projects/* and /api/task-lists/* routes."""
    # Static sub-paths BEFORE the dynamic /{project_id} matcher, else `import` reads as an id.
    app.router.add_post("/api/projects/import", api_projects_import)
    app.router.add_get("/api/projects/settings", api_projects_settings_get)
    app.router.add_put("/api/projects/settings", api_projects_settings_put)
    app.router.add_get("/api/projects", api_projects_list)
    app.router.add_post("/api/projects", api_projects_create)
    app.router.add_get("/api/projects/{project_id}", api_projects_get)
    app.router.add_get("/api/projects/{project_id}/export", api_projects_export)
    app.router.add_get("/api/projects/{project_id}/linked", api_projects_linked)
    app.router.add_get("/api/projects/{project_id}/work", api_projects_work)
    app.router.add_post("/api/projects/{project_id}/work/claim", api_projects_work_claim)
    app.router.add_post("/api/projects/{project_id}/work/release", api_projects_work_release)
    app.router.add_put("/api/projects/{project_id}", api_projects_update)
    app.router.add_delete("/api/projects/{project_id}", api_projects_delete)

    app.router.add_post("/api/task-lists/{list_id}/reset", api_task_lists_reset)
    app.router.add_get("/api/task-lists", api_task_lists_list)
    app.router.add_post("/api/task-lists", api_task_lists_create)
    app.router.add_get("/api/task-lists/{list_id}", api_task_lists_get)
    app.router.add_put("/api/task-lists/{list_id}", api_task_lists_update)
    app.router.add_delete("/api/task-lists/{list_id}", api_task_lists_delete)
