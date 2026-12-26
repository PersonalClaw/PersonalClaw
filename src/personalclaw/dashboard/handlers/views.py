"""Dashboard-views CRUD endpoints.

``/api/dashboard/views`` over the ``dashboard_views.json`` registry. Locked presets
(Overview) are read-only: a PUT/DELETE that targets a preset is refused with 403, and
POST creates only user views. Tiles are pinned/proposed/resolved through the tile
sub-routes; artifact tiles carry a ref + size + order, never coordinates.
"""

import logging

from aiohttp import web

from personalclaw import record_files
from personalclaw.dashboard import views_store as store
from personalclaw.request_validation import (
    MISSING,
    bool_field,
    json_object_body,
    optional_string,
    require_bool,
    require_string,
    string_field,
)

logger = logging.getLogger(__name__)


async def api_genui_library(request: web.Request) -> web.Response:
    """GET /api/genui/library — the generative-UI component catalog + the mechanically
    derived authoring prompt.

    Served so the visual-output skill / workflow node prompts / the FE embed the
    CURRENT registry rather than a hand-maintained copy that drifts. Read-only.
    """
    from personalclaw.genui import library_manifest

    return web.json_response(library_manifest())


async def api_dashboard_views(request: web.Request) -> web.Response:
    """GET /api/dashboard/views — every view (locked presets first, then user views).

    POST /api/dashboard/views {name, icon?} — create a user view (presets are code-only).
    """
    if request.method == "POST":
        body = await json_object_body(request)
        name = require_string(body, "name")
        icon = string_field(body, "icon")
        try:
            view = store.create_view(name, icon=icon or None)
        except record_files.Unreadable:
            raise  # the store, not the request: answered 409 by the request boundary
        except ValueError as exc:
            return web.json_response({"error": str(exc)}, status=400)
        from dataclasses import asdict

        return web.json_response({"view": asdict(view)}, status=201)
    return web.json_response({"views": store.list_views()})


async def api_dashboard_view_detail(request: web.Request) -> web.Response:
    """GET/PUT/DELETE /api/dashboard/views/{view_id} — read, edit, or delete a view.

    PUT/DELETE on a locked preset return 403 (presets refuse edit/delete).
    """
    view_id = request.match_info["view_id"]
    if request.method == "GET":
        view = store.get_view(view_id)
        if view is None:
            return web.json_response({"error": "view not found"}, status=404)
        from dataclasses import asdict

        return web.json_response({"view": asdict(view)})

    if request.method == "PUT":
        body = await json_object_body(request)
        # The create door's rule, re-asked (#2992). Absent = leave the name alone;
        # present-and-unusable is the same 400 the POST answers, rather than a 200 that
        # silently changed nothing or stored the string "None".
        name = optional_string(body, "name")
        if name is not MISSING:
            body["name"] = name
        try:
            view = store.update_view(view_id, body)
        except store.PresetLockedError as exc:
            return web.json_response({"error": str(exc)}, status=403)
        except store.ViewNotFoundError:
            return web.json_response({"error": "view not found"}, status=404)
        from dataclasses import asdict

        return web.json_response({"view": asdict(view)})

    # DELETE
    try:
        store.delete_view(view_id)
    except store.PresetLockedError as exc:
        return web.json_response({"error": str(exc)}, status=403)
    except store.ViewNotFoundError:
        return web.json_response({"error": "view not found"}, status=404)
    return web.json_response({"ok": True})


async def api_dashboard_view_tiles(request: web.Request) -> web.Response:
    """POST /api/dashboard/views/{view_id}/tiles {slug, size?} — pin an artifact tile.

    The pin-to-dashboard endpoint. ``slug`` is an artifact slug; it is stored as an
    ``artifact:<slug>`` ref with ``added_by: user``. Pinning to a preset writes the
    view's overlay (the locked core composition is never touched).
    """
    view_id = request.match_info["view_id"]
    body = await json_object_body(request)
    slug = str(body.get("slug", "")).strip()
    if not slug:
        return web.json_response({"error": "slug is required"}, status=400)
    ref = slug if slug.startswith("artifact:") else f"artifact:{slug}"
    size = str(body.get("size", "m"))
    try:
        view = store.add_tile(view_id, ref, size=size, added_by="user")
    except store.ViewNotFoundError:
        return web.json_response({"error": "view not found"}, status=404)
    except record_files.Unreadable:
        raise  # the store, not the request: answered 409 by the request boundary
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    from dataclasses import asdict

    return web.json_response({"view": asdict(view)}, status=201)


