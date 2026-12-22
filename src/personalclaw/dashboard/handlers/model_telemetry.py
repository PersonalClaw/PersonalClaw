"""Model routing-telemetry read route.

One GET over the routing fold + a bounded ``model_calls.jsonl`` tail: per-model efficiency rows
for a (use_case, query_class), each flagged ``on_frontier`` (not dominated on quality/latency/cost).
Read-only — this route is observation, never a routing decision (that is the router's job).
Errors use the shared ``{error:{code,message}}`` envelope
(:func:`personalclaw.http_errors.json_error`). The Routing & Efficiency FE tab
renders this; this is the data it reads.
"""

from __future__ import annotations

import logging

from aiohttp import web

from personalclaw import record_files
from personalclaw.http_errors import json_error
from personalclaw.stale_write import revision_of, stale_write_refusal

logger = logging.getLogger(__name__)


def _policy_unread(request: web.Request, exc: Exception, *, status: int, then: str) -> web.Response:
    """The answer to a routing table that cannot be read: its own sentence, which names the file,
    to this machine only (``request_boundary.answer_unread``); *then* says what that means."""
    from personalclaw.dashboard.request_boundary import answer_unread

    return answer_unread(
        request,
        exc,
        code="routing_policy_unreadable",
        status=status,
        file="routing_policy.json",
        here=f"{exc} {then}",
        then=then,
    )


# Bound the JSONL tail read for percentile derivation — recent forensic window, not the whole log.
_AUDIT_TAIL = 2000

# The use cases routing applies to: the NON-INTERACTIVE text axes. Interactive chat resolves
# through the native-agent branch, which bypasses the routing seam entirely (a human is watching),
# so listing it here would render a control that cannot take effect.
_ROUTED_USE_CASES = ("reasoning", "background", "loops", "orchestration")


async def api_models_telemetry(request: web.Request) -> web.Response:
    """GET /api/models/telemetry?use_case=&query_class= — per-model efficiency rows.

    Both params are required (a telemetry view is always scoped to one bucket); an empty either
    is a clean 400. Returns ``{use_case, query_class, rows: [...]}`` where each row is
    ``{ref, n, success, feedback, avg_cost_usd, priced, p50_ms, p95_ms, on_frontier}`` — the fold
    supplies the aggregates, the JSONL tail supplies p50/p95, and the frontier flag is a dominance
    check. ``priced`` is False while nothing has priced a call the ref served, and the cost is then
    unknown, never free."""
    use_case = request.query.get("use_case", "")
    query_class = request.query.get("query_class", "")
    if not use_case:
        return json_error("bad_request", message="use_case is required", status=400)
    if not query_class:
        return json_error("bad_request", message="query_class is required", status=400)
    try:
        from personalclaw.config.loader import config_dir
        from personalclaw.guardrails.audit import read_recent
        from personalclaw.routing.stats import load_stats
        from personalclaw.routing.telemetry import telemetry_rows

        stats = load_stats(config_dir())
        audit_rows = read_recent(limit=_AUDIT_TAIL)
        rows = telemetry_rows(stats, audit_rows, use_case, query_class)
    except Exception:  # noqa: BLE001 — a read-only telemetry view must never 500
        logger.debug("model telemetry read failed", exc_info=True)
        return web.json_response(
            {"error": {"code": "internal", "message": "could not read routing telemetry"}},
            status=500,
        )
    return web.json_response({"use_case": use_case, "query_class": query_class, "rows": rows})


