"""How new chats in your projects start: the owner's route for a project's defaults (§13.3).

``GET /api/project-defaults/{project_id}`` answers ``{defaults, revision, effective_global}``: the
defaults the project keeps, the revision a save names in ``If-Match``, and the global values a key
the project leaves unset starts from. ``PUT`` with ``{"defaults": {...}}``, the whole object,
replaces them (``HierarchyStore.set_project_defaults``, their one writer) and answers ``{defaults,
revision}``.

* A default that cannot be saved is refused before anything is written: ``400
  project_default_invalid`` naming the key (``error.key``), or ``400 project_default_refused`` for
  a permission mode looser than Trust reads.
* A save that lets the project's new chats do something without asking that they did not (Trust
  reads where there was none, an extra folder added) asks first: ``400 confirmation_required``
  with the sentence, until it is sent again with ``"confirm": true``.
* A save based on a copy that is no longer the project's is refused (``409 stale_write``), and one
  that names none is asked to (``428 revision_required``).

**The owner's alone.** No app reaches it whatever it declares (``apps.permissions.
OWNER_ONLY_API_PATHS``), and an agent's tools, which call with the internal secret, are refused
here (``approval_answer.of_request``): a chat cannot loosen how the chats in its own project start.
Each save writes ``projects.defaults_changed`` to the security log: the project, the keys it
changed, and whether it loosened.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any

from aiohttp import web

from personalclaw import approval_answer
from personalclaw.dashboard import chat_defaults
from personalclaw.http_errors import consent_required, json_error
from personalclaw.request_validation import json_object_body
from personalclaw.safety_flags import confirm_granted
from personalclaw.sel import sel, sel_log_async
from personalclaw.stale_write import revision_of, stale_write_refusal
from personalclaw.tasks import project_defaults
from personalclaw.tasks.hierarchy import HierarchyStore

logger = logging.getLogger(__name__)

#: The security log's operation for a save.
CHANGED = "projects.defaults_changed"
#: The heading of the question a loosening save asks.
LOOSENING_TITLE = "Let new chats in this project do more without asking?"


def _owner_only(request: web.Request) -> web.Response | None:
    if approval_answer.of_request(request).kind == approval_answer.OWNER:
        return None
    return json_error("project_defaults_owner_only", status=403)


def _project(project_id: str) -> Any:
    try:
        return HierarchyStore().get_project(project_id)
    except Exception:  # noqa: BLE001 - an id that is no project's (or unreadable) is none
        logger.debug("project %r: unreadable for its defaults", project_id, exc_info=True)
        return None


def _not_found() -> web.Response:
    return json_error("project_not_found", status=404)


def _effective_global() -> dict[str, Any]:
    """The global values a key a project leaves unset starts from, as a chat in no project, with
    no pick of its own, reads them."""
    from personalclaw import place

    plain = SimpleNamespace(agent="", model="", reasoning_effort="")
    rows = chat_defaults.effective_of(plain, where=place.EMPTY)
    return {key: row["value"] for key, row in rows.items()}


async def api_project_defaults_get(request: web.Request) -> web.Response:
    """GET /api/project-defaults/{project_id} — a project's defaults and their revision.

    With the global values a key the project leaves unset starts from (``effective_global``)."""
    if (refused := _owner_only(request)) is not None:
        return refused
    project = _project(request.match_info["project_id"])
    if project is None:
        return _not_found()
    return web.json_response(
        {
            "defaults": project.defaults,
            "revision": revision_of(project.defaults),
            "effective_global": _effective_global(),
        }
    )


def _invalid(refused: project_defaults.DefaultRefused) -> web.Response:
    said, key = f"{refused} Nothing was saved.", {"key": refused.key}
    if refused.code == project_defaults.REFUSED:
        return json_error("project_default_refused", message=said, status=400, error_extra=key)
    return json_error("project_default_invalid", message=said, status=400, error_extra=key)


async def api_project_defaults_put(request: web.Request) -> web.Response:
    """PUT /api/project-defaults/{project_id} — replace a project's defaults, under If-Match.

    The body is ``{"defaults": {...}}``, the whole object, with ``"confirm": true`` for a save
    that loosens."""
    if (refused := _owner_only(request)) is not None:
        return refused
    body = await json_object_body(request)
    project_id = request.match_info["project_id"]
    from personalclaw.config.loader import AppConfig

    # From here to the write nothing awaits, so nothing can land between the revision check and
    # the save.
    project = _project(project_id)
    if project is None:
        return _not_found()
    try:
        wanted = project_defaults.validate(
            body.get("defaults", {}), chat_defaults.checks(AppConfig.load())
        )
    except project_defaults.DefaultRefused as refusal:
        return _invalid(refusal)
    before = dict(project.defaults)
    if (stale := stale_write_refusal(request, before, what="this project's defaults")) is not None:
        return stale
    loosening = project_defaults.loosened(before, wanted, project=project.name)
    if loosening and not confirm_granted(body):
        return consent_required("defaults", " ".join([*loosening, "Save?"]), title=LOOSENING_TITLE)
    saved = HierarchyStore().set_project_defaults(project_id, wanted, by="you")
    if saved is None:
        return _not_found()
    changed = project_defaults.changed_keys(before, saved.defaults)
    await sel_log_async(
        sel().log_api_access,
        caller="you",
        operation=CHANGED,
        outcome="allowed",
        resources=(
            f"project={project_id} keys={','.join(changed) or 'none'} "
            f"loosened={'yes' if loosening else 'no'}"
        ),
    )
    # `posture_changed` (contracts §8.6) is the approvals theme's frame; until it exists, a save
    # sends nothing: a chat already running took its copy at its start.
    return web.json_response({"defaults": saved.defaults, "revision": revision_of(saved.defaults)})


def register_project_defaults_routes(app: web.Application) -> None:
    """Register /api/project-defaults/{project_id}."""
    app.router.add_get("/api/project-defaults/{project_id}", api_project_defaults_get)
    app.router.add_put("/api/project-defaults/{project_id}", api_project_defaults_put)
