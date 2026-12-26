"""Running a trigger by hand or from outside.

``/api/triggers/{id}/run``, ``/fire``, ``/answer``, ``/test`` and ``/to-chat``, and
``/api/triggers/view/render``.

Every one of these makes a trigger's action happen NOW: the owner's Run button (and the
``automation_run`` tool and ``personalclaw cron trigger``, which post to it), a webhook's scoped
caller, the answer to a question a run stopped on, a render surface refreshing its ``view``
triggers, a lifecycle hook's rehearsal, and opening a schedule's last result as a chat.

Two kinds of run, two paths, told apart by who asked (`triggers.run_source`):

* **A run of yours**, the one run by hand: your Run now (in PersonalClaw, or ``personalclaw cron
  trigger`` typed at a terminal), your answer to a question a run stopped on, and the restart
  review's Run now in ``triggers``. You are there and you answer what it runs. These go through
  ONE dispatch, :func:`_dispatch_store_action`, which checks the trigger's grant and records the
  run through the recorder a fire uses (:func:`personalclaw.triggers.run_record.record_run`), as
  yours: the one run the hourly cap and the failure streak pass over.
* **A fire**, every other: a webhook's request, a view's refresh, and a Run now someone other than
  you asked for (an agent's tool or its shell, an app, another automation's own work, a program
  on this machine). Nobody answers what it runs. Each is admitted as the clock's and an event's
  fires are (`service.admit_fire`) and runs through the dispatch every fire runs through, the
  gateway's (`DashboardState.fire_trigger`), so it keeps every rule a fire keeps, its history
  records it as a fire with who asked for it, and it counts against the cap and the streak.

Split out of :mod:`personalclaw.dashboard.handlers.triggers`, which keeps the list, create, edit,
toggle and history routes and registers these beside them. The helpers they share (the store
accessors, ``_split_id``, ``_redact``) stay there and are imported where each handler runs, the
convention :mod:`~personalclaw.dashboard.handlers.trigger_callbacks` follows: ``triggers`` imports
this module at load, and a test that patches ``triggers.<helper>`` still reaches the code here.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiohttp import web

from personalclaw import approval_answer, record_files
from personalclaw.dashboard.state import DashboardState
from personalclaw.http_errors import json_error
from personalclaw.request_validation import bool_field, json_object_body, require_bool
from personalclaw.security import redact_values_for_display
from personalclaw.triggers import held_secrets
from personalclaw.triggers.inflight import CutAtDeadline, acting

logger = logging.getLogger(__name__)


async def api_trigger_run(request: web.Request) -> web.Response:
    """POST /api/triggers/{id}/run — run it now.

    Your Run now, and also the path the ``automation_run`` tool and ``personalclaw cron trigger``
    post to with the internal secret, naming the work the call is made for: a run of yours runs by
    hand, and one anyone else asks for fires (``_run_store``).
    Lifecycle triggers have no standalone "run" (they fire on agent events) — use
    the test endpoint instead.

    ``?dry_run=1`` (or JSON ``{"dry_run": true}``) is a **dry run**: nothing executes and
    nothing is recorded — the answer carries the gate plan and ``would_run``, the action a real
    run would dispatch, and that answer is the whole result (see ``_run_store``).

    Reads no `state` at all — the clearest evidence the manual-run path is fully
    store-backed.
    """

    from personalclaw.dashboard.handlers.triggers import (
        _CALLBACK,
        _LIFECYCLE,
        _STORE,
        _split_id,
        _trigger_store,
    )

    kind, raw = _split_id(request.match_info["id"])
    if kind == _STORE:
        return await _run_store(raw, request)
    # 🔴 A STORE trigger DOES have run records. This branch was `kind != _SCHEDULE`, so
    # every store trigger — web_watch, file, idle, run_completed, view, webhook — was told
    # `supported: false` with a reason naming LIFECYCLE triggers, a kind it is not. Three
    # fires of a `web_watch` trigger persisted three rows under `job_id="web_watch:feed"` via
    # the fire's recorder, and the endpoint reported none, so the detail panel showed "no
    # runs recorded yet" for an automation that had run three times.
    #
    # The store key is the FULL trigger id, which is exactly what `_split_id` returns as `raw` for a
    # store trigger (`store:web_watch:feed` → `web_watch:feed`) — so the same `list_for_job(raw, …)`
    # call the schedule branch makes already works. Nothing new to plumb; the branch was simply
    # written before store triggers had a run store.
    #
    # No catch-all for an unrecognised kind, deliberately: `_split_id` defaults an unknown prefix to
    # `_SCHEDULE` (a bare id is a schedule id, for backwards compatibility), so `kind` can only ever
    # be one of the four constants here — a third branch would be unreachable. Verified by driving
    # `mystery:x`, which resolves to `("schedule", "mystery:x")` and answers an empty schedule
    # history rather than a fabricated "unsupported".
    if kind == _LIFECYCLE:
        return web.json_response(
            {"error": "lifecycle triggers fire on events; use /test"}, status=400
        )
    if kind == _CALLBACK:
        return web.json_response(
            {"error": "a callback runs when the outside system that registered it calls back"},
            status=400,
        )
    # 🔴 the manual-run re-point. A store-backed clock trigger fires through the SAME path
    # `_run_store` uses for every other store kind, so a Run button and an autonomous tick fire
    # the same action the same way — including the 409 for a run already in flight, which
    # `_run_store` answers for every kind.
    store = _trigger_store()
    if store.get(raw) is not None:
        return await _run_store(raw, request)

    return web.json_response({"error": "not found"}, status=404)


#: Inbound answers may carry the user's own data; never cache them (mirrors `inbound.mcp_http`).
_NO_STORE = {"Cache-Control": "no-store"}


def _unreadable_fire(route: str, client_id: str) -> web.Response:
    """A fire refused because ``triggers.json`` cannot be read: nothing fired, and the caller is
    told only that (503), never where the file is or why. The owner is told both by the Triggers
    page and the Doctor; the audit row says which refusal it was."""
    from personalclaw.inbound import webhook as door

    return door.answer(
        json_error("service_unavailable", message=door.CANNOT_READ, status=503, headers=_NO_STORE),
        route=route,
        refused="the automations file cannot be read",
        client_id=client_id,
    )


async def api_trigger_fire(request: web.Request) -> web.Response:
    """POST /api/triggers/{id}/fire — fire a webhook automation for an outside program.

    The outside twin of `/run`, the owner's Run now: `/fire` admits a program that presents a
    sender token made for this automation (`inbound.webhook`, which holds the rules and the words),
    fences the body it sent as untrusted data, and runs the action without waiting for it. It signs
    its caller in itself, so the dashboard's sign-in lets it through (`token_auth`).

    A fire, not a run by hand: nobody answers what it runs. It is admitted as the clock's and an
    event's fires are (`service.admit_fire`), runs through the dispatch every fire runs through
    (the gateway's, `DashboardState.fire_trigger`), and is recorded as its automation's fire, so its
    hourly cap counts it and its failure streak pauses it.

    The gate, in order, the inbound surfaces' own, then the automation's:

    1. **incident** (→ 503): an active incident holds everything that starts work from outside.
    2. **this machine** (→ 403): a request from another address is refused, and told how to reach
       the door (an SSH tunnel to this machine's 127.0.0.1, or a relay here), before its token is
       read, so it cannot probe one.
    3. **sender token → client** (`clients.lookup_by_token` → 401): its bearer is checked against
       the hashed registry, honouring the client's `disabled` flag, its lifetime and its binding to
       the webhook. There is no unscoped token for this surface: a sender token is made for one
       automation. One that was revoked or ran its lifetime is told so.
    4. **its automation** (→ 403 + Security log): the client must be pinned to THIS automation
       (`scope.trigger == <id>`); `check_bindings` refuses a disagreeing pin and the equality below
       an absent one, so a client with no pin fires nothing (fail-closed).
    5. **rate** (→ 429), per sender, so one noisy program cannot starve another.
    6. **body** (→ 413, 400): capped, declared and read, and the delivery's name, when its sender
       gives one (``Idempotency-Key``, ``inbound.webhook.delivery_name``), one it can be told by.
    7. **resolve** (→ 404): only a webhook automation that is switched on fires; an unknown id,
       another kind and a paused one get one answer, so the caller learns only that nothing fired.
       Asked after the token and the pin, so a caller learns nothing of other automations, and
       once the body is in, so the admission below works on the automation as it is stored now.
       Then the automation's own grant (→ 403).
    8. **its automation's rules** (→ 429, 409): the admission every fire walks, in its order
       (`triggers.firepath`): its spacing and hourly cap, its quiet hours, its budget, a run of it
       still going. A fire it holds runs nothing, and its history keeps the typed row. Steps 7 and
       8 are taken one request at a time (`service.request_admission`), so two requests arriving
       together see each other's claim and count. A delivery its sender named, and made again
       after this automation took it from this sender (`personalclaw.received`, a week), is
       answered 202 ``already_received`` before either and fires nothing; its name is taken only
       with a fire the rules let go ahead, so a retry of one they held fires when they allow it.
    9. **fence + fire** (→ 202): the body, capped, is fenced (`framing.fence_payload`) so it reaches
       the agent as data and never as instructions, and the action runs fire-and-forget: a sender
       must not wait on an agent's turn. The dispatch screens it, as it screens every fire's.

    Every answer is one row of the inbound audit, a refusal and an accepted fire one of the Security
    log too (`webhook.answer`, `webhook.accepted`).
    """

    import time as _time

    from personalclaw.dashboard.handlers.triggers import _STORE, _split_id, _trigger_store
    from personalclaw.inbound import caps as caps_mod
    from personalclaw.inbound import clients as clients_mod
    from personalclaw.inbound import framing, tokens
    from personalclaw.inbound import webhook as door
    from personalclaw.inbound.gate import incident_problem

    trigger_id = request.match_info["id"]
    route = door.FIRE_ROUTE

    # 1) Incident — the global unattended-inbound suspension.
    incident = incident_problem()
    if incident:
        return door.answer(
            json_error(
                "service_unavailable", message=door.SUSPENDED, status=503, headers=_NO_STORE
            ),
            route=route,
            refused=incident,
        )

    # 2) This machine only, as every inbound surface: refused before any token is read.
    away = door.off_machine(request)
    if away:
        return door.answer(
            json_error("forbidden", message=away, status=403, headers=_NO_STORE),
            route=route,
            refused="a request from another address",
        )

    # 3) Sender token → client. A token this gateway made that ended is told so.
    presented = ""
    header = request.headers.get("Authorization", "")
    if header.startswith("Bearer "):
        presented = header[len("Bearer ") :].strip()
    client, reason = clients_mod.lookup_by_token(presented, door.SURFACE)
    if client is None:
        ended = tokens.ending(door.SURFACE, presented)
        return door.answer(
            json_error(
                "unauthorized",
                message=ended.sentence if ended else door.SENDER_TOKEN_NEEDED,
                status=401,
                headers=_NO_STORE,
            ),
            route=route,
            refused=(ended.reason if ended else "") or reason or "bad or missing bearer token",
        )
    client_id = client.client_id

    # 4) Its automation — the client must be pinned to THIS one. `check_bindings` refuses a
    #    disagreeing pin; the explicit equality refuses an absent one (fail-closed).
    violation = clients_mod.check_bindings(client, {"scope": {"trigger": trigger_id}})
    if not violation and str(client.scope.get("trigger", "")) != trigger_id:
        violation = (
            f"client {client_id} is not scoped to trigger {trigger_id!r} "
            f"(scope.trigger={str(client.scope.get('trigger', ''))!r})"
        )
    if violation:
        clients_mod.log_binding_violation(client_id, violation)
        pinned = bool(client.scope.get("trigger"))
        return door.answer(
            json_error(
                "forbidden",
                message=door.MADE_FOR_ANOTHER if pinned else door.MADE_FOR_NONE,
                status=403,
                headers=_NO_STORE,
            ),
            route=route,
            refused=violation,
            client_id=client_id,
        )

    # 5) Rate, per sender.
    caps = caps_mod.caps_for(client)
    peer_fallback = request.headers.get("Host", "") + "|" + (request.remote or "")
    if not caps_mod.check_rate_for_client(door.SURFACE, client_id, peer_fallback, caps):
        wait = caps_mod.retry_after_for_client(door.SURFACE, client_id, peer_fallback, caps)
        return door.answer(
            json_error(
                "rate_limited",
                message=door.too_often(wait),
                status=429,
                headers={**_NO_STORE, "Retry-After": str(wait)},
            ),
            route=route,
            refused="rate limit",
            client_id=client_id,
            rate_limited=True,
        )
    clients_mod.admitted(client)

    # 6) The body, capped: as declared, then as read.
    declared = request.content_length or 0
    if declared > caps.body_bytes:
        return door.answer(
            json_error(
                "request_too_large",
                message=door.too_large(caps.body_bytes),
                status=413,
                headers=_NO_STORE,
            ),
            route=route,
            refused="body cap (declared)",
            client_id=client_id,
        )
    body_bytes = await request.content.read(caps.body_bytes + 1)
    if len(body_bytes) > caps.body_bytes:
        return door.answer(
            json_error(
                "request_too_large",
                message=door.too_large(caps.body_bytes),
                status=413,
                headers=_NO_STORE,
            ),
            route=route,
            refused="body cap",
            client_id=client_id,
            bytes_in=len(body_bytes),
        )
    delivery, unnamed = door.delivery_name(request)
    if unnamed:
        return door.answer(
            json_error("invalid_request", message=unnamed, status=400, headers=_NO_STORE),
            route=route,
            refused="a delivery name that names none",
            client_id=client_id,
            bytes_in=len(body_bytes),
        )

    # 7) and 8) are asked under one lock per process (`service.request_admission`): two requests
    #    arriving together are resolved and admitted one after the other, as two events are, so the
    #    second sees the claim and the count the first left. The body is in before it is taken, so
    #    a slow sender holds nothing.
    from personalclaw import received
    from personalclaw.triggers import grants
    from personalclaw.triggers.ownership import is_owner_authored
    from personalclaw.triggers.service import (
        admit_fire,
        request_admission,
        retire_if_spent,
        run_admitted,
    )

    state: DashboardState = request.app["state"]
    async with request_admission():
        # 7) Resolve. Only a webhook automation of the owner's that is switched on fires. A paused
        #    one, and one written elsewhere (shown here, run where it was written), answer exactly
        #    as an unknown one does: 404 is what the inbound gate answers for a surface that is
        #    switched off (`inbound.gate.admission_problem`). The audit row says which. Read once
        #    the body is in, so the admission below writes the automation as it is stored now, not
        #    as it was before a slow sender finished.
        kind, raw = _split_id(trigger_id)
        named = (door.FIRE_DELIVERIES, trigger_id, client_id, delivery)
        if delivery and received.seen(*named):
            return door.received_again(
                web.json_response(
                    {"ok": True, "accepted": True, "trigger": raw, "already_received": True},
                    status=202,
                    headers=_NO_STORE,
                ),
                route=route,
                resources=raw,
                client_id=client_id,
                bytes_in=len(body_bytes),
            )
        store = _trigger_store()
        try:
            row = store.get(raw) if kind == _STORE else None
        except record_files.Unreadable:
            return _unreadable_fire(route, client_id)
        if row is None or row.trigger.kind != "webhook":
            why = "unknown or non-webhook trigger"
        elif not is_owner_authored(row.trigger):
            why = "the trigger was written elsewhere and runs there"
        elif not row.trigger.fires_automatically:
            why = "the trigger is switched off or paused"
        else:
            why = ""
        if why or row is None:
            return door.answer(
                json_error(
                    "not_found", message=door.NOTHING_TO_FIRE, status=404, headers=_NO_STORE
                ),
                route=route,
                refused=why,
                client_id=client_id,
            )

        # 7b) The automation's own grant (`triggers.grants`): a sender token lets a caller fire
        #     THIS automation, and says nothing about what its action may run. Refused here rather
        #     than after a 202, so the caller learns the fire did not happen; the action is not
        #     named to an outside caller, and the owner sees the grant on the Triggers page.
        if grants.missing(row.trigger):
            return door.answer(
                json_error("forbidden", message=door.NOT_ALLOWED, status=403, headers=_NO_STORE),
                route=route,
                refused="the trigger's action is not allowed to run",
                client_id=client_id,
            )

        # 8) Its automation's own rules, through the admission every fire walks, which counts a
        #    fire it lets go ahead (`run_record.count_fire`) and writes the typed row of one it
        #    holds. Not asked in a process that cannot run the fire, so nothing is counted there.
        dispatch = state.fire_trigger
        if dispatch is None:
            return door.answer(
                json_error(
                    "service_unavailable", message=door.NOT_RUNNING, status=503, headers=_NO_STORE
                ),
                route=route,
                refused="no automations run in this process",
                client_id=client_id,
            )
        now = _time.time()
        try:
            admission = await admit_fire(
                store, row.trigger, now=now, base_dir=store.base_dir, holder=f"webhook:{int(now)}"
            )
        except record_files.Unreadable:
            return _unreadable_fire(route, client_id)
        if not admission.allowed:
            return door.answer(
                door.held(admission.decision.gate, headers=_NO_STORE),
                route=route,
                refused=admission.decision.reason or admission.decision.gate,
                client_id=client_id,
                bytes_in=len(body_bytes),
            )
        retire_if_spent(store, row.trigger)
        if delivery:
            received.note(*named)

    # 9) Fence the untrusted body, then fire the action fire-and-forget: a webhook sender must not
    #    block on an agent's turn. Tracked on `state._background_tasks` so the task is not
    #    garbage-collected mid-run, the idiom every fire-and-forget handler here follows; the claim
    #    the admission took is given back when the run settles.
    fenced = framing.fence_payload(
        body_bytes.decode("utf-8", errors="replace"),
        surface=door.SURFACE,
        client_id=client_id,
        detail=raw,
        caps=caps,
    )
    payload = {"trigger_id": raw, "body": fenced, "source": "webhook.fire"}
    task = asyncio.create_task(
        run_admitted(dispatch, row.trigger, payload, event="webhook.fire", base_dir=store.base_dir)
    )
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)

    door.accepted(route=route, resources=raw, client_id=client_id, bytes_in=len(body_bytes))
    return web.json_response(
        {"ok": True, "accepted": True, "trigger": row.trigger.id}, status=202, headers=_NO_STORE
    )


async def _run_store(raw: str, request: web.Request) -> web.Response:
    """Run one store-backed trigger (file/web_watch/idle/…) now, for whoever asked.

    Who asked decides which run it is (`run_source.of_request`): a run of YOURS (Run now in
    PersonalClaw, ``personalclaw cron trigger`` typed at a terminal) runs by hand
    (:func:`_run_yours`), and a run anyone else asks for, an agent, an app, another automation's
    own work or a program, is the automation firing (:func:`_run_asked`).

    A `dry_run` reports the gate plan of the run the asker would start (which gates it
    enforces and which it passes over) without executing — that reuses `tools.run`, so the API and
    the chat tool answer identically. A real run dispatches the trigger's declared action through
    the SAME action-provider registry every fire uses, so a Run button and an autonomous fire
    execute the same action the same way.
    """

    from personalclaw.dashboard.handlers.triggers import (
        _read_only_refusal,
        _redact,
        _trigger_store,
    )
    from personalclaw.triggers import run_source
    from personalclaw.triggers import tools as T

    store = _trigger_store()
    row = store.get(raw)
    if row is None:
        return web.json_response({"error": "not found"}, status=404)
    # Someone else's automation is not run here, by hand or for anyone who asks, nor rehearsed.
    if (refused := _read_only_refusal(row)) is not None:
        return refused
    by = run_source.of_request(request)

    dry_run = request.query.get("dry_run", "") in ("1", "true", "yes")
    if not dry_run:
        dry_run = bool_field(await json_object_body(request), "dry_run", default=False)

    if dry_run:
        # Reuse tools.run for the gate plan — the API and the chat tool report identically.
        result = T.run(store, trigger_id=raw, dry_run=True, yours=run_source.yours(by))
        # 🔴 THE RESPONSE IS THE RESULT. A dry run executes nothing, records no run and moves no
        # `last_run_ts`, so this answer is the only place its outcome will ever exist. The Run
        # button used to treat it as a started run and wait for a history row that never came —
        # "Running…" for as long as the panel stayed open. `would_run` is the resolved action in
        # the one canonical `{provider, config}` shape, so a surface can say what a real run would
        # do without re-deriving the two stored action shapes itself.
        from personalclaw.triggers.schedule_view import _inline_action

        # Masked like the list row: this answer shows the same action, so its prompt reaches the
        # page masked here too (`tools.run` masks `result` and `text` the same way).
        return web.json_response(
            {
                "ok": result.ok,
                "name": _redact(row.trigger.name),
                "result": result.data,
                "text": result.text,
                "would_run": redact_values_for_display(
                    held_secrets.shown_action(_inline_action(row.trigger))
                ),
            }
        )

    if row.errors:
        return web.json_response(
            {"error": f"{raw} has a parse error and cannot run ({row.errors[0].message})"},
            status=400,
        )
    # 🔴 The kill switch, on this path too, whoever asked. This handler dispatches directly rather
    # than through `tools.run`, so enforcing it only there would leave the Run button in the UI
    # firing during an incident — the exact surface an operator is most likely to hit. 200, not
    # 4xx: a guardrail decision is not a malformed request (the rule the event-trigger `/test`
    # follows).
    refusal = T.manual_refusal()
    if refusal:
        return web.json_response({"ok": False, "name": row.trigger.name, "refused": refusal})
    # 🔴 THE GRANT, for every trigger (`triggers.grants`), whoever asked. This route is not only
    # the owner's Run button: the chat's `automation_run` and `personalclaw cron trigger` post here
    # too. Measured on `main`: an enabled `bash` schedule with an empty capability block ran its
    # command from here. Both dispatches refuse the same row, so no caller can forget; asked here
    # as well so the answer is the refusal, in words that say which grant and how the owner gives
    # it.
    from personalclaw.triggers import grants

    missing = grants.missing(row.trigger)
    if missing:
        return web.json_response(
            {
                "ok": False,
                "name": row.trigger.name,
                "refused": grants.refusal(row.trigger, missing),
            }
        )
    if run_source.yours(by):
        return await _run_yours(raw, row, request)
    return await _run_asked(raw, request, by=by)


async def _run_yours(raw: str, row: Any, request: web.Request) -> web.Response:
    """Your Run now: a run by hand, which the hourly cap, spacing, the fire budget and the failure
    streak pass over.

    A PAUSED trigger still runs (pausing means "stop firing on your own", and refusing a
    hand-driven run would remove the main way you test one before switching it back on), and so
    do quiet hours and duty limits pass over it. It never passes over the injection screen, the
    capability allowlist, the kill switch or a run still going — the boundary
    `tools.MANUAL_NEVER_BYPASSES` pins. The capability allowlist is enforced in
    `_run_store` and in `_dispatch_store_action`, which is what makes that true.
    """
    from personalclaw.dashboard.handlers.triggers import _last_run_status_for, _trigger_store

    # A run already in flight, whoever started it: the claim a tick fire holds, or the one a Run now
    # holds while it runs (`_dispatch_store_action`). This was asked for a clock trigger only, and
    # nothing held a claim for a Run now, so a second click ran the action again beside the first.
    # Read from the CLAIM store — cross-process, unlike the process-local dict it replaced.
    from personalclaw.triggers import claims as _claims

    if _claims.is_running(raw, base_dir=_trigger_store().base_dir):
        return web.json_response({"error": "already running", "running": True}, status=409)
    # 🔴 `ok` REPORTS WHETHER THE ACTION RAN (#395). This answered `ok: True` unconditionally, with
    # the failure carried as prose in `result` — so "no action provider configured" arrived as an
    # HTTP 200 success and every caller that checks a status code or an `ok` flag (the two Run
    # buttons, the `automation_run` MCP runner) read a no-op as a completed run.
    # Still 200, not 4xx: the request was understood and answered honestly, and a trigger whose
    # action cannot be resolved is not a malformed request — the same rule the kill-switch refusal
    # and the event-trigger `/test` already follow.
    ran, note = await _dispatch_store_action(
        row.trigger,
        {"trigger_id": raw, "manual": True},
        state=request.app["state"],
    )
    paused_note = "" if row.trigger.enabled else " (paused — this run does not re-enable it)"
    return web.json_response(
        {
            "ok": ran,
            "name": row.trigger.name,
            "result": note + paused_note,
            # The status the run recorded — "waiting" for one that stopped for you, "launched" for
            # one that only started work — so a Run button says what the run's history row says,
            # not "finished" for every run that did not fail. Read back as the list row reads its
            # `last_run_status`: the dispatch awaited its recorder, so the newest row is this run's.
            # Empty when nothing ran, since no row was recorded.
            "status": _last_run_status_for(raw) if ran else "",
        }
    )


#: What a run nobody answers says when its automation is not firing now, by the automation's state.
#: Its owner can still run it by hand from its page.
_NOT_FIRING: dict[str, str] = {
    "autopaused": (
        "This automation paused itself after its runs kept failing, so this request fired "
        "nothing. Its owner can see why on its page and switch it back on."
    ),
    "parked": (
        "This automation is waiting until what it needs is back, so this request fired nothing. "
        "It fires again on its own once it is."
    ),
    "quarantined": (
        "This automation is held until its owner looks at the input it refused, so this request "
        "fired nothing."
    ),
}
_SWITCHED_OFF = (
    "This automation is switched off, so this request fired nothing. Its owner can switch it on, "
    "or run it from its page."
)
#: A ``manual`` automation, which runs only when its owner runs it.
_OWNER_RUNS_IT = "This automation runs only when its owner runs it, so this request ran nothing."
#: A row written on another machine, which runs there.
_RUNS_ELSEWHERE = (
    "This automation was written elsewhere and runs there, so this request ran nothing here."
)
#: A process that runs no automations.
_NOT_RUNNING = "This PersonalClaw is not running its automations, so this request fired nothing."
#: What a run of yours answers when the deadline reaper ended its action (`reaper.reap_one`, which
#: writes the run's row).
_CUT_AT_THE_DEADLINE = "cut off: it ran past its deadline, so its action was ended"


def _why_not_firing(trigger: Any) -> str:
    """Why a run asked for by someone other than you does not fire *trigger* now, or ``""``.

    A fire of an automation that is not firing on its own: switched off, paused by you or by its
    own failures, parked, quarantined, or one that only you run. A run you ask for runs it anyway,
    and nobody else's may, or an agent could go on running an automation its failures paused.
    """
    from personalclaw.triggers.ownership import is_owner_authored

    if not is_owner_authored(trigger):
        return _RUNS_ELSEWHERE
    if trigger.kind == "manual":
        return _OWNER_RUNS_IT
    if trigger.fires_automatically:
        return ""
    return _NOT_FIRING.get(str(trigger.state or ""), _SWITCHED_OFF)


async def _run_asked(raw: str, request: web.Request, *, by: str) -> web.Response:
    """A Run now someone other than you asked for: the automation FIRING, held to every rule a fire
    keeps. *by* is who asked (`triggers.run_source`): an agent, an app, another automation's own
    work or a program.

    Nobody answers what it runs, so it is not a run by hand. It was one: recorded ``manual``, which
    the hourly cap and the failure streak both pass over, so an agent capped at two runs an hour
    ran its automation on every call, and one that failed on every call never paused. It ran an
    automation its failures had paused, and through the attended dispatch, so it read as somebody
    watching to every check that asks.

    Now it is admitted as the clock's, an event's and a webhook's fires are (`service.admit_fire`:
    spacing, the hourly cap, quiet hours, duty, the budget, a run still going, what it works with),
    resolved and admitted one request at a time (`service.request_admission`), and only while the
    automation fires on its own (:func:`_why_not_firing`). A fire its rules hold answers ``429``
    (its cap or its spacing) or ``409`` ``fire_held`` in the words every door a fire comes in by
    answers (`triggers.held`), and its history keeps the typed row. A fire they let through runs
    through the dispatch every fire runs through (`DashboardState.fire_trigger`), which records it
    as a fire saying who asked, counts it against the cap and the streak, and judges what it runs
    as nobody's to answer; the answer says how it went, from the row it wrote.
    """
    import time as _time

    from personalclaw.dashboard.handlers.triggers import _redact, _runs_store, _trigger_store
    from personalclaw.triggers import held
    from personalclaw.triggers.claims import asked_holder
    from personalclaw.triggers.service import (
        admit_fire,
        request_admission,
        retire_if_spent,
        run_admitted,
    )

    state: DashboardState = request.app["state"]
    dispatch = state.fire_trigger
    if dispatch is None:
        return json_error("service_unavailable", message=_NOT_RUNNING, status=503)
    store = _trigger_store()
    async with request_admission():
        # Read again under the lock, so the admission writes the automation as it is stored now.
        row = store.get(raw)
        if row is None:
            return web.json_response({"error": "not found"}, status=404)
        trigger = row.trigger
        why = _why_not_firing(trigger)
        if why:
            return json_error("fire_held", message=why, status=409)
        now = _time.time()
        admission = await admit_fire(
            store,
            trigger,
            now=now,
            base_dir=store.base_dir,
            holder=asked_holder(by, at=now),
            source=by,
        )
        if not admission.allowed:
            gate = str(getattr(admission.decision, "gate", "") or "")
            if gate in ("incident", "capability"):
                # Asked above, in words that say what to do; held here only by a change between.
                return web.json_response(
                    {
                        "ok": False,
                        "name": trigger.name,
                        "refused": admission.decision.reason or gate,
                    }
                )
            status, sentence = held.held(gate)
            return json_error("fire_held", message=sentence, status=status)
        retire_if_spent(store, trigger)
    run_id = await run_admitted(
        dispatch,
        trigger,
        {"trigger_id": raw, "asked_by": by},
        event=f"{by}.run",
        base_dir=store.base_dir,
        source=by,
    )
    ran, note, recorded = _how_it_went(await _runs_store().get_run(raw, run_id) if run_id else None)
    return web.json_response(
        {
            "ok": ran,
            "name": _redact(trigger.name),
            "result": note,
            "status": recorded if ran else "",
        }
    )


#: The statuses of a run that did its work, or started it (`schedule_history.ScheduleRun.status`).
_RAN = frozenset(
    {"success", "ran_late", "degraded", "skipped_noop", "launched", "queued", "waiting"}
)


def _how_it_went(row: dict[str, Any] | None) -> tuple[bool, str, str]:
    """What a fire's history *row* says of its run: whether it ran, the line the answer gives, and
    its status — the words a run of yours answers with (:func:`_dispatch_store_action`)."""
    if row is None:
        return False, "the run left no record of how it went", ""
    status = str(row.get("status") or "")
    if status == "waiting":
        return True, str(row.get("summary") or "Waiting for you."), status
    if status in _RAN:
        return True, "ran", status
    why = str(row.get("error") or row.get("summary") or status)
    if status in ("failure", "timeout"):
        return False, f"failed: {why}", status
    return False, why, status


async def api_trigger_answer(request: web.Request) -> web.Response:
    """POST /api/triggers/{id}/answer — answer the question a trigger's action stopped on.

    Body ``{resume_token, answer}``, ``answer`` a boolean. The token is the park's
    (`triggers.parks`), single-use: a double click runs nothing twice. Approve runs the trigger's
    action once more, now, through the Run button's own dispatch — the same grants, the same
    capability fence — with the answer on that dispatch (`ActionContext.answer`), so the browse
    action you confirmed a sign-in for goes on to the run. Deny closes the question; the trigger
    asks again the next time its action stops. The refusals a Run button honours are read BEFORE
    the token is spent, so a refused answer leaves the question answerable.

    Only you answer it (`approval_answer`). An agent's tool reaches this route with the gateway's
    internal secret (`/api/triggers` is a mixed internal path, for `/run`), and it is refused 403
    `approval_owner_only` with an audit row, before anything about the trigger is read.
    """

    from personalclaw.dashboard.handlers.triggers import _split_id, _trigger_store
    from personalclaw.hooks import LIFECYCLE_TRIGGER_PREFIX
    from personalclaw.triggers import parks
    from personalclaw.triggers import tools as T

    _kind, raw = _split_id(request.match_info["id"])
    refused = approval_answer.forbidden(
        request, what=f"park:{raw}", asked_by=approval_answer.trigger(raw).label
    )
    if refused is not None:
        return refused
    body = await json_object_body(request)
    answer = require_bool(body, "answer")
    token = str(body.get("resume_token", "") or "")
    if raw.startswith(LIFECYCLE_TRIGGER_PREFIX):
        return await _answer_held_hook(request, raw, answer=answer, token=token)
    row = _trigger_store().get(raw)
    if row is None:
        # Deleted since it asked: there is nothing left to run, so the question goes too.
        parks.withdraw(raw, state=request.app["state"])
        return json_error(
            "not_found",
            message="This trigger no longer exists, so there is nothing to run.",
            status=404,
        )
    if answer:
        refusal = T.manual_refusal()
        if refusal:
            return web.json_response({"ok": False, "name": row.trigger.name, "refused": refusal})
    asked = parks.load(raw)
    park = parks.claim(raw, token)
    if park is None:
        return await _park_gone(row.trigger, asked)
    parks.close_row(request.app["state"], raw)
    if not answer:
        if park.held:
            # A held fire you declined: its history says so, and nothing runs.
            await _record_held(row.trigger, why="You declined to run this held fire.")
        return web.json_response(
            {"ok": True, "approved": False, "name": row.trigger.name, "result": "declined"}
        )
    # A held fire runs with its own payload, as the screen and the fence left it: the webhook's
    # request or the event that fired it. An action's own question is answered on its one run.
    ran, note = await _dispatch_store_action(
        row.trigger,
        {**park.payload, "trigger_id": raw, "manual": True},
        event="manual.answer",
        answer=None if park.held else True,
        state=request.app["state"],
        held=park if park.held else None,
    )
    return web.json_response(
        {
            "ok": ran,
            "approved": True,
            "name": row.trigger.name,
            "result": note,
            # The run it started stopped for you again (a sign-in page mid-run): a NEW question,
            # with its own row — the answer's surface says so rather than "it ran".
            "waiting": parks.load(raw) is not None,
        }
    )


async def _answer_held_hook(
    request: web.Request, raw: str, *, answer: bool, token: str
) -> web.Response:
    """The answer to a lifecycle trigger's held fire (`hooks._withhold`), whose park is keyed by
    the hook's trigger id (``lifecycle:<id>``), which no stored trigger's id is. Approve runs the
    hook's action once for the event it held, as your run, and Deny records that you declined
    (`hooks.ScriptHookStore.answer_held`). The refusals a Run button honours are read before the
    token is spent, as for a stored trigger, so a refused answer leaves the question answerable."""
    from personalclaw.dashboard.handlers.triggers import _hook_store, _redact
    from personalclaw.hooks import LIFECYCLE_TRIGGER_PREFIX
    from personalclaw.triggers import parks
    from personalclaw.triggers import tools as T

    state = request.app["state"]
    hooks = _hook_store(state)
    hook_id = raw[len(LIFECYCLE_TRIGGER_PREFIX) :]
    hook = hooks.get(hook_id)
    if hook is None:
        parks.withdraw(raw, state=state)
        return json_error(
            "not_found",
            message="This lifecycle trigger no longer exists, so there is nothing to run.",
            status=404,
        )
    name = hook.name or hook.provider
    if answer:
        refusal = T.manual_refusal()
        if refusal:
            return web.json_response({"ok": False, "name": name, "refused": refusal})
    asked = parks.load(raw)
    park = parks.claim(raw, token)
    if park is None:
        return await _park_gone(None, asked)
    parks.close_row(state, raw)
    result = await hooks.answer_held(hook_id, park, approved=answer)
    if not answer:
        return web.json_response(
            {"ok": True, "approved": False, "name": name, "result": "declined"}
        )
    ran = result is not None and not result.error
    note = "ran" if ran else f"failed: {_redact(result.error if result else 'it is gone')}"
    return web.json_response(
        {"ok": ran, "approved": True, "name": name, "result": note, "waiting": False}
    )


async def _park_gone(trigger: Any, asked: Any) -> web.Response:
    """The answer to a question that no longer takes one. A stored trigger's held fire that lapsed
    unanswered is recorded in its history, so the fire it held does not just vanish (a lifecycle
    trigger's, *trigger* None, keeps no history of runs to record it in)."""
    from personalclaw.triggers import parks

    if asked is not None and asked.held and parks.expired(asked):
        if trigger is not None:
            await _record_held(trigger, why="It waited for your yes, and nobody answered in time.")
        return json_error(
            "trigger_park_gone",
            message=(
                "This held fire waited too long for an answer, so it lapsed and did not run — "
                "run the automation again if it should."
            ),
            status=409,
        )
    return json_error(
        "trigger_park_gone",
        message=(
            "This question was already answered, or the trigger no longer waits on it — "
            "run it again to be asked afresh."
        ),
        status=409,
    )


async def _record_held(trigger: Any, *, why: str) -> None:
    """Record what became of a held fire that did not run, as a run of yours refused for *why*,
    in the home the handlers read. Never raises."""
    from personalclaw.dashboard.handlers.triggers import _runs_store, _trigger_store
    from personalclaw.triggers import run_source
    from personalclaw.triggers.run_record import record_refusal

    try:
        await record_refusal(
            trigger, why=why, source=run_source.YOU, store=_trigger_store(), runs=_runs_store()
        )
    except Exception:  # noqa: BLE001 - the answer stands whether or not its record lands
        logger.warning("could not record a held fire of %s", trigger.id, exc_info=True)


async def _dispatch_store_action(
    trigger: Any,
    payload: dict[str, Any],
    *,
    event: str = "manual.run",
    late: str = "",
    answer: Any = None,
    state: Any = None,
    held: Any = None,
) -> tuple[bool, str]:
    """Run a store trigger's declared action through the action-provider registry, for YOU: a run
    of yours by hand (`triggers.run_source.YOU`). Every caller has established that you asked —
    `_run_store` (`run_source.of_request`), the answer route (`approval_answer`, which only you
    pass) and the restart review (a route only your sign-in reaches); a run anyone else asks for
    is a fire, and never comes here (`_run_asked`).

    The same path `gateway._fire_file_trigger` uses — a manual Run and an autonomous fire share one
    dispatch so their behaviour cannot drift. Returns `(ran, note)`: whether the action actually
    executed, and a short status string for the run result.

    `event` labels the source to the action provider the way `gateway._fire_store_trigger` does
    (`file.changed`, `trigger.chained`): a Run now keeps the default `manual.run`, an answer passes
    `manual.answer` and the restart review's Run now `review.run_now`. It is a label only — the
    dispatch is the ONE path a run by hand takes, not a per-caller fork.

    🔴 BOTH ACTION SHAPES, because a real store holds both (#395). This read the FLAT
    `workflow["provider"]` only, and every trigger the API/CLI/app-reconciler/digest writes nests
    its action under `workflow["inline"]` — so `provider_name` was None for essentially every stored
    row and the Run button was a silent no-op on all of them. The docstring above claimed this path
    "cannot drift" from the autonomous fire while `gateway._fire_store_trigger` unwrapped `inline`
    and this one did not. `schedule_view._inline_action` and `screen.requested_capabilities` both
    document the same two-shape contract; this now matches the idiom all three use.

    Provider AND config come from the SAME resolved dict. Taking the provider from `inline` and the
    config from the outer dict would run the right action with an empty config — a worse failure
    than the no-op, because it looks like it worked.

    `ran` is returned rather than folded into the note because the caller answers HTTP `ok` with it:
    a run that resolved no provider is not a success, and reporting `ok: true` for it is what let
    this bug hide behind a 200 for a whole release.

    `late` is the review's reason when this run stands in for a slot that did not run (a missed
    fire, or a run a restart interrupted): the recorded row then says the run was late, and why.

    `state` is the dashboard state the run is reported through, on the trigger's route, as a
    scheduled fire's is (`delivery.report_run`): what the action produced, or why it failed. The
    route was consulted by the scheduled fire alone, so a Run now of a trigger set to report to a
    chat channel told that channel nothing. An action that only started its work reports when that
    work ends, as it does for a fire (`delivery.says_nothing_now`).

    🔴 NOTHING RUNS WITHOUT ITS GRANT. Every run of yours reaches its action here — Run now, an
    answer, the restart review's Run now — and none of them walks `service.admit_fire`, where the
    fence lives for a fire. So the grant is checked HERE, the one place they share, and a refusal
    is `(False, <what is missing and how to allow it>)`. Measured on `main` before it was checked
    here: an ungranted `bash` action ran from each of them.

    You answer what a run of yours runs, as you do your own commands, so it is not asked the action
    denylist's rules for work nobody answers. A run nobody answers is a fire, which the fire's
    dispatch asks them of.
    """
    import time

    from personalclaw.action_providers import ActionContext, get_action_provider
    from personalclaw.action_providers.registry import _ensure_default_providers_registered
    from personalclaw.filled_secrets import handed, masked, masked_answer
    from personalclaw.triggers import cannot_run, grants
    from personalclaw.triggers import secrets as trigger_secrets

    workflow = trigger.workflow or {}
    inline = workflow.get("inline") if isinstance(workflow.get("inline"), dict) else None
    action = inline or workflow
    provider_name = str(action.get("provider") or "")
    # A run with nothing it can run is refused as a fire with nothing is (`triggers.cannot_run`):
    # its row, its last run, and its owner told once.
    if cant_start := cannot_run.before_its_action(provider_name):
        return await _refused(trigger, cant_start, state=state)
    _ensure_default_providers_registered()
    provider = get_action_provider(provider_name)
    if provider is None:
        return await _refused(trigger, cannot_run.missing_action(provider_name), state=state)
    missing = grants.missing(trigger)
    if missing:
        refusal = grants.refusal(trigger, missing)
        logger.info("trigger %s not run (%s): %s", getattr(trigger, "id", ""), event, refusal)
        return False, refusal
    # `{{secret:KEY}}` filled here as a fire fills it (`secrets.resolve_for`): this path handed the
    # provider the placeholder itself, so a Run now sent `{{secret:KEY}}` where the fire sent the
    # value, and a secret that is not stored is refused as the fire refuses it. What the action
    # answers, or raises, is masked of each value filled in before it is recorded, told or answered.
    written = action.get("config") or {}
    try:
        config, filled = trigger_secrets.resolve_for(
            provider, written, trigger_id=str(getattr(trigger, "id", "") or "")
        )
    except trigger_secrets.UnresolvedSecret as exc:
        return await _refused(trigger, cannot_run.missing_secret(exc), state=state)
    # 🔴 RECORD THE RUN (#308). #702 made this path resolve and dispatch the nested action, but it
    # recorded NOTHING — no `ScheduleRunStore` row, no `last_run_ts` stamp. So the action ran while
    # `GET .../history` gained no row and the trigger's last-run stamp never moved, and the UI's
    # completion watcher (`ScheduleDetail`/`StoreTriggerDetail`) waited on a `last_run_ts` that
    # would never change — the "Running…" pill stuck forever. It is recorded by the one recorder a
    # fire is recorded by (`run_record.record_run`), as yours: its stamps moved, and neither the
    # fire meters (`run_count`, the `max_fires` budget a Run button must not spend, or a user
    # testing an automation could lock themselves out of it) nor its health. A run of yours is no
    # event's, so it is handed no account of one (`ActionContext.fire_facts`).
    from personalclaw.triggers import delivery
    from personalclaw.triggers.delivery import status_url

    # The same `status_url` the autonomous path hands the provider, so a hand-run notify links back
    # to its trigger exactly as a scheduled one does.
    ctx = ActionContext(
        event=event,
        # An approved held fire's own (`parks.hold_fire`): its `$CONTEXT` line, what started it and
        # the files it is about, as its door left them. A run of yours otherwise has none.
        context=str(getattr(held, "context", "") or ""),
        fire_facts=str(getattr(held, "fire_facts", "") or ""),
        fire_files=tuple(getattr(held, "fire_files", ()) or ()),
        payload=payload,
        status_url=status_url(trigger_id=str(getattr(trigger, "id", "") or "")),
        trigger_id=str(getattr(trigger, "id", "") or ""),
        # A person's answer to this trigger's park (`api_trigger_answer`), on the one dispatch it
        # starts: the browse action you confirmed a sign-in for goes on to the run.
        answer=answer,
        secret_references=trigger_secrets.handed(provider, config),
    )
    trigger_id = str(getattr(trigger, "id", "") or "")
    from personalclaw.triggers.firepath import action_timeout

    started = time.time()
    # 🔴 A RUN NOW HOLDS THE TRIGGER'S CLAIM WHILE IT RUNS, as a tick fire does. It held none: the
    # Run button's "already running" read a claim only a tick writes, so a second click ran the
    # action again beside the first, a tick could fire beside it whatever its `overlap` said, and
    # a gateway that died under it left nothing the boot pass could close.
    from personalclaw.triggers.claims import hand_run_holder

    holder = hand_run_holder(event, at=started)
    claimed = _hold_claim(trigger_id, holder=holder, now=started)
    from personalclaw.guardrails.policy import unattended_dispatch_key
    from personalclaw.net.policy import egress_held_to
    from personalclaw.triggers.calendar import run_scope

    try:
        # The same floor a scheduled fire gets (`firepath.action_timeout`): this passed none, so a
        # `bash` Run now was cut off at 30s where its scheduled fire had 300s. And the same egress
        # tier: what the action reaches is held to the identity a fire of this trigger runs under,
        # since a Run now is a run of the automation too. So is what it spends: its own run scope,
        # held to the automation's `max_cost_usd_per_run` as its fire's is (`calendar.run_scope`).
        # And what it writes itself as it runs is masked of each value filled in, as a fire's is.
        with (
            run_scope(trigger),
            egress_held_to(unattended_dispatch_key(f"trigger:{trigger_id}")),
            handed(filled),
        ):
            # As a task of its own, as a fire's is, so the deadline reaper can end it alone
            # (`triggers.inflight`).
            result = await acting(
                trigger_id, provider.execute(config, ctx, timeout=action_timeout(provider_name))
            )
    except asyncio.CancelledError:
        # A stop or a restart cut it off. A cancellation is not an `Exception`, so the branch below
        # never saw it and the run was recorded nowhere; recorded now, before it goes on its way.
        _record_stopped_run(trigger_id, started=started)
        raise
    except CutAtDeadline:
        # The deadline reaper ended it (`reaper.reap_one`), and wrote the run's one row.
        return False, _CUT_AT_THE_DEADLINE
    except Exception as exc:  # noqa: BLE001 - a failed manual run is RECORDED, not raised (#308)
        said = masked(f"{type(exc).__name__}: {exc}", filled)
        await _record_hand_run(trigger, started=started, exc=exc, error=said, state=state)
        delivery.report_run(state, trigger, ok=False, error=said)
        return False, f"failed: {said}"
    finally:
        if claimed is not None:
            _give_back_claim(trigger_id, holder=holder, root=claimed)
    result = masked_answer(result, filled)
    await _record_hand_run(trigger, started=started, result=result, late=late, state=state)
    from personalclaw.schedule_history import failure_for_result, summary_for_result

    ok = result is None or bool(getattr(result, "success", True))
    if not (ok and delivery.says_nothing_now(result)):
        delivery.report_run(
            state,
            trigger,
            ok=ok,
            summary=summary_for_result(result) if ok else "",
            error="" if ok else failure_for_result(result),
        )
    if not ok:
        return False, f"failed: {failure_for_result(result)}"
    from personalclaw.triggers import parks

    if parks.parked(result):
        # It ran and stopped for you. Every caller reports this note — the MCP `automation_run`,
        # the restart review's Run now — and "ran" read as done, so it is the row's own line.
        return True, parks.waiting_line(result)
    return True, "ran"


async def _refused(trigger: Any, why: str, *, state: Any) -> tuple[bool, str]:
    """A run of yours refused before its action ran, because it has nothing it can run, recorded
    and told as a fire's refusal is (`triggers.cannot_run`), in the home the handlers read. The
    dispatch's answer for it: not run, and *why*."""
    from personalclaw.dashboard.handlers.triggers import _runs_store, _trigger_store
    from personalclaw.triggers import cannot_run, run_source

    await cannot_run.refuse(
        trigger,
        why,
        source=run_source.YOU,
        state=state,
        store=_trigger_store(),
        runs=_runs_store(),
    )
    return False, why


def _hold_claim(trigger_id: str, *, holder: str, now: float) -> Any:
    """Take the trigger's claim for a run of yours; the root it was written under, or None.

    None when a run already holds it — an answer's run beside a tick's run keeps the tick's claim
    rather than replacing it, so the tick's own release stays the one that frees it — or when it
    could not be written. Never raises: the claim is bookkeeping about the run, and a run that
    could not note itself still runs, as it did before it noted anything.
    """
    try:
        from personalclaw.dashboard.handlers.triggers import _trigger_store
        from personalclaw.triggers import claims
        from personalclaw.triggers.scheduling import Claim

        root = _trigger_store().base_dir
        if not trigger_id or claims.read_claim(trigger_id, now=now, base_dir=root) is not None:
            return None
        claims.write_claim(
            Claim(trigger_id=trigger_id, holder=holder, claimed_at=now), base_dir=root
        )
        return root
    except Exception:  # noqa: BLE001 - see the docstring
        logger.debug("could not hold the claim for a hand run of %s", trigger_id, exc_info=True)
        return None


def _give_back_claim(trigger_id: str, *, holder: str, root: Any) -> None:
    """Drop the claim `_hold_claim` took, only while it is still this run's. Never raises.

    A tick whose `overlap` lets it fire beside a hand run writes its own claim over this one, and
    dropping that would free a run still in flight: a Run now could start beside it, and a gateway
    that died under it would leave the boot pass nothing to close. One that no longer reads (it
    expired) is dropped, as the executor drops its own.
    """
    try:
        from personalclaw.triggers import claims

        held = claims.read_claim(trigger_id, base_dir=root)
        if held is None or held.holder == holder:
            claims.release_claim(trigger_id, base_dir=root)
    except Exception:  # noqa: BLE001 - an undropped claim expires on its own
        logger.debug("could not give back the claim of a hand run of %s", trigger_id, exc_info=True)


def _record_stopped_run(trigger_id: str, *, started: float) -> None:
    """Record a run of yours a stop or a restart cut off (`reaper.record_stopped_run`). Never
    raises.

    The row says it was yours, its stamps move as a run of yours moves them, and the trigger's
    health is left alone, as that run's own record leaves it (`run_record.record_run`); the card
    waits on the review like any interrupted run's, and the next start announces it.
    """
    try:
        from personalclaw import restart_request
        from personalclaw.dashboard.handlers.triggers import _trigger_store
        from personalclaw.triggers import reaper, run_source

        store = _trigger_store()
        reaper.record_stopped_run(
            trigger_id,
            started_at=started,
            restarting=restart_request.pending() is not None,
            source=run_source.YOU,
            store=store,
            base_dir=store.base_dir,
        )
    except Exception:  # noqa: BLE001 - the stop goes on whether or not this lands
        logger.warning("could not record a hand run a stop cut off: %s", trigger_id, exc_info=True)


async def _record_hand_run(
    trigger: Any,
    *,
    started: float,
    result: Any = None,
    exc: BaseException | None = None,
    error: str = "",
    late: str = "",
    state: Any = None,
) -> None:
    """Record a run of yours through the one recorder, in the home the handlers read: their
    trigger store and run history (`triggers._trigger_store`, `triggers._runs_store`). *error* is
    what the row says of *exc*. Never raises, as the recorder does not: losing a run record is
    recoverable, losing the response is not."""
    from personalclaw.dashboard.handlers.triggers import _runs_store, _trigger_store
    from personalclaw.triggers import run_source
    from personalclaw.triggers.run_record import record_run

    try:
        store, runs = _trigger_store(), _runs_store()
    except Exception:  # noqa: BLE001 - see the docstring
        logger.debug("could not open the stores to record a hand run of %s", trigger, exc_info=True)
        return
    await record_run(
        trigger,
        started_at=started,
        result=result,
        exc=exc,
        error=error,
        late=late,
        source=run_source.YOU,
        store=store,
        runs=runs,
        state=state,
    )


async def api_trigger_view_render(request: web.Request) -> web.Response:
    """POST /api/triggers/view/render — the `view` kind's production render caller.

    🔴 THE WIRING THIS CLOSES. `pull_on_view` ships a complete `view`-kind runtime — TTL decide,
    freshness sidecar, render fan-out — whose ONLY caller was its own tests, so `surface_binding`
    was set by authors and read by nothing: a `view` trigger could never actually fire. A real
    render surface (an artifact opening, a dashboard tile mounting) POSTs `{surface}` here as it
    renders; every bound `view` trigger past its TTL refreshes, the rest serve cache.

    It is NOT a poll. A `view` trigger must cost nothing when nobody is looking, so the
    runtime is a function a RENDER calls — a background loop would reintroduce the 1440-run-dirs-a-
    day cost the kind exists to avoid. The `pull_on_view` import is function-local for exactly that
    reason: the gateway module must never import it as a loop (the `test_triggers_chain` runtime map
    and `test_NO_background_loop_polls_this_kind` guard depend on it).

    A FIRE. A refresh is the automation firing because a surface rendered, with nobody answering
    what it runs, whoever opened the surface: it is admitted as every fire is
    (`service.admit_fire`: the incident, its hourly cap, its quiet hours, a refresh still running)
    and runs through the dispatch every fire runs through (`DashboardState.fire_trigger`), so it is
    recorded as its automation's fire. One the admission holds serves cache, saying why.

    FIRE-AND-FORGET. A synchronous HTTP render must never block on an LLM turn, so each refresh is
    scheduled on the event loop and the decision (what refreshed, what served cache) returns
    immediately — the same background-task idiom the webhook-agent and MCP-probe handlers use.

    A surface with no bound `view` triggers is a 200 with empty lists, not an error: most renders in
    the product bind no trigger, and a 4xx there would make every artifact-open log a failure.
    """

    import time as _time

    from personalclaw.dashboard.handlers.triggers import _trigger_store
    from personalclaw.triggers import pull_on_view as _view
    from personalclaw.triggers.service import (
        admit_fire,
        request_admission,
        retire_if_spent,
        run_admitted,
    )

    state: DashboardState = request.app["state"]
    body = await json_object_body(request)
    surface = str((body or {}).get("surface", "") or "").strip() if isinstance(body, dict) else ""
    if not surface:
        return web.json_response({"refreshed": [], "served_cache": []})

    store = _trigger_store()
    dispatch = state.fire_trigger
    if dispatch is None:
        # Nothing here can run a refresh, so none is decided: each binding serves what it has, and
        # keeps its window for a render that can refresh it.
        return web.json_response(
            {
                "refreshed": [],
                "served_cache": [
                    {"trigger_id": t.id, "reason": "no automations run in this process"}
                    for t in _view.bound_triggers(store, surface=surface)
                ],
            }
        )
    now = _time.time()
    refreshed: list[str] = []
    # Decided and admitted one render at a time, as a webhook's requests are
    # (`service.request_admission`).
    async with request_admission():
        payloads, cached = _view.renders(store, surface=surface, now=now)
        for payload in payloads:
            row = store.get(str(payload.get("trigger_id") or ""))
            if row is None:
                continue
            admission = await admit_fire(
                store, row.trigger, now=now, base_dir=store.base_dir, holder=f"view:{int(now)}"
            )
            if not admission.allowed:
                reason = admission.decision.reason or admission.decision.gate
                cached.append({"trigger_id": row.trigger.id, "reason": reason})
                continue
            retire_if_spent(store, row.trigger)
            # Schedule the run and return — never await the LLM turn in the request. Tracked on
            # `state._background_tasks` so a fire-and-forget refresh is not garbage-collected
            # mid-run, the idiom every other fire-and-forget handler here follows; the claim the
            # admission took is given back when the run settles.
            task = asyncio.create_task(
                run_admitted(
                    dispatch, row.trigger, payload, event="view.rendered", base_dir=store.base_dir
                )
            )
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)
            refreshed.append(row.trigger.id)

    return web.json_response({"refreshed": refreshed, "served_cache": cached})


async def api_trigger_test(request: web.Request) -> web.Response:
    """POST /api/triggers/{id}/test — execute a lifecycle trigger's action once.

    A store trigger — a data event included — is run by hand through `/run` (and previewed with
    `/run?dry_run=1`), the same manual path every store kind takes.
    """

    from personalclaw.action_providers.template import without_fence
    from personalclaw.dashboard.handlers.triggers import _LIFECYCLE, _hook_store, _redact, _split_id
    from personalclaw.hooks import run_script_hook
    from personalclaw.validation import sanitize_string

    state: DashboardState = request.app["state"]
    kind, raw = _split_id(request.match_info["id"])
    if kind != _LIFECYCLE:
        # Worded for every kind that reaches it: this answered "schedule triggers run their
        # action" to a data-event trigger too, once event rows moved into the store.
        return web.json_response(
            {
                "error": "only a lifecycle trigger has a test run; this trigger's action is its "
                "run — use /run?dry_run=1 to preview it"
            },
            status=400,
        )
    hook = _hook_store(state).get(raw)
    if not hook:
        return web.json_response({"error": "not found"}, status=404)
    body = await json_object_body(request)
    context = sanitize_string(body.get("context", "test"))[:10000]
    # A rehearsal, not a fire (#609): gates all hold and the action really executes,
    # but the payload is tagged and the hook's real run_count/last_run/last_status
    # stay untouched — mirroring the event-trigger /test path.
    result = await run_script_hook(hook, context, test=True)
    return web.json_response(
        {
            "ok": True,
            "result": {
                # What it printed, as its owner reads it: the turn is handed it fenced.
                "stdout": _redact(without_fence(result.stdout)),
                "stderr": _redact(result.stderr),
                "exit_code": result.exit_code,
                "error": _redact(result.error),
                "duration_ms": result.duration_ms,
            },
        }
    )


async def api_trigger_to_chat(request: web.Request) -> web.Response:
    """POST /api/triggers/{id}/to-chat — open a schedule trigger as a chat session."""

    from personalclaw.dashboard.handlers.triggers import (
        _SCHEDULE,
        _job_shim_for,
        _last_result_for,
        _split_id,
    )
    from personalclaw.dashboard.schedule_inject import inject_schedule_result_to_session

    state: DashboardState = request.app["state"]
    kind, raw = _split_id(request.match_info["id"])
    if kind != _SCHEDULE:
        return web.json_response({"error": "only schedule triggers open as a chat"}, status=400)
    # 🔴 the chat-injection re-point. The injection reads only `id`, `name` and `agent_id`
    # off the job, plus a last RESULT — and `LEGACY_FIELD_MAP` maps `last_result` to None on purpose
    # ("the run record owns a run's output; a copy on the trigger was a second truth"). So a store
    # row plus `ScheduleRunStore` serves this completely, and the run store survives the cutover
    # unchanged because it is keyed by a plain id string.
    job = _job_shim_for(state, raw)

    history = None
    if state.conversation_log is not None:
        try:
            history = await asyncio.to_thread(state.conversation_log.read_messages, f"cron:{raw}")
        except Exception:
            history = None

    if job is None:
        if not history:
            return web.json_response({"error": "not found"}, status=404)
        from personalclaw.schedule import ScheduleJob

        job = ScheduleJob(id=raw, name=f"cron-{raw}")

    last_result = await _last_result_for(state, raw)
    session = inject_schedule_result_to_session(state, job, last_result, history=history)
    return web.json_response({"ok": True, "session": session.key})