async def api_routing_policy(request: web.Request) -> web.Response:
    """GET /api/models/routing-policy — the inspectable routing table.

    One row per routed use case: its mode, its pin, the refs currently bound to it (each flagged
    ``local``), and every recorded per-class order together with the ``basis`` that decided it —
    so the user can always see WHY the table says what it says. Read-only; the writes are the PUT
    below.

    A table that cannot be read is answered as a failure (``routing_policy_unreadable``), never as
    ``{"enabled": false, "use_cases": []}``, which says "routing is off and nothing is recorded"
    about a table nobody read. Routing itself keeps deciding without it (a decision fails open),
    which is why the tab has to say so: the orders recorded in the file are not being used. The
    tab's other sections do not depend on this read, so they still render.

    A class's order is replaced whole by a reorder, so each row carries ``order_revisions`` — the
    revision of every class's cell, recorded or not — which that write must name
    (`personalclaw/stale_write.py`). Mode and pin are single values and need none.
    """
    from personalclaw.onboarding_import.floors import screened_failure
    from personalclaw.routing.policy import PolicyUnreadable

    try:
        from personalclaw.providers.use_cases import active_model_refs
        from personalclaw.routing.classifier import QUERY_CLASSES
        from personalclaw.routing.policy import (
            is_local_ref,
            master_enabled,
            order_cell,
            read_policy,
            table_for,
        )

        # The decision readers below fail open, so the table is read strictly once first: a file
        # they would read as empty is said instead.
        read_policy()
        rows = []
        for use_case in _ROUTED_USE_CASES:
            table = table_for(use_case)
            table["candidates"] = [
                {"ref": ref, "local": is_local_ref(ref)} for ref in active_model_refs(use_case)
            ]
            # Every class the tab can select, not only the recorded ones: the first reorder of a
            # class replaces "nothing recorded", and that is a copy that can go stale too. A
            # recorded class's revision is taken from the very cell beside it in this response.
            cells = table["classes"]
            table["order_revisions"] = {
                cls: revision_of(cells[cls] if cls in cells else order_cell(use_case, cls))
                for cls in dict.fromkeys([*QUERY_CLASSES, *cells])
            }
            rows.append(table)
        return web.json_response({"enabled": master_enabled(), "use_cases": rows})
    except PolicyUnreadable as exc:
        then = "Until it can be read, routing does not use the orders recorded in it."
        return _policy_unread(request, exc, status=500, then=then)
    except Exception as exc:  # noqa: BLE001 — the failure is the answer, never an empty table
        logger.warning("routing policy read failed", exc_info=True)
        return json_error(
            "routing_policy_unreadable",
            message=f"Couldn't read the routing table: {screened_failure(exc)}",
            status=500,
        )