async def api_dashboard_view_tile_binding(request: web.Request) -> web.Response:
    """PUT /api/dashboard/views/{view_id}/tiles/binding {ref, mode, ttl_secs?, skeleton?, data?}

    Bind a tile's chatless refresh. ``mode: "ttl"`` + a ``skeleton``
    slug + ``data`` nodes makes the tile live; ``mode: "manual"`` unbinds it back to
    refresh-on-button.
    """
    view_id = request.match_info["view_id"]
    body = await json_object_body(request)
    ref = str(body.get("ref", "")).strip()
    if not ref:
        return web.json_response(
            {"error": {"code": "tile_ref_required", "message": "ref is required"}}, status=400
        )
    patch = {k: v for k, v in body.items() if k != "ref"}
    try:
        tile = store.set_tile_refresh(view_id, ref, patch)
    except store.ViewNotFoundError:
        return web.json_response(
            {"error": {"code": "tile_not_found", "message": "view or tile not found"}}, status=404
        )
    from dataclasses import asdict

    return web.json_response({"tile": asdict(tile)})


async def api_dashboard_view_tile_kept(request: web.Request) -> web.Response:
    """GET .../widget-state/{view_id}?ref=… — what the widget in a pinned tile keeps.
    PUT .../widget-state/{view_id} {ref, changes, page, number} — join what changed in it.

    Both answer ``{"kept": {name: text}}``. A widget's sealed frame can call nothing, so the page
    that draws it sends this for it. ``changes`` maps only the names that changed to their text,
    or to ``null`` for one that is gone. ``page`` is an id the open page made for itself and
    ``number`` counts its saves.
    """
    view_id = request.match_info["view_id"]
    # HEAD is the GET's (aiohttp routes it to this handler).
    reading = request.method in ("GET", "HEAD")
    body = {} if reading else await json_object_body(request)
    ref = str((request.query if reading else body).get("ref", "")).strip()
    if not ref:
        return web.json_response(
            {"error": {"code": "tile_ref_required", "message": "ref is required"}}, status=400
        )
    try:
        if reading:
            return web.json_response({"kept": store.kept_tile_values(view_id, ref)})
        page = require_string(body, "page")
        changes, number = body.get("changes"), body.get("number")
        if (
            not isinstance(changes, dict)
            or not all(v is None or isinstance(v, str) for v in changes.values())
            or type(number) is not int
            or number < 1
            or len(page) > 64
        ):
            message = (
                "changes must map each name to text or null, number must be a whole number "
                "from 1, and page must be at most 64 characters"
            )
            return web.json_response(
                {"error": {"code": "tile_changes_invalid", "message": message}}, status=400
            )
        kept = store.keep_tile_values(view_id, ref, changes, page=page, number=number)
        return web.json_response({"kept": kept})
    except store.TileRefused as exc:
        return web.json_response({"error": {"code": exc.code, "message": str(exc)}}, status=409)
    except store.ViewNotFoundError:
        return web.json_response(
            {"error": {"code": "tile_not_found", "message": "view or tile not found"}}, status=404
        )


async def api_dashboard_view_tile_restore(request: web.Request) -> web.Response:
    """POST .../widget-state/{view_id}/restore {ref} — undo the removal of a tile.

    It comes back whole, with what its widget kept, for a few minutes and until the gateway
    restarts. A tile that is there already is left as it is, so the same Undo can be sent twice.
    """
    view_id = request.match_info["view_id"]
    body = await json_object_body(request)
    ref = require_string(body, "ref")
    try:
        store.restore_tile(view_id, ref)
    except store.TileRefused as exc:
        return web.json_response({"error": {"code": exc.code, "message": str(exc)}}, status=409)
    except store.ViewNotFoundError:
        return web.json_response(
            {"error": {"code": "tile_not_found", "message": "view or tile not found"}}, status=404
        )
    return web.json_response({"ok": True})