async def api_routing_policy_put(request: web.Request) -> web.Response:
    """PUT /api/models/routing-policy — set one of the three user levers.

    Body: ``{use_case, mode?, pin?, query_class?, order?}``. Each lever is applied only when
    present, so the UI can PATCH-like a single control without echoing the rest of the table back
    (which is how a stale client silently reverts a setting it never rendered). Every accepted
    mutation is SEL-audited by the policy layer.

    ``order`` requires ``query_class``: an order is always recorded per class, because "which model
    first" has no single answer across kinds of work — that is the whole premise of the table.
    It replaces the class's whole order, so it also requires the cell's revision in ``If-Match``
    (``order_revisions[query_class]`` from the GET); a cell that changed since — another tab's
    reorder, an accepted proposal — is refused with ``409 stale_write`` before any lever applies.

    **Every lever is validated before any lever is applied.** Interleaving the two (validate mode,
    write mode, validate order, reject) made a 400 that had already moved the store: a body
    carrying a good ``mode`` and a malformed ``order`` answered ``400 order must be a list of
    refs`` with the new mode persisted, so the client saw "nothing applied" while the table had
    changed under it. ``mode``/``pin`` and ``order`` live in different stores, so there is no
    single write to make atomic — the fix is to have nothing left to reject once the first write
    goes out.
    """
    from personalclaw.providers.use_cases import VALID_USE_CASES
    from personalclaw.routing.policy import (
        MODES,
        PolicyUnreadable,
        order_cell,
        read_policy,
        set_mode,
        set_order,
        set_pin,
    )

    try:
        body = await request.json()
    except Exception:  # noqa: BLE001
        return json_error("bad_request", message="a JSON body is required", status=400)
    if not isinstance(body, dict):
        return json_error("bad_request", message="a JSON object is required", status=400)
    use_case = str(body.get("use_case", "") or "")
    if use_case not in VALID_USE_CASES:
        return json_error("bad_request", message=f"unknown use_case {use_case!r}", status=400)

    # ── validate ────────────────────────────────────────────────────────────────
    mode: str | None = None
    if "mode" in body:
        mode = str(body.get("mode", "") or "")
        if mode not in MODES:
            return json_error(
                "bad_request", message=f"mode must be one of {list(MODES)}", status=400
            )
    pin: str | None = None
    if "pin" in body:
        pin = str(body.get("pin") or "")
    order: list[str] | None = None
    query_class = ""
    if "order" in body:
        raw_order = body.get("order")
        if not isinstance(raw_order, list) or not all(isinstance(r, str) for r in raw_order):
            return json_error("bad_request", message="order must be a list of refs", status=400)
        query_class = str(body.get("query_class", "") or "")
        if not query_class:
            return json_error(
                "bad_request",
                message="query_class is required when setting an order",
                status=400,
            )
        order = list(raw_order)
    if mode is None and pin is None and order is None:
        return json_error(
            "bad_request", message="nothing to change: send mode, pin, and/or order", status=400
        )
    if order is not None:
        # An order is saved as part of the whole table, so a table that cannot be read refuses it
        # here, before any lever is applied: saving would replace the file and every other order
        # in it with a table holding only this one.
        try:
            read_policy()
        except PolicyUnreadable as exc:
            then = (
                "Nothing was changed: saving this order would replace the whole table. Fix or "
                "remove the file, then try again."
            )
            return _policy_unread(request, exc, status=409, then=then)
        # 🔴 AN ORDER IS WRITTEN ONLY OVER THE COPY IT WAS BUILT FROM. The tab's reorder swaps two
        # entries of the order it painted, so after another tab's reorder — or an accepted routing
        # proposal — it put its own stale order back over that change. Refused here, while nothing
        # has been applied yet, and with no `await` between this check and the write below.
        stale = stale_write_refusal(
            request,
            order_cell(use_case, query_class),
            what=f"the {use_case} routing order for {query_class} requests",
        )
        if stale is not None:
            return stale

    # ── apply ───────────────────────────────────────────────────────────────────
    applied: list[str] = []
    try:
        if mode is not None:
            set_mode(use_case, mode)
            applied.append("mode")
        if pin is not None:
            set_pin(use_case, pin)
            applied.append("pin")
        if order is not None:
            set_order(use_case, query_class, order)
            applied.append("order")
    except ValueError as exc:
        return json_error("bad_request", message=str(exc), status=400)
    except Exception:  # noqa: BLE001
        logger.debug("routing policy write failed", exc_info=True)
        return web.json_response(
            {"error": {"code": "internal", "message": "could not save the routing policy"}},
            status=500,
        )
    return web.json_response(
        {
            "ok": True,
            "use_case": use_case,
            "applied": applied,
            # The cell's new revision, so a tab that stays open reorders again over this one.
            **(
                {"order_revision": revision_of(order_cell(use_case, query_class))}
                if order is not None
                else {}
            ),
        }
    )


async def api_routing_proposals(request: web.Request) -> web.Response:
    """GET /api/models/routing-proposals — the propose-don't-write review queue.

    ``{count, proposals: [{...summary, evidence}]}``, oldest first. The evidence rides along on the
    list because a proposal without it is not reviewable, and there is no second round-trip worth
    saving for a queue capped at 50. ``count`` is the Routing tab's badge.

    An unreadable proposal store answers ``routing_proposals_unreadable``, never an empty queue:
    ``{"count": 0}`` reads as "nothing to review" while proposals may be waiting, and the Routing
    tab has its own line for a queue it could not read, so the rest of the tab still renders.
    """
    from personalclaw.onboarding_import.floors import screened_failure

    try:
        from personalclaw.routing.proposals import pending

        props = pending(strict=True)
        rows = [{**p.summary(), "evidence": p.evidence} for p in props]
    except Exception as exc:  # noqa: BLE001 — the failure is the answer, never an empty queue
        logger.warning("routing proposals read failed", exc_info=True)
        return json_error(
            "routing_proposals_unreadable",
            message=f"Couldn't read the routing proposals: {screened_failure(exc)}",
            status=500,
        )
    return web.json_response({"count": len(rows), "proposals": rows})


async def api_routing_proposal_accept(request: web.Request) -> web.Response:
    """POST /api/models/routing-proposals/{id}/accept — apply it to the table.

    The table write, the ``proposal_id`` basis and the SEL row are all the policy layer's; this
    handler only turns the outcome into a response. ``accept`` returns ``False`` for two unlike
    things, so they answer differently: an id the queue does not hold pending is a **404**, while a
    REFUSAL (the cell's order was set by hand — a user decision routing may propose changing but
    never overwrite) is a **200** carrying ``applied: false`` and the recorded reason. A refusal
    is a correct answer to a legitimate request, not a client error, and the surface has to be able
    to say why rather than appearing to do nothing. A table that cannot be read is a **409**
    (``routing_policy_unreadable``): applying would replace it whole, so nothing is written and
    the proposal stays waiting.
    """
    from personalclaw.routing.policy import PolicyUnreadable

    proposal_id = request.match_info.get("id", "")
    try:
        from personalclaw.routing.proposals import accept, find

        applied = accept(proposal_id)
        record = find(proposal_id)
    except PolicyUnreadable as exc:
        then = (
            "The proposal was not applied and is still waiting: applying it would replace the "
            "whole table. Fix or remove the file, then try again."
        )
        return _policy_unread(request, exc, status=409, then=then)
    except record_files.Unreadable:
        # The queue cannot be read, so nothing was written: the request boundary says so (409).
        raise
    except Exception:  # noqa: BLE001
        logger.debug("routing proposal accept failed", exc_info=True)
        return web.json_response(
            {"error": {"code": "internal", "message": "could not accept the proposal"}},
            status=500,
        )
    if applied:
        return web.json_response({"ok": True, "applied": True, "id": proposal_id})
    if record is None:
        return json_error("not_found", message=f"no routing proposal {proposal_id!r}", status=404)
    if record.status == "refused":
        return web.json_response(
            {"ok": True, "applied": False, "id": proposal_id, "reason": record.refusal_reason}
        )
    return json_error(
        "not_found", message=f"routing proposal {proposal_id!r} is not pending", status=404
    )


async def api_routing_proposal_reject(request: web.Request) -> web.Response:
    """DELETE /api/models/routing-proposals/{id} — decline it, and remember the decision.

    Writes NO table. The rejection suppresses the same finding for
    ``routing.reproposal_cooldown_days``, which is the proposals module's job — the shape mirrors
    ``DELETE /api/learning/proposals/{id}``, the tree's other propose-only queue, so "dismiss"
    means the same verb in both places.
    """
    proposal_id = request.match_info.get("id", "")
    try:
        from personalclaw.routing.proposals import reject

        dismissed = reject(proposal_id)
    except record_files.Unreadable:
        # The queue cannot be read, so nothing was written: the request boundary says so (409).
        raise
    except Exception:  # noqa: BLE001
        logger.debug("routing proposal reject failed", exc_info=True)
        return web.json_response(
            {"error": {"code": "internal", "message": "could not reject the proposal"}},
            status=500,
        )
    if not dismissed:
        return json_error(
            "not_found", message=f"routing proposal {proposal_id!r} is not pending", status=404
        )
    return web.json_response({"ok": True, "id": proposal_id})


def register_model_telemetry_routes(app: web.Application) -> None:
    app.router.add_get("/api/models/telemetry", api_models_telemetry)
    app.router.add_get("/api/models/routing-policy", api_routing_policy)
    app.router.add_put("/api/models/routing-policy", api_routing_policy_put)
    app.router.add_get("/api/models/routing-proposals", api_routing_proposals)
    app.router.add_post("/api/models/routing-proposals/{id}/accept", api_routing_proposal_accept)
    app.router.add_delete("/api/models/routing-proposals/{id}", api_routing_proposal_reject)