async def api_dashboard_view_tile_refresh(request: web.Request) -> web.Response:
    """POST .../tiles/refresh {ref, force?} — run one chatless refresh.
    GET  .../tiles/refresh?ref=… — the tile's newest ledger row.

    The GET's row is the tile's freshness/chip source and its deep-link target. The POST is
    TTL-GATED unless ``force`` is set: a rendered dashboard polling this must not turn a cadence
    into a fetch-per-paint. ``force`` is the tile's own refresh button — a human asked, so the
    gate does not apply.
    """
    from personalclaw.dashboard import tile_refresh

    view_id = request.match_info["view_id"]
    # HEAD is the GET's (aiohttp routes it to this handler): it reads, and never refreshes.
    if request.method in ("GET", "HEAD"):
        ref = str(request.query.get("ref", "")).strip()
        if not ref:
            return web.json_response(
                {"error": {"code": "tile_ref_required", "message": "ref is required"}}, status=400
            )
        return web.json_response({"row": tile_refresh.last_row(view_id, ref)})

    body = await json_object_body(request)
    ref = str(body.get("ref", "")).strip()
    if not ref:
        return web.json_response(
            {"error": {"code": "tile_ref_required", "message": "ref is required"}}, status=400
        )
    result = await tile_refresh.refresh_tile(
        view_id, ref, force=bool_field(body, "force", default=False)
    )
    if result.reason == "tile_not_found":
        return web.json_response(
            {"error": {"code": "tile_not_found", "message": "view or tile not found"}}, status=404
        )
    return web.json_response(result.to_dict())


async def api_dashboard_view_tile_action(request: web.Request) -> web.Response:
    """POST .../tiles/action {ref, action, payload?} — a genui control re-firing this tile.

    The action name is MODEL-AUTHORED (a tile's body is generated), so it is checked against
    the tile's frozen capability set before anything dispatches. A refusal is a normal
    answer here, not an error: it comes back 200 with ``ok:false`` + a code + the
    violations, because the FE renders it beside the control that raised it. A 4xx would
    make the refusal indistinguishable from a broken request.
    """
    from personalclaw.dashboard import tile_actions

    view_id = request.match_info["view_id"]
    body = await json_object_body(request)
    ref = str(body.get("ref", "")).strip()
    if not ref:
        return web.json_response(
            {"error": {"code": "tile_ref_required", "message": "ref is required"}}, status=400
        )
    action = str(body.get("action", "")).strip()
    payload = body.get("payload")
    result = await tile_actions.refire(
        view_id, ref, action=action, payload=payload if isinstance(payload, dict) else None
    )
    if result.get("code") == tile_actions.CODE_NOT_FOUND:
        return web.json_response(
            {"error": {"code": "tile_not_found", "message": "view or tile not found"}}, status=404
        )
    return web.json_response(result)


async def api_dashboard_view_tile_resolve(request: web.Request) -> web.Response:
    """POST /api/dashboard/views/{view_id}/tiles/resolve {ref, keep} — accept/dismiss/unpin.

    ``keep: true`` accepts an agent-proposed tile (it stops rendering as a proposal);
    ``keep: false`` removes the tile (dismiss a proposal, or unpin a user tile).
    """
    view_id = request.match_info["view_id"]
    body = await json_object_body(request)
    ref = str(body.get("ref", "")).strip()
    if not ref:
        return web.json_response({"error": "ref is required"}, status=400)
    # Accept or remove: the answer is said, never assumed, since a removal is not undone here.
    keep = require_bool(body, "keep")
    try:
        view = store.resolve_tile(view_id, ref, keep=keep)
    except store.ViewNotFoundError:
        return web.json_response({"error": "view or tile not found"}, status=404)
    from dataclasses import asdict

    return web.json_response({"view": asdict(view)})
