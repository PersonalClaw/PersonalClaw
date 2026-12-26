"""HTTP handlers for `/api/workflows` — the REST surface over the v2 engine.

Every handler delegates to `workflows.service`, the SAME module the chat tools call. That
is the whole design: two surfaces over one engine must not grow two behaviours, and "the
tool did X but the API did Y" is a bug class this avoids by construction rather than by
keeping two implementations in sync by hand.

Three conventions this file follows from the surrounding code:

* **The HTTP error envelope is `{"error": {"code": ..., "message": ...}}` with a
  lowercase_snake code** (`AGENTS.md` §"Shared conventions"; emitted by
  `personalclaw.http_errors.json_error`), which is a DIFFERENT vocabulary
  from the service layer's `WF_*` codes — those are for an LLM reading a tool result, these
  are for a browser branching on a status. `_fail` maps one to the other in one place so
  they cannot drift.
* **Mutations are gated against restricted (incognito/guest) sessions and SEL-audited**,
  matching the artifacts/tasks handlers. A workflow run spends money and touches the world;
  an unaudited start is worse than an unaudited read.
* **The per-run SSE stream is snapshot-then-subscribe.** A client that subscribed first
  would miss everything between connect and the first event, and a terminal run closes
  immediately rather than holding a connection open forever for events that will never come.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar, cast

from aiohttp import web
from aiohttp.multipart import BodyPartReader

from personalclaw import approval_answer
from personalclaw.config.edit_spec import LOOSEN_TITLE
from personalclaw.dashboard.sse import stream_response
from personalclaw.http_errors import consent_required, json_error
from personalclaw.request_validation import bool_field, json_object_body, require_string
from personalclaw.safety_flags import confirm_granted, confirm_granted_query
from personalclaw.sel import sel
from personalclaw.stale_write import (
    claimed_revision,
    refusal_outcome,
    revision_of,
    stale_write_refusal,
)
from personalclaw.subagent_reach import reader_of
from personalclaw.uploads.content_scan import ContentRefused, scan_upload
from personalclaw.uploads.policy import category_for
from personalclaw.workflows import (
    chat_runs,
    command_inputs,
    incident_hold,
    journal,
    restricted_calls,
    run_cockpit,
    service,
    store,
    versions,
)
from personalclaw.workflows.models import RUN_PHASES, LifecyclePhase
from personalclaw.workflows.review_service import apply_triage, review_findings

logger = logging.getLogger(__name__)

#: service `WF_*` code → (HTTP status, wire code). The wire vocabulary is
#: lowercase_snake per the shared convention; the service's codes are the LLM-facing
#: channel. Mapped in ONE place so a new service code cannot silently become a 500.
_STATUS_MAP: dict[str, tuple[int, str]] = {
    "WF_DEF_NOT_FOUND": (404, "not_found"),
    "WF_RUN_NOT_FOUND": (404, "not_found"),
    "WF_NODE_NOT_FOUND": (404, "not_found"),
    "WF_DEF_NAME_REQUIRED": (400, "invalid_request"),
    "WF_DEF_NAME_INVALID": (400, "invalid_request"),
    # 409, not 400: the request is well-formed and the name is valid — it is the existing state
    # (a read-only provider already serving that name) that conflicts. Same status as
    # `WF_DEF_NO_WRITABLE_PROVIDER`, which is the same class of refusal.
    "WF_DEF_NAME_RESERVED": (409, "name_reserved"),
    "WF_DEF_ROOT_REQUIRED": (400, "invalid_request"),
    "WF_DEF_INVALID": (422, "validation_failed"),
    # 422 like a validation failure, because that is what it is: the spec is well-formed JSON
    # whose macro invocation cannot be expanded. A 400 would suggest a malformed request body.
    "WF_DEF_MACRO_INVALID": (422, "macro_invalid"),
    "WF_DEF_INLINE_SECRET": (422, "inline_secret"),
    # 409 like every save that cannot put a `[REDACTED: …]` marker back (`http_errors`): the
    # stored definition no longer lines up with the masked read the save was built from.
    "WF_DEF_MASK_CONFLICT": (409, "mask_conflict"),
    "WF_DEF_NO_WRITABLE_PROVIDER": (409, "read_only"),
    "WF_DEF_SAVE_FAILED": (500, "save_failed"),
    "WF_DEF_DELETE_FAILED": (500, "delete_failed"),
    "WF_RUN_MISSING_INPUTS": (400, "missing_inputs"),
    # 400: the request carried a value the loop cannot use as its document.
    "WF_LOOP_DOCUMENT_INVALID": (400, "invalid_request"),
    # 400 like its sibling above, not 422: the body is well-formed and the definition is valid —
    # it is one value's TYPE that is wrong, which is a malformed request, not a failed validation
    # pass over a document.
    "WF_RUN_INPUT_TYPE": (400, "invalid_inputs"),
    # 400 like its sibling: the request named a run this one cannot continue, which the caller
    # fixes by naming another or leaving it blank to start fresh.
    "WF_RUN_CONTINUATION_INVALID": (400, "invalid_inputs"),
    "WF_RUN_PREFLIGHT_FAILED": (422, "preflight_failed"),
    "WF_NO_SUPERVISOR": (503, "engine_unavailable"),
    # 409, not 503: nothing is broken, its owner switched the engine off. The message says where to
    # turn it on.
    "WF_OFF": (409, "engine_off"),
    "WF_RUN_LAUNCH_FAILED": (500, "launch_failed"),
    "WF_RUN_NOT_LIVE": (409, "run_not_live"),
    "WF_RUN_ALREADY_TERMINAL": (409, "already_terminal"),
    # 409: the request is well-formed and the run's spend is the problem — raising the cap past
    # what it has spent, or removing it, is how the caller goes on.
    "WF_RUN_AT_BUDGET": (409, "at_budget"),
    "WF_RUN_BUDGET_INVALID": (400, "invalid_request"),
    "WF_RUN_NO_SPEC": (500, "spec_unreadable"),
    "WF_RUN_BAD_SPEC": (500, "spec_unreadable"),
    "WF_NODE_NOT_RUN": (409, "not_produced"),
    "WF_MUT_NO_OPS": (400, "invalid_request"),
    "WF_MUT_VERSION_MISMATCH": (409, "version_mismatch"),
    "WF_MUT_CONFIRM_REQUIRED": (409, "confirmation_required"),
    "WF_NO_PENDING_GATE": (409, "no_pending_gate"),
    "WF_AMBIGUOUS_GATE": (409, "ambiguous_gate"),
    "WF_RESUME_UNKNOWN_TOKEN": (404, "unknown_token"),
    "WF_RESUME_EXPIRED": (410, "token_expired"),
    "WF_RESUME_INVALID_ANSWER": (400, "invalid_answer"),
    "WF_RESUME_ALREADY_USED": (409, "already_used"),
    # The one wire code every door answers a refused answer with (`approval_answer`).
    "WF_RESUME_NOT_OWNER": (403, "approval_owner_only"),
    "WF_RESUME_STALE_EPOCH": (409, "stale_epoch"),
    "WF_FORK_FAILED": (400, "fork_failed"),
    # 409, not 400: the request is well-formed and the state is the problem — a client can fix
    # it by cancelling first, which a 400 ("you sent nonsense") would not suggest.
    "WF_RUN_NOT_TERMINAL": (409, "not_terminal"),
    "WF_RUN_DELETE_REFUSED": (400, "delete_refused"),
    # 500: the run and its recorded workspace both exist, so an unreadable one is OUR fault (a
    # git call that failed, a permission problem) — not a bad request the client can fix.
    "WF_WORKSPACE_UNREADABLE": (500, "workspace_unreadable"),
    # 409, not 404: the RUN exists and the route exists — the workflow declared no file drop. A 404
    # would tell the client the endpoint is wrong and send it looking for a different path.
    "WF_DROP_DISABLED": (409, "drop_disabled"),
    # 428 Precondition Required is the one status that says "resend this with the missing
    # precondition", which is exactly the retry an approval gate wants: same request, plus confirm.
    "WF_DROP_APPROVAL_REQUIRED": (428, "approval_required"),
    "WF_DROP_LIMIT": (409, "drop_limit"),
    "WF_DROP_WRITE_FAILED": (500, "drop_write_failed"),
    # A malformed triage decision list. 400: the request is the problem and the
    # client can fix it — and it must NOT be defaulted through, because a decision whose
    # outcome we could not read is neither an accept nor a reject.
    "WF_TRIAGE_BAD_DECISIONS": (400, "invalid_request"),
    # 409, not 400: the request is well-formed — it is the run's STATE (launched, so the
    # overlay is frozen; see `api_run_policy_overrides`) that refuses it, the same class as
    # `run_not_live`/`already_terminal`. Its own wire code rather than a reuse, so a client
    # can say "edit before launch" instead of a generic state complaint.
    "WF_RUN_NOT_PRELAUNCH": (409, "run_not_prelaunch"),
    # 403: the start is well-formed, and the caller may not make it. It is the work of a run an
    # automation was allowed for, which starts only the workflows that automation was allowed with
    # (`automation_version.bound_for`); the message says which and why.
    "WF_RUN_NOT_ALLOWED": (403, "forbidden"),
    # 400: a typo'd knob is the client's to fix, and the detail carries `unknown_keys` +
    # `overridable` so the retry is not blind (the strict write side).
    "WF_POLICY_KEY_UNKNOWN": (400, "unknown_policy_key"),
    # 409: the batch is well-formed; it is the session that started it that cannot ask its owner
    # (it acts on its own, or there is nowhere to ask), and nothing else lets it start
    # (`batch_start`).
    "WF_BATCH_NOBODY_TO_ASK": (409, "nobody_to_ask"),
    # 403 like an app's agent task asking for more than its tier: the batch is an app's work, and
    # the tier the app holds now does not cover its tasks, so none started (`batch_start`).
    "WF_BATCH_BEYOND_APP_TIER": (403, "agent_tier_exceeded"),
    "WF_BATCH_NOT_FOUND": (404, "not_found"),
    # The posture screen's refusal (`service._write_definition`): the save would let a step do
    # more and the owner's yes was not given. The editor's save answers it as the consent question
    # (`_save_def`); any other door that reaches it is asked the same question.
    "WF_DEF_NEEDS_OWNER_YES": (400, "confirmation_required"),
    # The same refusal of an edit of a running workflow (`mid_flight.posture_refusal`), which the
    # run page's edit answers as the consent question (`api_run_edit`).
    "WF_MUT_NEEDS_OWNER_YES": (400, "confirmation_required"),
    # 409 like the batch's: the save is well-formed, and the session it came from cannot ask its
    # owner for the Allow it needs (`definition_ask`).
    "WF_DEF_NOBODY_TO_ASK": (409, "save_nobody_to_ask"),
}

#: A validation-shaped service code we did not map explicitly still must not read as a
#: server fault — a 500 tells a client to retry something that will never succeed.
_DEFAULT_FAILURE = (400, "bad_request")


def _fail(body: dict[str, Any]) -> web.Response:
    """Render a service failure as the shared HTTP error envelope.

    The service's payload rides along under `detail`: a preflight failure's findings or a
    validation issue list is the actionable half, and dropping it would leave a client with
    a status code and nothing to show a user.
    """
    code = str(body.get("code", "") or "")
    status, wire = _STATUS_MAP.get(code, _DEFAULT_FAILURE)
    detail = {k: v for k, v in body.items() if k not in ("ok", "code", "message")}
    envelope: dict[str, Any] = {
        "error": {"code": wire, "message": str(body.get("message", "") or "request failed")}
    }
    if detail:
        envelope["error"]["detail"] = detail
    if code:
        # The service code is kept for a client that wants the finer distinction; the
        # lowercase_snake `code` stays the thing to branch on.
        envelope["error"]["service_code"] = code
    return web.json_response(envelope, status=status)


def _ok(body: dict[str, Any], *, status: int = 200) -> web.Response:
    return web.json_response({k: v for k, v in body.items() if k != "ok"}, status=status)


def _reply(body: dict[str, Any], *, status: int = 200) -> web.Response:
    return _ok(body, status=status) if body.get("ok") else _fail(body)


async def _parent_def_refusal(name: str) -> web.Response | None:
    """The refusal for a request scoped to a template that does not exist, else ``None`` (#2940).

    A request scoped to a parent must establish that the parent exists before it reads anything
    underneath it. Three sub-resource reads under ``/api/workflows/{name}`` did not, and each
    answered a well-formed EMPTY body for a name that is not a template at all —
    ``{"runs": [], "total": 0}``, ``{"a": 0, "b": 0, "ops": []}`` and a zero-sample trajectory.
    Measured: those were byte-identical to a real bundled template with no runs apart from the
    echoed name, while ``GET /api/workflows/{name}`` on the same id answered 404. All three are
    ``agent_callable``, so an agent that mistyped or reused a deleted name was told the template
    exists and is idle.

    Resolves through the family's OWN resolver and returns its OWN envelope, so there is no new
    error code and no second dialect: ``WF_DEF_NOT_FOUND`` is already in :data:`_STATUS_MAP`. It is
    one extra definition lookup on a read, which is the honest price of the read being truthful.
    """
    found = await service.get_def(name)
    return None if found.get("ok") else _reply(found)


def _guard(request: web.Request, operation: str, *, run_id: str = "") -> web.Response | None:
    """Refuse a mutation a restricted session may not make (``run_id``: the run the call is for).

    A workflow run spends money and touches the world, so every mutating call is audited —
    an unaudited start is a worse gap than an unaudited read. What a Temporary or Incognito chat's
    call may change is one rule (`restricted_calls`), which the workflow tools a native agent calls
    in the gateway ask too, and which audits its refusal.
    """
    state = request.app.get("state")
    if state is None:
        return None
    why = restricted_calls.refusal(
        approval_answer.work_of_request(request), operation, run_id=run_id, state=state
    )
    if not why:
        return None
    return web.json_response(
        {"error": {"code": restricted_calls.CODE, "message": restricted_calls.sentence(why)}},
        status=403,
    )


def _saved_by(request: web.Request) -> str:
    """Who a definition saved through *request* is saved by (``versions.SAVERS``): what the request
    proved (``approval_answer.of_request``), never what its body says. The owner's own session is
    the owner (the publish switch, which only she presses, saves as ``versions.PUBLISH``); an
    app's token is an app; anything else — the gateway's internal credential, which an agent's tools
    present — is an agent. An automation of the workflow follows only the owner's editor save
    (`workflows.automation_version`)."""
    by = approval_answer.of_request(request)
    if by == approval_answer.YOU:
        return versions.OWNER
    if by.kind == approval_answer.APP:
        return versions.APP
    return versions.AGENT


def _audit(request: web.Request, operation: str, outcome: str, resources: str = "") -> None:
    try:
        sel().log_api_access(
            caller=approval_answer.work_of_request(request) or "dashboard:ui",
            operation=operation,
            outcome=outcome,
            resources=resources,
        )
    except Exception:
        # An audit failure must never block the operation it is recording.
        logger.debug("workflow api audit skipped", exc_info=True)


def _supervisor(request: web.Request) -> Any:
    """The workflow supervisor from app state, or None.

    Read per-request rather than captured at registration: the gateway wires services after
    routes, and a captured None would make every mutating route permanently inert.
    """
    state = request.app.get("state")
    return getattr(state, "workflows", None) if state is not None else None


_RunRoute = TypeVar("_RunRoute", bound=Callable[[web.Request], Awaitable[web.StreamResponse]])


def _of_its_chat(handler: _RunRoute) -> _RunRoute:
    """A route over one run (``{run_id}``) that answers only a caller who reads that run: you, or
    the work of the chat a chat's own run is (`chat_runs`), as the request's sign-in proves it
    (``subagent_reach.reader_of``). To any other caller another chat's run is no run at all,
    answered as an id that never existed is, and the refused call is audited."""

    @functools.wraps(handler)
    async def _guarded(request: web.Request) -> web.StreamResponse:
        reader = reader_of(request, request.app.get("state"))
        if not reader.everyone:
            run_id = request.match_info.get("run_id", "")
            operation = f"{request.method} {request.path}"
            if await asyncio.to_thread(chat_runs.hidden, reader, run_id, operation=operation):
                return _reply(service._run_not_found(run_id))
        return await handler(request)

    return cast(_RunRoute, _guarded)


# ── definitions ──────────────────────────────────────────────────────────────


async def api_defs_list(request: web.Request) -> web.Response:
    return _reply(
        await service.list_defs(
            tag=request.query.get("tag", ""), source=request.query.get("source", "")
        )
    )


async def api_defs_surfacing(request: web.Request) -> web.Response:
    """The templates list with its surfacing state — what the UX renders.

    A separate route from `GET /api/workflows` rather than a widened one: the thin list is on the
    hot path for the planner's picker, and making every caller pay for a per-def run-history lookup
    to render a name would be a cost nobody asked for.
    """
    return _reply(await service.list_defs_surfacing(now=time.time()))


async def api_def_detail(request: web.Request) -> web.Response:
    """GET /api/workflows/{name} — one definition, and the ``revision`` a save over it names.

    The revision is of exactly the definition handed out, stripped as every read is: the editor
    saves the whole definition it read, so its save names that revision (`api_def_save`,
    `personalclaw/stale_write.py`)."""
    result = await service.get_def(request.match_info.get("name", ""))
    if result.get("ok"):
        result = {**result, "revision": revision_of(result.get("definition"))}
    return _reply(result)


_def_save_lock: asyncio.Lock | None = None
_def_save_lock_loop: asyncio.AbstractEventLoop | None = None


def _get_def_save_lock() -> asyncio.Lock:
    """One definition save at a time, per event loop — the revision check and the save it guards
    are separate awaits, and a second save landing between them is the overwrite the check exists
    to stop."""
    global _def_save_lock, _def_save_lock_loop
    loop = asyncio.get_running_loop()
    if _def_save_lock is None or _def_save_lock_loop is not loop:
        _def_save_lock = asyncio.Lock()
        _def_save_lock_loop = loop
    return _def_save_lock


async def api_template_trajectory(request: web.Request) -> web.Response:
    """The trajectory-signature distribution and regression signal for one template.

    Queryable per template WITHOUT a run in hand: it projects each of the template's recent runs to
    its decision-path signature, reports the distribution of signature classes, and carries the
    sample-gated regression signal — has the template shifted to a path that fails more often. A
    pure read over ledgers already on disk; the run projection at `/runs/{run_id}/introspect` shows
    the same signal for one run in the context of its siblings.
    """
    name = request.match_info.get("name", "")
    refusal = await _parent_def_refusal(name)
    if refusal is not None:
        return refusal
    return _reply(run_cockpit.template_trajectory(name))


async def api_def_save(request: web.Request) -> web.Response:
    """POST /api/workflows — validate a definition and, unless ``save: false``, save it.

    Saving over a definition of yours replaces it with the body, so the request names the
    revision of the copy it was built from in ``If-Match`` (``GET /api/workflows/{name}``'s
    ``revision``): none is ``428 revision_required``, a stale one ``409 stale_write``, and nothing
    is written. A new name, a copy saved as one, and a dry run need none. A saved definition's
    response carries its new ``revision``.
    """
    denied = _guard(request, "workflow_def_save")
    if denied is not None:
        return denied
    body = await json_object_body(request)
    root = body.get("root")
    if not isinstance(root, dict):
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "'root' must be an object"}},
            status=400,
        )
    name = require_string(body, "name")
    async with _get_def_save_lock():
        return await _save_def(request, body, name, root)


def _posture_question(refusal: dict[str, Any]) -> web.Response:
    """The consent question a posture screen's refusal (``WF_DEF_NEEDS_OWNER_YES``, or
    ``WF_MUT_NEEDS_OWNER_YES`` for a running workflow's edit) is answered with at the owner's own
    door: the first such step's sentence, and what the write changes it from and to."""
    return consent_required(
        str(refusal.get("field") or ""),
        str(refusal.get("consent") or ""),
        title=LOOSEN_TITLE,
        change=str(refusal.get("change") or ""),
        caution=str(refusal.get("caution") or ""),
    )


async def _save_def(
    request: web.Request, body: dict[str, Any], name: str, root: dict[str, Any]
) -> web.Response:
    """The save itself, under `_get_def_save_lock` — from the revision check to the write.

    A step whose agent approves its own tool calls, or holds the write grant an unattended run
    never gets by default, is the owner's per-automation approval posture: the save screens it
    (`service._write_definition`, every door's one writer), and here, at her own editor, her yes
    is the ``confirm`` the consent dialog sends, asked on the wire like `agent.approval_mode`. A
    dry run (`save: false`) writes nothing, so it is never asked."""
    save = bool_field(body, "save", default=True)
    strict = bool_field(body, "strict", default=True)
    if save:
        stored = await service.get_def(name)
        # 🔴 A DEFINITION OF YOURS IS SAVED ONLY OVER THE COPY THE EDIT WAS BUILT FROM. The editor
        # sends the whole definition it read, so a save from a page opened before another tab — or
        # the agent's `workflow_author` — saved this workflow made the older copy the newest
        # version, and the change made elsewhere was no longer what runs. Before the consent
        # question, like every such check: asking about a loosening of a copy that is about to be
        # refused would be asking about the wrong definition. A new name replaces nothing and
        # needs no revision; a shipped template is never saved over in place.
        current = stored.get("definition") if stored.get("ok") else None
        stale = None
        if isinstance(current, dict) and current.get("source") == "user":
            stale = stale_write_refusal(request, current, what=f"the workflow {name!r}")
        elif current is None and claimed_revision(request):
            # A revision for a workflow nobody has now: it was deleted after the editor read it.
            # Refused as the change made elsewhere it is — not re-created from the editor's copy,
            # nor failed on a hidden value there is no longer a definition to restore from.
            stale = stale_write_refusal(request, None, what=f"the workflow {name!r}")
        if stale is not None:
            _audit(request, "workflow_def_save", refusal_outcome(stale), name)
            return stale
    result = await service.author_def(
        name=name,
        root=root,
        description=str(body.get("description", "") or ""),
        inputs=body.get("inputs") if isinstance(body.get("inputs"), dict) else None,
        tags=[str(t) for t in (body.get("tags") or [])],
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else None,
        save=save,
        # Who saves it is who the request proved: the owner at her editor, whose save an automation
        # of the workflow follows, and who skips the dry run a spec a model generated gets.
        saved_by=_saved_by(request),
        strict=strict,
        # The `workspace:` block. Threaded so a caller that declares isolation actually gets
        # it: without this the key is dropped before the save and the run-start applier finds
        # nothing to provision.
        workspace=body.get("workspace") if isinstance(body.get("workspace"), dict) else None,
        # Three more fields a definition has, dropped here until the dashboard editor saved one:
        # a copy of `code-project` came back with no judge contract.
        runtime_hints=(
            body.get("runtime_hints") if isinstance(body.get("runtime_hints"), dict) else None
        ),
        defaults=body.get("defaults") if isinstance(body.get("defaults"), dict) else None,
        on_overlap=str(body.get("on_overlap", "") or ""),
        # What this save was edited from, so the values the read hid come back from THAT
        # definition (a copy of a shipped template) or that recorded version (a restore).
        based_on=str(body.get("based_on", "") or ""),
        based_on_version=_version_number(body.get("based_on_version")),
        owner_allowed=confirm_granted(body),
    )
    if result.get("code") == "WF_DEF_NEEDS_OWNER_YES":
        field = str(result.get("field") or "")
        _audit(request, "workflow_def_save", "denied", f"{field}: loosening without confirm")
        return _posture_question(result)
    _audit(
        request,
        "workflow_def_save",
        "success" if result.get("ok") else "failure",
        name,
    )
    if result.get("saved"):
        # Read back under the same lock, so the revision handed out is the one the next read of
        # this definition reports — what a caller that keeps editing saves over next.
        saved = await service.get_def(name)
        if saved.get("ok"):
            result = {**result, "revision": revision_of(saved.get("definition"))}
    return _reply(result, status=201 if result.get("saved") else 200)


async def api_def_a2a_publish(request: web.Request) -> web.Response:
    """POST /api/workflows/{name}/a2a-publish — the template detail UI's publish toggle.

    Its own route rather than a field on the def save: one bool must not
    re-validate and re-save the whole definition (see `service.set_a2a_published`). Guarded as a
    def SAVE because that is what it is — a write to the stored template — and because
    publishing a workflow to an external protocol is not a read. And only her own session presses
    it (:func:`_not_hers_to_publish`): publishing changes who can start the workflow.
    """
    name = request.match_info.get("name", "")
    denied = _guard(request, "workflow_def_save") or _not_hers_to_publish(request, name)
    if denied is not None:
        return denied
    body = await json_object_body(request)
    # Under the definition save lock like every write to a stored definition here, so it never
    # lands between a save's revision check and that save's write.
    async with _get_def_save_lock():
        result = await service.set_a2a_published(
            name, bool_field(body, "published", default=False), saved_by=versions.PUBLISH
        )
    _audit(request, "workflow_def_a2a_publish", "success" if result.get("ok") else "failure", name)
    return _reply(result)


def _not_hers_to_publish(request: web.Request, name: str) -> web.Response | None:
    """The 403 for a publish switch pressed by anyone but the owner's own session, or ``None``.

    An app's token is refused before the handler runs (the route is the owner's,
    `apps.permissions.ROUTE_AUTHZ`); this also refuses the gateway's internal credential, which an
    agent's tools present, in the same words. It writes nothing: no version, no flag."""
    if approval_answer.of_request(request) == approval_answer.YOU:
        return None
    from personalclaw.apps.permissions import owner_only_refusal, route_authz

    owned = route_authz("POST", "/api/workflows/{name}/a2a-publish")
    what = getattr(owned, "capability", "") or "publishing a workflow to outside A2A clients"
    _audit(request, "workflow_def_a2a_publish", "denied", name)
    return json_error("owner_only", message=owner_only_refusal(what), status=403)


async def api_def_delete(request: web.Request) -> web.Response:
    denied = _guard(request, "workflow_def_delete")
    if denied is not None:
        return denied
    name = request.match_info.get("name", "")
    async with _get_def_save_lock():
        result = await service.delete_def(name)
    _audit(request, "workflow_def_delete", "success" if result.get("ok") else "failure", name)
    return _reply(result)


# ── versions + refiner ─────────────────────────────────────────────────────────


def _template_run_stats(name: str) -> dict[str, Any]:
    """Cheap, bounded ledger signals that feed a template's maturity badge.

    ``clean_runs`` = completed runs; ``evaluator_rejected`` = whether any recent run's ledger
    carries a ``gate_rejected`` event ("the evaluator has rejected at least one real bad run",
    the signal that separates a proven gate from one that has never fired). Bounded to the
    most recent runs so this stays a display read, not a scan of all history.
    """
    from personalclaw.workflows.journal import GATE_REJECTED
    from personalclaw.workflows.models import RunStatus

    runs, _ = store.list_runs(workflow_name=name, limit=25)
    clean = sum(1 for r in runs if r.status == RunStatus.COMPLETE)
    rejected = False
    for run in runs[:10]:
        try:
            if journal.ledger(run.id, kinds={GATE_REJECTED}):
                rejected = True
                break
        except Exception:
            continue
    return {"clean_runs": clean, "evaluator_rejected": rejected}


# ── human-attention accounting ─────────────────────────────────────────────────


def _attention_scopes(
    *, per_scope_runs: int = 15, now: float | None = None
) -> list[dict[str, Any]]:
    """Per-template attention summaries, derived from recent run ledgers.

    A bounded display read, same posture as :func:`_template_run_stats`: the most recent
    runs grouped by template, each run's journal read once. Computed on request, stored
    nowhere — the attention-accounting discipline.
    """
    import time as _time

    from personalclaw.workflows import introspection

    now = now if now is not None else _time.time()
    runs, _ = store.list_runs(limit=120)
    by_scope: dict[str, list[tuple[float, list[dict[str, Any]]]]] = {}
    for run in runs:
        scope = run.workflow_name or ""
        if not scope:
            continue
        bucket = by_scope.setdefault(scope, [])
        if len(bucket) >= per_scope_runs:
            continue
        try:
            events = journal.ledger(run.id)
        except Exception:
            continue
        started = introspection._epoch(run.started_at or run.created_at) or 0.0
        bucket.append((started, events))
    out = [
        introspection.attention_stats(scope, pairs, now=now).to_dict()
        for scope, pairs in sorted(by_scope.items())
        if pairs
    ]
    out.sort(key=lambda row: row.get("debt", 0.0), reverse=True)
    return out


def promotion_attention_note(_key: str = "") -> str:
    """The one-line attention citation a promotion proposal carries.

    Aggregated across templates and labeled so — run-ledger attention events are
    template-scoped while rungs are action-type-scoped, and until the trust record binds
    the two a per-key attribution would be an invention. Empty when there is
    no sample; a proposal never cites a metric that does not exist. Best-effort: a
    citation failure must never block the proposal itself.
    """
    try:
        scopes = _attention_scopes()
    except Exception:
        return ""
    total_runs = sum(int(s.get("runs", 0)) for s in scopes)
    total_events = sum(int(s.get("attention_events", 0)) for s in scopes)
    if not total_runs:
        return ""
    rising = sum(1 for s in scopes if s.get("trend") == "rising")
    rate = round(total_events / total_runs, 2)
    note = f"workflow attention (all templates): {rate}/run over {total_runs} runs"
    if rising:
        note += f", {rising} scope{'s' if rising != 1 else ''} rising"
    return note


def nodding_revocation_cause(*, max_runs: int = 120) -> str:
    """The nodding-loop revocation cause, or ``""`` when every gate really judges.

    Walks the same bounded recent-run window as :func:`_attention_scopes`, groups the
    journal's judge verdicts by template, and asks the nodding-loop detector. A gate
    that has NEVER rejected over enough real runs is statistical proof of a check that
    does not check — which voids the "the system behaves well" evidence every standing
    autonomy grant rests on.

    Lives here rather than in ``guardrails`` for the same reason
    :func:`promotion_attention_note` does: guardrails must not import the workflows
    layer, so the gateway sweep carries this verdict ACROSS the boundary. Best-effort
    by the same contract — a failed read returns ``""`` and revokes nothing, because a
    revocation must rest on a measured nodding gate, never on an exception.
    """
    try:
        from personalclaw.workflows import journal as journal_mod
        from personalclaw.workflows import judge_calibration

        runs, _ = store.list_runs(limit=max_runs)
        by_template: dict[str, list[Any]] = {}
        for run in runs:
            run_id = getattr(run, "id", "")
            name = getattr(run, "workflow_name", "") or ""
            if not run_id or not name:
                continue
            entries = journal_mod.ledger(run_id, kinds={journal_mod.JUDGE_VERDICT})
            if entries:
                by_template.setdefault(name, []).extend(
                    judge_calibration.verdicts_from_journal(entries)
                )
        nodding: list[str] = []
        for name, records in sorted(by_template.items()):
            allowed, reason = judge_calibration.may_become_default(records, template=name)
            if not allowed:
                nodding.append(f"{name} ({reason})")
        if not nodding:
            return ""
        return (
            "A nodding-loop gate was measured — a judge gate that has never rejected "
            "across enough real runs is a check that does not check: " + "; ".join(nodding) + "."
        )
    except Exception:  # noqa: BLE001 — a failed read must revoke nothing
        logger.debug("nodding revocation sweep failed", exc_info=True)
        return ""


async def api_attention(request: web.Request) -> web.Response:
    """GET /api/workflows/attention — per-template attention summaries."""
    _audit(request, "workflow_attention", "success", "")
    try:
        scopes = await asyncio.to_thread(_attention_scopes)
    except Exception:
        logger.warning("attention accounting query failed", exc_info=True)
        scopes = []
    return web.json_response({"scopes": scopes})


async def api_def_versions(request: web.Request) -> web.Response:
    """GET /api/workflows/{name}/versions — the version history, who saved each, and the maturity.

    Each row says who saved it (``saved_by``, ``versions.SAVERS``; ``""`` for one recorded before
    the history said). When the definition as it is now has no recorded version — a shipped
    template, or one brought in from elsewhere — it stands in as a row of its own, said to be
    whoever's it is (`automation_version.current`), so the tab is never empty and never names a
    saver it cannot know."""
    from personalclaw.workflows import automation_version

    name = request.match_info.get("name", "")
    detail = await service.get_def(name)
    if not detail.get("ok"):
        return _reply(detail)
    spec = detail.get("definition") or {}

    rows: list[dict[str, Any]] = [
        {
            "version": r.version,
            "saved_by": r.saved_by,
            "created_at": r.created_at,
            "note": r.note,
            "run_ids": r.run_ids,
            "ops_count": len(r.ops),
        }
        for r in versions.list_versions(name)
    ]
    now = await automation_version.current(name)
    if now is not None and not any(row["version"] == now.version for row in rows):
        rows.append(
            {
                "version": now.version,
                "saved_by": now.saved_by,
                "created_at": str(spec.get("updated_at") or spec.get("created_at") or ""),
                "note": "",
                "run_ids": [],
                "ops_count": 0,
            }
        )
    rows.sort(key=lambda row: int(row["version"]))

    stats = _template_run_stats(name)
    maturity = versions.template_maturity(spec, **stats)
    return web.json_response({"versions": rows, "maturity": maturity})


def _version_number(raw: Any) -> int:
    """A version number from a request, or 0 for "none given" / not a positive integer."""
    try:
        value = int(str(raw).strip()) if raw not in (None, "") else 0
    except ValueError:
        return 0
    return value if value > 0 else 0


async def api_def_version_detail(request: web.Request) -> web.Response:
    """GET /api/workflows/{name}/versions/{version} — one recorded version's full definition.

    What the editor opens to restore a version: the version list says which exist, this is what
    one of them WAS. Stripped exactly like `GET /api/workflows/{name}`, because a snapshot holds
    the same values the current definition does, and saving an edit of it restores them through
    `based_on_version`."""
    from personalclaw.workflows import secrets

    name = request.match_info.get("name", "")
    refusal = await _parent_def_refusal(name)
    if refusal is not None:
        return refusal
    raw = request.match_info.get("version", "")
    number = _version_number(raw)
    if not number:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "the version must be a number"}},
            status=400,
        )
    record = versions.get_version(name, number)
    if record is None:
        return web.json_response(
            {
                "error": {
                    "code": "not_found",
                    "message": f"{name!r} has no recorded version {number}",
                }
            },
            status=404,
        )
    return web.json_response(
        {
            "version": record.version,
            "saved_by": record.saved_by,
            "created_at": record.created_at,
            "note": record.note,
            "definition": secrets.strip_secrets(record.spec),
        }
    )


async def api_def_version_diff(request: web.Request) -> web.Response:
    """GET /api/workflows/{name}/versions/diff?a=&b= — the typed-op diff between two versions."""
    name = request.match_info.get("name", "")
    # The parent FIRST, before the query is parsed (#2940's "Suggested fix" wording): the name
    # addresses the resource, so a bogus template is a 404 whatever `a`/`b` say. Validating the
    # query first would answer 400 "a/b must be integers" for a template that does not exist,
    # which sends the caller to fix the wrong half of their request.
    refusal = await _parent_def_refusal(name)
    if refusal is not None:
        return refusal
    try:
        a = int(request.query.get("a", "0"))
        b = int(request.query.get("b", "0"))
    except ValueError:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "a/b must be integers"}}, status=400
        )
    return web.json_response({"a": a, "b": b, "ops": versions.diff(name, a, b)})


async def api_def_automations(request: web.Request) -> web.Response:
    """GET /api/workflows/{name}/automations — the automations that run it, and each one's version.

    Each with any newer version waiting for its owner's "Use vN" (`triggers.grants.running`)."""
    from personalclaw.triggers import grants

    name = request.match_info.get("name", "")
    refusal = await _parent_def_refusal(name)
    if refusal is not None:
        return refusal
    # Off the loop: each row reads the workflow and its history from disk.
    rows = await asyncio.to_thread(grants.running, name)
    return web.json_response({"name": name, "automations": rows})


async def api_def_ledger(request: web.Request) -> web.Response:
    """GET /api/workflows/{name}/ledger — recent runs of this template with their ledger totals.

    The Run Ledger tab: what this template actually did, run by run, with tokens/cost/step counts
    so a reviewer can see whether it is healthy before refining it."""
    name = request.match_info.get("name", "")
    refusal = await _parent_def_refusal(name)
    if refusal is not None:
        return refusal
    try:
        limit = max(1, min(int(request.query.get("limit", "20")), 100))
    except ValueError:
        limit = 20
    runs, total = store.list_runs(workflow_name=name, limit=limit)
    rows = []
    for run in runs:
        try:
            totals = journal.run_totals(run.id)
        except Exception:
            totals = {}
        rows.append(
            {
                "run_id": run.id,
                "status": str(run.status.value if hasattr(run.status, "value") else run.status),
                "spec_version": int(getattr(run, "spec_version", 1) or 1),
                "created_at": getattr(run, "created_at", ""),
                "totals": totals,
            }
        )
    return web.json_response({"name": name, "runs": rows, "total": total})


async def api_def_refine(request: web.Request) -> web.Response:
    """POST /api/workflows/{name}/refine — fire the refiner over this template on demand.

    The "Refine now" button: launches the bundled propose-only `refine-template` workflow with
    this template as its input. It proposes a diff for review; it never edits the template."""
    denied = _guard(request, "workflow_refine")
    if denied is not None:
        return denied
    name = request.match_info.get("name", "")
    result = await service.start_run(
        name="refine-template",
        inputs={"workflow_name": name},
        mode="background",
        supervisor=_supervisor(request),
        origin_kind=_origin_of(request),
        session_key=approval_answer.work_of_request(request),
        started_by=command_inputs.of_request(request),
    )
    _audit(request, "workflow_refine", "success" if result.get("ok") else "failure", name)
    return _reply(result, status=202 if result.get("ok") else 200)


# ── runs ─────────────────────────────────────────────────────────────────────


#: The fields of a run that hold text a person or a model wrote: the name it was started under,
#: what it was asked, the inputs it was given, why it failed and what it is waiting on. The Loops
#: page masks the same run (`loop_view`), and the journal already holds each of them masked.
_RUN_TEXT: frozenset[str] = frozenset({"title", "intent", "inputs", "error_message", "attention"})

#: The same text as the status read names it (`service.status` sends `error_message` as `error`).
_STATUS_TEXT: frozenset[str] = frozenset({"title", "error", "attention", "declined"})

#: What a status row says about one step in words: why it failed, why it ran degraded, the
#: model it ran on instead, and what its owner declined while it worked.
_NODE_TEXT: frozenset[str] = frozenset(
    {"failure", "degraded_reason", "model_substituted", "declined"}
)


def _shown(value: dict[str, Any], fields: frozenset[str]) -> dict[str, Any]:
    """``value`` with each of ``fields`` masked through the journal's redactor, the one the
    inspect drawer and the escalation rows use, so a run's text reads the same on every surface.
    The rest is ids, states and numbers, which the redactor has no business rewriting."""
    return {key: journal.redact(item) if key in fields else item for key, item in value.items()}


def shown_status(result: dict[str, Any]) -> dict[str, Any]:
    """A run's status as a read hands it out: the run page's first load, its live snapshot and
    `GET /api/workflows/runs/{id}`. `service.status` returns the stored values as they are."""
    out = _shown(result, _STATUS_TEXT)
    nodes = out.get("nodes")
    if isinstance(nodes, list):
        out["nodes"] = [_shown(row, _NODE_TEXT) if isinstance(row, dict) else row for row in nodes]
    return out


def _owner_username() -> str:
    """The configured owner username, so the frontend can scope/label runs as mine vs theirs.
    Never raises — attribution is a projection detail, not a reason to 500 a list."""
    try:
        from personalclaw.identity import current_username

        return current_username()
    except Exception:  # noqa: BLE001
        return ""


#: How many runs a list read for a caller who is not you scans to page through the ones it reads:
#: as many as the store's own retention sweep reads at once (`watchdog.prune_runs`).
_EVERY_RUN = 10_000


async def api_runs_list(request: web.Request) -> web.Response:
    """Paginated run list. Reads the store directly: this is a projection for a table, not
    an engine operation, and routing it through the service would add nothing."""
    try:
        limit = max(1, min(int(request.query.get("limit", "50")), 200))
        offset = max(0, int(request.query.get("offset", "0")))
    except ValueError:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "limit/offset must be integers"}},
            status=400,
        )
    listed = functools.partial(
        store.list_runs,
        workflow_name=request.query.get("workflow", ""),
        status=request.query.get("status", ""),
        root_run_id=request.query.get("root_run_id", ""),
    )
    reader = reader_of(request, request.app.get("state"))
    if reader.everyone:
        runs, total = listed(limit=limit, offset=offset)
    else:
        # A caller who is not you (an app's token) is listed, and paged through, the runs it reads:
        # a chat's own run is that chat's (`chat_runs`), so it is in neither the page nor `total`.
        def _readable() -> list[Any]:
            every, _count = listed(limit=_EVERY_RUN)
            return [run for run in every if chat_runs.reads(reader, run)]

        readable = await asyncio.to_thread(_readable)
        runs, total = readable[offset : offset + limit], len(readable)
    # `?mine=1` scopes the list to the owner's runs, the same filter the tasks list uses:
    # a foreign-authored run stays VISIBLE in the unfiltered history (its author rides in the row)
    # but is excluded from the owner's "my runs" count. `WorkflowRun.belongs_to` treats an
    # unattributed row as the owner's, so a solo install with no username sees no change.
    if str(request.query.get("mine", "")).strip().lower() in ("1", "true", "yes"):
        owner = _owner_username()
        if owner:
            runs = [r for r in runs if r.belongs_to(owner)]
            # `total` describes the filtered set now; reporting the store's count would make the
            # UI read "3 of 8" for a list holding 3 — the same correction the tasks list makes.
            total = len(runs)
    return web.json_response(
        {
            # `held`: why a running run is doing nothing while incident mode holds it, as the run's
            # own status says (`incident_hold.held_reason`), so the list reads Held, not Running.
            # `chat`: whose chat's own run it is (`chat_runs.whose`), which the list marks it with.
            "runs": [
                {
                    **_shown(r.to_dict(), _RUN_TEXT),
                    "held": incident_hold.held_reason(r.status),
                    "chat": chat_runs.whose(r),
                }
                for r in runs
            ],
            "total": total,
            "limit": limit,
            "offset": offset,
            "owner": _owner_username(),
        }
    )


async def api_run_start(request: web.Request) -> web.Response:
    denied = _guard(request, "workflow_run_start")
    if denied is not None:
        return denied
    body = await json_object_body(request)
    name = require_string(body, "name")
    result = await service.start_run(
        name=name,
        inputs=body.get("inputs") if isinstance(body.get("inputs"), dict) else None,
        mode=str(body.get("mode", "background") or "background"),
        supervisor=_supervisor(request),
        origin_kind=_origin_of(request),
        session_key=approval_answer.work_of_request(request),
        started_by=command_inputs.of_request(request),
        project_id=str(body.get("project_id", "") or ""),
        idempotency_key=str(body.get("idempotency_key", "") or ""),
        blocking_timeout=float(body.get("blocking_timeout", 0) or 0),
        skip_preflight=bool_field(body, "skip_preflight", default=False),
    )
    _audit(
        request,
        "workflow_run_start",
        "success" if result.get("ok") else "failure",
        name,
    )
    return _reply(result, status=202 if result.get("ok") and not result.get("blocking") else 200)


def _origin_of(request: web.Request) -> Any:
    """Where a run this request starts comes from: the chat whose agent's tool asked, when the
    internal credential names it an agent (`approval_answer.of_request`), as that tool records a
    start it makes in the gateway itself; else the API."""
    from personalclaw.workflows.models import OriginKind

    if approval_answer.of_request(request).kind == approval_answer.AGENT:
        return OriginKind.CHAT
    return OriginKind.API


async def api_agent_save(request: web.Request) -> web.Response:
    """POST /api/workflows/agent-saves — save an agent's workflow, or ask its owner to allow it.

    The save ``workflow_author`` hands over (`definition_ask`), for the session that ran it
    (``X-Session-Key``). A save that lets no step do more than before is saved (``201``). One
    that would let a step approve its own tool calls, or change things where it only read,
    answers ``202 awaiting_approval`` with the ask its owner answers, and is saved on her Allow
    alone; a session with nobody to ask is refused (``409 save_nobody_to_ask``).

    ``"save": false`` is the agent's dry run, as it is on the owner's save (`api_def_save`): the
    ``workflow_check`` of the tool server an agent CLI runs, which holds no definitions to check
    against. It answers what a save would find and writes nothing, so nobody is asked, and like
    every read it is neither guarded nor audited.
    """
    from personalclaw.workflows import definition_ask

    body = await json_object_body(request)
    root = body.get("root")
    if not isinstance(root, dict):
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "'root' must be an object"}},
            status=400,
        )
    name = require_string(body, "name")
    fields: dict[str, Any] = {
        "name": name,
        "root": root,
        "description": str(body.get("description", "") or ""),
        "inputs": body.get("inputs") if isinstance(body.get("inputs"), dict) else None,
        "tags": [str(t) for t in (body.get("tags") or [])],
    }
    if not bool_field(body, "save", default=True):
        return _reply(await service.author_def(**fields, save=False, saved_by=versions.AGENT))
    denied = _guard(request, "workflow_agent_save")
    if denied is not None:
        return denied
    result = await definition_ask.save(
        request.app.get("state"),
        session_key=approval_answer.work_of_request(request),
        fields=fields,
    )
    _audit(request, "workflow_agent_save", "success" if result.get("ok") else "failure", name)
    if result.get("status") == "awaiting_approval":
        return _ok(result, status=202)
    return _reply(result, status=201 if result.get("saved") else 200)


async def api_agent_plan(request: web.Request) -> web.Response:
    """POST /api/workflows/agent-plans — an agent's ``workflow_plan``, planned here.

    A plan is drawn from what only the gateway holds: the workflow definitions, and the registries
    its grounding lists as what exists on this system. So the tool server an agent CLI runs asks
    here, for the session its call is made for (``X-Session-Key``): that session's frozen candidates
    are matched, and the request runs as that session's work (`memory_write_gate`), so a Temporary
    chat's plan reads none of her memory. The body is the tool's arguments, and the answer the plan
    the tool answers in the gateway (``plan``) and the line it opens with (``summary``), or the
    planner's refusal. It writes nothing of hers, so it is not guarded."""
    from personalclaw import mcp_core
    from personalclaw.workflows.agent_plans import plan_answer

    body = await json_object_body(request)
    session_key = approval_answer.work_of_request(request)

    def plan() -> tuple[dict[str, Any], str]:
        token = mcp_core.set_current_session_key(session_key)
        try:
            return plan_answer(body)
        finally:
            mcp_core.reset_current_session_key(token)

    # Off the loop, in this request's context: the planner makes its own blocking calls (the
    # definitions, a model for a rephrase), as it does on the native runtime's worker thread.
    answer, summary = await asyncio.to_thread(plan)
    if not answer.get("ok"):
        return _fail(answer)
    return _ok({"plan": {k: v for k, v in answer.items() if k != "ok"}, "summary": summary})


async def api_batch_start(request: web.Request) -> web.Response:
    """POST /api/workflows/batches — start a batch `subagent_run` compiled (`batch_start`).

    The one door a batch starts by, for the session that ran the tool (``X-Session-Key``): a batch
    that only reads is saved and started, and answers its run; one whose tasks may change things
    answers ``awaiting_approval`` with the ask its owner answers, and starts on her Allow alone.
    """
    denied = _guard(request, "workflow_batch_start")
    if denied is not None:
        return denied
    from personalclaw.workflows import batch_start

    body = await json_object_body(request)
    root = body.get("root")
    if not isinstance(root, dict):
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "'root' must be an object"}},
            status=400,
        )
    name = require_string(body, "name")
    # Bring in helpers off in the chat: its agent's own batch is refused before anything is saved.
    from personalclaw import bring_in_helpers

    off = bring_in_helpers.refusal(
        request.app.get("state"), request, approval_answer.work_of_request(request)
    )
    if off is not None:
        _audit(request, "workflow_batch_start", "failure", name)
        return json_error("helpers_off", message=off, status=403)

    def _object(key: str) -> dict[str, Any]:
        value = body.get(key)
        return dict(value) if isinstance(value, dict) else {}

    result = await batch_start.start(
        request.app.get("state"),
        _supervisor(request),
        name=name,
        root=root,
        workspace=_object("workspace"),
        inputs=_object("inputs"),
        writes=_object("writes"),
        session_key=approval_answer.work_of_request(request),
        description=str(body.get("description", "") or ""),
    )
    _audit(request, "workflow_batch_start", "success" if result.get("ok") else "failure", name)
    # Accepted either way it went well: its run starts in the background, or waits for her answer.
    return _reply(result, status=202)


async def api_batch_state(request: web.Request) -> web.Response:
    """GET /api/workflows/batches/{name} — where a `subagent_run` batch stands (`batch_start`).

    Waiting for its owner's answer, started (with its run), or ended before it started, saying
    why (`batch_start.state_of`): what its card in the chat that started it reads. Another chat's
    batch reads as one that never existed (`chat_runs`)."""
    from personalclaw.workflows import batch_start

    reader = reader_of(request, request.app.get("state"))
    name = request.match_info.get("name", "")
    return _reply(await asyncio.to_thread(batch_start.state_of, name, reader))


@_of_its_chat
async def api_run_status(request: web.Request) -> web.Response:
    result = service.status(request.match_info.get("run_id", ""))
    return _reply(shown_status(result) if result.get("ok") else result)


@_of_its_chat
async def api_run_observe(request: web.Request) -> web.Response:
    """GET /api/workflows/runs/{run_id}/observe — watch a run for a bounded window, and answer what
    changed in it and its events from that window (`service.observe`, ``workflow_observe``'s read).

    For the tool server an agent CLI runs, which has no run to watch. ``duration_ms`` is clamped by
    the service (100 ms to 30 s), and the answer comes early when the run ends. A read, so not
    guarded."""
    try:
        duration_ms = int(request.query.get("duration_ms", "") or 0)
    except ValueError:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "'duration_ms' must be an integer"}},
            status=400,
        )
    return _reply(await service.observe(request.match_info.get("run_id", ""), duration_ms))


@_of_its_chat
async def api_run_delete(request: web.Request) -> web.Response:
    """Delete a terminal run and its artifacts, tearing its workspace down first.

    SEL-audited like the other mutations: a delete is the one workflow action with no undo, so
    an audit trail is what makes "where did that run go?" answerable.

    `keep_open=true` keeps the workspace directory when the workspace IS the deliverable.
    A query flag rather than a second route: it is one deletion with two dispositions for the
    workspace, and a second route would be a second place to keep the ordering rule right.
    """
    denied = _guard(request, "workflow_run_delete")
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    keep_open = str(request.query.get("keep_open", "")).lower() in ("1", "true", "yes")
    result = await service.delete_run(run_id, supervisor=_supervisor(request), keep_open=keep_open)
    _audit(request, "workflow_run_delete", "success" if result.get("ok") else "failure", run_id)
    return _reply(result)


@_of_its_chat
async def api_run_workspace(request: web.Request) -> web.Response:
    """GET the run's workspace review: changed files + the two reintegration verbs.

    A READ, deliberately — reintegration is offered, never performed. There is no POST companion
    here: `Apply Locally` and `Checkout Branch` are commands the USER runs in their own shell
    (the offer carries the branch name), so the gateway never merges into the user's working tree
    on their behalf. That is deliberate, not a limitation — "apply this" that silently
    stomps an unrelated local edit is exactly what isolating the run was for.

    Not `_guard`ed: a read is not a mutation, matching `api_run_status` and `api_run_output`. The
    payload carries no secrets — `WorkspaceSpec.to_dict` serializes env PRESENCE only, and the
    changed-file list is paths.
    """
    return _reply(service.workspace_review(request.match_info.get("run_id", "")))


#: Per-file ceiling on a run's inbound drop. The route buffers each part to enforce it, so the cap
#: is also the memory bound — deliberately far below the resumable-upload ceiling, because a drop
#: zone is for reference material and anything larger belongs in the workspace via `/api/uploads/*`.
MAX_DROP_BYTES = 16 * 1024 * 1024


@_of_its_chat
async def api_run_drop_status(request: web.Request) -> web.Response:
    """GET the run's file-drop policy + what has been dropped.

    A read, so not `_guard`ed — the same rule `api_run_workspace` follows. The payload is filenames,
    sizes and digests; no dropped CONTENT is served here, because a drop is untrusted input and the
    one read path, a step's `{{run.dropped}}`, screens and fences it (`filedrop.dropped_text`).
    """
    return _reply(service.drop_status(request.match_info.get("run_id", "")))


def _held_for_her(request: web.Request, by: approval_answer.Principal, run_id: str) -> str:
    """Why a file *by* hands the run waits for her whatever the workflow auto-accepts, or ""
    for the one sender but her that may follow that list: an agent, in its own chat's run.

    An app's file waits, as an agent's does in a run another chat started or in yours: only the
    chat a run was started for drops into it on its own (``_its_own_chats_run``)."""
    if by.kind == approval_answer.AGENT:
        if _its_own_chats_run(reader_of(request, request.app.get("state")), run_id):
            return ""
        who = "an agent of another chat"
    else:
        who = "an app" if by.kind == approval_answer.APP else "anyone but you"
    return f"a file {who} hands this run waits for you: it lands only when you drop it"


def _its_own_chats_run(reader: Any, run_id: str) -> bool:
    """Whether run *run_id* was started for the work *reader* does: its origin's session, at its
    tree's root, is that work's chat or a helper of it (``subagent_reach.Reader.reads``). A run
    whose origin names no session, or that cannot be read, is no chat's own (closed)."""
    try:
        run = store.get(run_id)
        if run is None:
            return False
        root = store.get(run.root_run_id) if run.root_run_id not in ("", None, run.id) else run
        session = str((root or run).origin.session_key or run.origin.session_key or "")
    except Exception:  # noqa: BLE001 - an unreadable run is no chat's own
        logger.debug("run %s: origin unreadable for its drop", run_id, exc_info=True)
        return False
    return bool(session) and reader.reads(session)


@_of_its_chat
async def api_run_drop(request: web.Request) -> web.Response:
    """POST multipart to the run's approval-gated file drop.

    Multipart with `file` parts, matching `/api/upload/file` — one ingestion convention, not a
    second. Approval rides in the SAME request as `confirm=true` (the `body.get("confirm") is True`
    shape the
    destructive dashboard routes use) rather than in a pending-upload record: a two-phase drop would
    have to hold unapproved bytes somewhere, and unapproved untrusted input parked on disk is the
    thing the gate exists to prevent. So an unapproved drop is REFUSED with what it would have
    accepted (name, size, MIME), the UI shows that, and the confirmed retry carries the file again.

    `_guard`ed as a mutation and SEL-audited PER FILE: ingesting untrusted content into a
    run's
    reference zone is exactly the event an operator reconstructing "where did this instruction come
    from" needs to find. Each file gets the content scan before it is handed on
    (:mod:`personalclaw.uploads.content_scan`): one it refuses, or could not check, is not kept.
    """
    denied = _guard(request, "workflow_run_drop")
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    ctype = request.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/"):
        return web.json_response(
            {
                "error": {
                    "code": "invalid_request",
                    "message": "multipart/form-data with one or more 'file' parts is required",
                }
            },
            status=400,
        )
    try:
        reader = await request.multipart()
    except (ValueError, AssertionError, RuntimeError) as exc:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": f"unreadable multipart body: {exc}"}},
            status=400,
        )
    # `confirm` may arrive as a form field ahead of the files (a browser sends parts in order), so
    # it is read as the stream advances rather than from a pre-parsed body — request.post() would
    # buffer every file into memory to give the same answer.
    #
    # 🔴 It approves a file only from her own request. An app's or an agent's `confirm` would be
    # the sender approving what it sends, and a step reads what was dropped (`{{run.dropped}}`).
    # And a file from anyone but her waits for her whatever the workflow auto-accepts, but an
    # agent's in its own chat's run (`_held_for_her`).
    by = approval_answer.of_request(request)
    owner = by.kind == approval_answer.OWNER
    confirmed = owner and confirm_granted_query(request.query)
    held = "" if owner else await asyncio.to_thread(_held_for_her, request, by, run_id)
    accepted: list[dict[str, Any]] = []
    while True:
        try:
            part = await reader.next()
        except (ValueError, AssertionError, RuntimeError) as exc:
            return web.json_response(
                {"error": {"code": "invalid_request", "message": f"malformed part: {exc}"}},
                status=400,
            )
        if part is None:
            break
        # A nested multipart reader is not a body part — skipped rather than duck-typed, the same
        # narrowing `api_upload_file` uses. Reading `.read_chunk` off it would be a runtime error.
        if not isinstance(part, BodyPartReader):
            continue
        name = part.name or ""
        if name == "confirm":
            said = (await part.text()).strip().lower() == "true"
            confirmed = confirmed or (owner and said)
            continue
        if name != "file":
            continue
        data = bytearray()
        over = False
        while True:
            chunk = await part.read_chunk(65536)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > MAX_DROP_BYTES:
                over = True
                break
        if over:
            _audit(request, "workflow_run_drop", "rejected", f"{run_id}:oversize")
            return web.json_response(
                {
                    "error": {
                        "code": "file_too_large",
                        "message": f"a dropped file may not exceed {MAX_DROP_BYTES} bytes",
                    }
                },
                status=413,
            )
        filename = part.filename or "dropped"
        mime = part.headers.get("Content-Type", "") if part.headers else ""
        dropped = bytes(data)
        # Before anything is made from it: the content scan every stored upload gets.
        try:
            await scan_upload(
                dropped, category_for(filename, mime or None), surface="workflow_drop"
            )
        except ContentRefused as exc:
            _audit(request, "workflow_run_drop", "rejected", f"{run_id}:{exc.code}")
            return exc.response()
        result = service.accept_dropped_file(
            run_id,
            filename=filename,
            data=dropped,
            mime=mime,
            confirmed=confirmed,
            held=held,
        )
        if not result.get("ok"):
            _audit(
                request,
                "workflow_run_drop",
                "denied",
                f"{run_id}:{result.get('code', '')}",
            )
            return _fail(result)
        _audit(
            request,
            "workflow_run_drop",
            "success",
            f"{run_id}:{(result.get('file') or {}).get('filename', '')}",
        )
        accepted.append(result.get("file") or {})
    if not accepted:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "no 'file' part in the request"}},
            status=400,
        )
    return _reply(service.drop_status(run_id) | {"accepted": accepted})


@_of_its_chat
async def api_run_outbox(request: web.Request) -> web.Response:
    """GET the run's published-artifact listing — the outbox half of the file drop."""
    return _reply(service.outbox(request.match_info.get("run_id", "")))


@_of_its_chat
async def api_run_introspect(request: web.Request) -> web.Response:
    """The nine-question introspection projection for one run.

    A pure read over the journal the run already wrote — the cost/latency strip, the template
    p50/p95 card, the said-no gate table with its fake-check warnings, the journal timeline and
    attempt ledger, and the Proof section, in ONE response.

    One response rather than five routes on purpose: the checklist is a property of the whole
    surface, not of any single number, and `checklist_gaps` can only report a hole in a payload
    it can see in full. Five routes would let the cockpit render eight answers and never learn
    that the ninth was missing.
    """
    result = run_cockpit.introspect(request.match_info.get("run_id", ""))
    if not _answers_gates(request):
        result = _without_gate_tokens(result)
    return _reply(result)


def _answers_gates(request: web.Request) -> bool:
    """Whether the caller of *request* may be handed a gate's resume token: not an app. Every route
    that takes one (``/resume``, ``/confirm``, a park's answer) refuses an app, so a token handed to
    one is a credential it can do nothing with but keep."""
    return not request.get("app", "")


def _without_gate_tokens(result: dict[str, Any]) -> dict[str, Any]:
    """The cockpit's *result* with each open ask's resume token blanked."""
    answers = result.get("answers") if isinstance(result, dict) else None
    if not isinstance(answers, dict):
        return result
    asks = answers.get("approval")
    if not isinstance(asks, list):
        return result
    shown = [{**a, "resume_token": ""} if isinstance(a, dict) else a for a in asks]
    return {**result, "answers": {**answers, "approval": shown}}


@_of_its_chat
async def api_run_ledger_rails(request: web.Request) -> web.Response:
    """GET the run's two ledger rails — findings and verdict/ROI.

    The run-side counterpart of the loop cockpit's two rails, which the loop side serves off
    `GET /api/loops/{id}` (`store.get_redacted` attaches `findings` + `verdicts`). Both are
    projections over the ledger this run already wrote, so this route stores nothing and
    mints no kind.

    Its own route rather than a field on `introspect` because the two payloads have different
    costs: `introspect` reads this template's sibling runs to earn its p50/p95 card, while these
    rails are one run's own ledger. A cockpit paints the rails on connect and opens introspection
    on demand, so folding them together would make the cheap read pay for the expensive one.

    404s for an unknown run (`WF_RUN_NOT_FOUND`), so a polled deleted run is distinguishable from
    a warming-up one with empty rails.
    """
    return _reply(run_cockpit.ledger_rails(request.match_info.get("run_id", "")))


@_of_its_chat
async def api_run_deliverable(request: web.Request) -> web.Response:
    """GET the run's document deliverable + working log.

    The run-side counterpart of `GET /api/loops/{id}/report`, which the loop cockpit reads for its
    Deliverable tab. Two document slots, the kind-declared filename derived from the loop alias
    table rather than restated here, and every absence NAMED — "this kind produces a check, not a
    document" and "the worker has not written it yet" are different facts, and a blank panel is
    neither.

    Its own route rather than a field on `api_run_status`: the status payload is polled by every
    open run tab and by the stream's snapshot, and a document read (up to two stats plus a file read
    of a document that grows all run) has no business riding a poll. The panel reads it when the
    page opens, and again, quietly, each time a step of the run settles and when the run ends
    (`DeliverablePanel`'s `refreshKey`).

    Not `_guard`ed — a read, the same rule `api_run_workspace` and `api_run_ledger_rails` follow.
    Redacted at the service layer through the ledger redactor, because a worker-authored document is
    prose about whatever it was working on and a pasted token in a REPORT.md is exactly how a
    credential reaches a screenshot.

    404s for an unknown run (`WF_RUN_NOT_FOUND`), so a client polling a deleted run learns it is
    gone instead of reading "no document yet" forever.
    """
    return _reply(run_cockpit.run_deliverable(request.match_info.get("run_id", "")))


@_of_its_chat
async def api_run_output(request: web.Request) -> web.Response:
    """GET one node's output, masked the way the inspect drawer masks it.

    The store keeps an output as the node produced it, so this read masks it on the way out, with
    the journal's redactor that `api_run_node_inspect` uses."""
    result = service.output(
        request.match_info.get("run_id", ""), request.match_info.get("node_id", "")
    )
    if result.get("ok"):
        result = {**result, "output": journal.redact(result.get("output"))}
    return _reply(result)


@_of_its_chat
async def api_run_node_inspect(request: web.Request) -> web.Response:
    """The reconstructability set for one node, live while the run is.

    A read-only forensics view over data the controller already persisted: the resolved
    prompt (or a ref), the resolved inputs, the output (or an `artifact_ref` when it was
    offloaded), the attempt records, the ledger slice for this node, and whether the output
    was served from the resume cache. The run view renders this as an inspector drawer; this route
    is the sole caller today.

    SECRETS ABSENT is the contract. The service read returns persisted values verbatim, and
    the resolved prompt in particular is stored UN-redacted by the JOURNAL
    (`node_bindings.store_prompt` writes through `store.write_output`, not the redacting journal
    path). So every reconstructability field is routed through `journal.redact` — the SAME recursive
    redactor the journal writer uses, reused rather than re-derived so the two cannot drift — before
    it leaves the process. A credential that reached this endpoint would be a credential shipped to
    a browser, a bug report, and (via the drawer) a screenshot.

    This stays load-bearing after #3166. That change made the persisted prompt the POST-OUTBOUND-
    SCAN text, which is a different guarantee: the outbound scan only substitutes when the run's
    `scan_mode` is `redact`, it is forced to `warn` for local providers, and it never runs at all
    on a node whose completion was injected. `journal.redact` is the unconditional one.

    `resolved_prompt_redacted` / `resolved_prompt_scan` are deliberately NOT in the redacted set:
    they are a bool and a list of finding CLASS names, carrying no matched value, and running a
    credential redactor over the word "credential" would only garble the explanation.
    """
    result = service.inspect_node(
        request.match_info.get("run_id", ""), request.match_info.get("node_id", "")
    )
    if not result.get("ok"):
        return _fail(result)
    # Redact only the reconstructability payload — not the run_id/node_id/state routing
    # fields, which are engine-controlled identifiers a redactor might otherwise mangle.
    redacted_keys = (
        "resolved_prompt",
        "resolved_inputs",
        "output",
        "attempts",
        "ledger_events",
    )
    safe = {
        k: (journal.redact(v) if k in redacted_keys else v) for k, v in result.items() if k != "ok"
    }
    return web.json_response(safe)


@_of_its_chat
async def api_run_edit(request: web.Request) -> web.Response:
    run_id = request.match_info.get("run_id", "")
    body = await json_object_body(request)
    ops = body.get("ops")
    if not isinstance(ops, list) or not ops:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "'ops' must be a non-empty array"}},
            status=400,
        )
    if bool_field(body, "preview_only", default=False):
        # A preview is a READ, answered on the same path so a client can preview then apply with
        # one shape. It changes nothing, so it is not guarded: a Temporary chat previews an edit of
        # any run it can read, as its agent's `workflow_edit_preview` does in the gateway.
        return _reply(service.preview_edit(run_id, ops))
    denied = _guard(request, "workflow_run_edit", run_id=run_id)
    if denied is not None:
        return denied
    expect = body.get("expect_version")
    # Her edit, or an agent's: the tool server an agent CLI runs makes its `workflow_edit` here,
    # with the internal credential. An agent's edit is the chat's, as the tool's is in the
    # gateway, and carries no yes of hers, whatever its body says.
    hers = approval_answer.of_request(request) == approval_answer.YOU
    result = service.edit_run(
        run_id,
        ops,
        supervisor=_supervisor(request),
        expect_version=int(expect) if isinstance(expect, (int, float)) else None,
        confirm_cascade=confirm_granted(body, "confirm_cascade"),
        actor="user" if hers else "chat",
        # Her yes to a step the edit would let do more, the consent dialog's answer.
        owner_allowed=hers and confirm_granted(body),
        session_key=approval_answer.work_of_request(request),
    )
    if result.get("code") == "WF_MUT_NEEDS_OWNER_YES":
        field = str(result.get("field") or "")
        _audit(request, "workflow_run_edit", "denied", f"{field}: loosening without confirm")
        # She is asked; an agent, which cannot answer it, is told the refusal.
        return _posture_question(result) if hers else _reply(result)
    _audit(request, "workflow_run_edit", "success" if result.get("ok") else "failure", run_id)
    return _reply(result)


@_of_its_chat
async def api_run_policy_overrides(request: web.Request) -> web.Response:
    """PUT the run's sparse SupervisorPolicy overlay — prelaunch only.

    REPLACE semantics, matching the store contract (`store.set_policy_overrides`): the JSON
    body IS the overlay — only the knobs the user overrode, drawn from the five allowed
    per-instance keys (`supervisor_policy.OVERRIDABLE_POLICY_KEYS`) — and ``{}`` clears every
    override. A PUT, not a PATCH, because the wire verb should say what the store does.

    PRE-LAUNCH ONLY, and the gate is FORCED, not cautious (measured 2026-09-05):

    1. **A live edit would lose a write-write race with the engine.** The controller's
       ``_save_run`` (`controller.py`) persists the WHOLE run row via ``store.save``,
       rewriting `policy_overrides` from the controller's in-memory run — so an overlay
       edited under a live run is silently reverted by the engine's next save. (The store's
       narrow single-column UPDATE protects only the other direction.) Honoring a live edit
       would need an engine re-read or the steer-path machinery — out of this seam's scope.
    2. **Parity with the loop side.** ``loop/store.py::update_spec`` freezes the same five
       knobs at launch (its PRELAUNCH_STATUSES gate). The loop noun is retiring onto the run, and
       a run must not silently gain a capability loops never had.

    The gate lives in the service and reads the lifecycle PHASE (``RUN_PHASES[...] is
    LifecyclePhase.PRELAUNCH``), never the literal DRAFT status, so a future prelaunch
    status inherits it. Guarded and SEL-audited like every other run mutation: a policy
    override changes how much an unattended run may spend and whether a human gates it.

    Because the body replaces the whole overlay, it names the revision of the copy it was built
    from in ``If-Match`` — ``revisions.policy_overrides`` on the run status — and a stale one is
    refused with ``409 stale_write`` before anything is written.
    """
    denied = _guard(request, "workflow_run_policy_overrides")
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    body = await json_object_body(request)
    # The owner's loosening of a control (`supervisor_policy.POLICY_OVERRIDE_SECURITY`) needs
    # consent on the wire. `confirm` is the consent flag, not a knob, so it is not persisted.
    overrides = {k: v for k, v in body.items() if k != "confirm"}
    run = store.get(run_id)
    if run is not None and RUN_PHASES[run.status] is LifecyclePhase.PRELAUNCH:
        # 🔴 THE OVERLAY IS REPLACED ONLY OVER THE COPY IT WAS BUILT FROM. The editor PUTs its
        # whole copy with one knob changed, so a tab opened before another tab's edit reverted
        # that edit the moment it touched a different knob. Compared against the overlay the run
        # status reports, before the consent check (consent to a stale overlay is consent to the
        # wrong one) and with no await before the write. A launched run skips it: its overlay is
        # frozen, and the service's `run_not_prelaunch` says so whatever the base.
        stale = stale_write_refusal(
            request, run.policy_overrides, what=f"the policy overrides of the run {run_id!r}"
        )
        if stale is not None:
            _audit(request, "workflow_run_policy_overrides", refusal_outcome(stale), run_id)
            return stale
    if run is not None:
        from personalclaw.workflows.supervisor_policy import unconsented_override_loosening

        loosened = unconsented_override_loosening(
            run_id,
            (store.read_spec(run_id) or {}).get("root"),
            current=run.policy_overrides,
            new=overrides,
            body=body,
        )
        if loosened is not None:
            field, loosening = loosened
            _audit(request, "workflow_run_policy_overrides", "denied", f"{field}: without confirm")
            return consent_required(
                field,
                loosening.consent,
                title=LOOSEN_TITLE,
                change=loosening.change,
                caution=loosening.caution,
            )
    result = service.set_policy_overrides(run_id, overrides)
    _audit(
        request,
        "workflow_run_policy_overrides",
        "success" if result.get("ok") else "failure",
        run_id,
    )
    return _reply(result)


@_of_its_chat
async def api_run_cancel(request: web.Request) -> web.Response:
    denied = _guard(request, "workflow_run_cancel", run_id=request.match_info.get("run_id", ""))
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    result = service.cancel_run(run_id, supervisor=_supervisor(request))
    _audit(request, "workflow_run_cancel", "success" if result.get("ok") else "failure", run_id)
    return _reply(result)


@_of_its_chat
async def api_run_pause(request: web.Request) -> web.Response:
    denied = _guard(request, "workflow_run_pause", run_id=request.match_info.get("run_id", ""))
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    result = service.pause_run(run_id, supervisor=_supervisor(request))
    _audit(request, "workflow_run_pause", "success" if result.get("ok") else "failure", run_id)
    return _reply(result)


@_of_its_chat
async def api_run_steer(request: web.Request) -> web.Response:
    """POST a mid-run steering instruction.

    Guarded and audited like any other run mutation: injecting an instruction into a
    running autonomous job changes what it does, and a change to an unattended run that
    leaves no audit trail is exactly the kind that is impossible to reconstruct later.
    """
    denied = _guard(request, "workflow_run_steer")
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    body = await json_object_body(request)
    result = service.steer_run(run_id, str((body or {}).get("text", "")))
    _audit(request, "workflow_run_steer", "success" if result.get("ok") else "failure", run_id)
    return _reply(result)


@_of_its_chat
async def api_run_review(request: web.Request) -> web.Response:
    """GET this run's review findings, anchored against its workspace diff as it is right now.

    A READ, so it is not `_guard`ed as a mutation — but the anchor verdicts it returns are the
    thing the panel renders, and they are computed here rather than stored, so a stale finding
    can never render as truth.
    """
    return _reply(await review_findings(request.match_info.get("run_id", "")))


@_of_its_chat
async def api_run_review_triage(request: web.Request) -> web.Response:
    """POST accept/reject decisions; dispatch the accepted subset to the originating worker.

    Guarded and audited like every other run mutation: this is the endpoint that can change what
    a running autonomous worker does next, and it is the one place a review finding becomes an
    instruction. `dry_run: true` computes the same triage and delivers nothing.
    """
    denied = _guard(request, "workflow_run_review_triage")
    if denied is not None:
        return denied
    body = await json_object_body(request)
    run_id = request.match_info.get("run_id", "")
    result = await apply_triage(
        run_id,
        body.get("decisions"),
        dispatch=not bool_field(body, "dry_run", default=False),
    )
    _audit(
        request,
        "workflow_run_review_triage",
        "success" if result.get("ok") else "failure",
        run_id,
    )
    return _reply(result)


@_of_its_chat
async def api_run_steering(request: web.Request) -> web.Response:
    """GET what is queued but unconsumed — so the UI can show it as pending.

    A queued instruction the user cannot see is indistinguishable from one that was
    dropped, and they will queue it again.
    """
    denied = _guard(request, "workflow_run_status")
    if denied is not None:
        return denied
    return _reply(service.pending_steering(request.match_info.get("run_id", "")))


@_of_its_chat
async def api_run_resume(request: web.Request) -> web.Response:
    """Answer a gate, or clear a pause.

    The caller is who the request proved (`approval_answer.of_request`): only you answer a gate,
    and an app or an agent's tool that sends an answer is refused 403 `approval_owner_only`. The
    same holds for `budget`, the caps a cleared pause goes on with (`service.resume_run`): only you
    raise a run's caps, and a resume still at one is refused 409 `at_budget`.

    `channel` marks a REMOTE reply, which the engine owner-binds. An HTTP caller is already
    authenticated by the gateway, so it defaults to local — passing a channel through from
    an untrusted body would let a caller claim to be a channel and get the remote path's
    different rules.
    """
    denied = _guard(request, "workflow_run_resume", run_id=request.match_info.get("run_id", ""))
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    body = await json_object_body(request)
    result = service.resume_run(
        run_id,
        by=approval_answer.of_request(request),
        supervisor=_supervisor(request),
        token=str(body.get("resume_token", "") or ""),
        answer=body.get("answer"),
        always_allow=bool_field(body, "always_allow", default=False),
        budget=body.get("budget"),
    )
    _audit(request, "workflow_run_resume", "success" if result.get("ok") else "failure", run_id)
    return _reply(result)


@_of_its_chat
async def api_run_confirm(request: web.Request) -> web.Response:
    """Resolve a pending confirmation by verb — the seam the DagView's Approve/Deny binds to.

    Guarded by the same operation as `resume`, deliberately: this IS a resume with a verb
    vocabulary on top, and a separate permission would let a caller who may not answer a gate
    answer it through the other door.
    """
    denied = _guard(request, "workflow_run_resume", run_id=request.match_info.get("run_id", ""))
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    body = await json_object_body(request)
    result = service.resolve_confirmation(
        run_id,
        by=approval_answer.of_request(request),
        supervisor=_supervisor(request),
        verb=str(body.get("verb", "") or ""),
        token=str(body.get("resume_token", "") or ""),
        note=str(body.get("note", "") or ""),
    )
    _audit(
        request,
        "workflow_run_confirm",
        "success" if result.get("ok") else "failure",
        f"{run_id}:{body.get('verb', '')}",
    )
    return _reply(result)


@_of_its_chat
async def api_run_rewind(request: web.Request) -> web.Response:
    return await _reentry(request, "workflow_run_rewind", service.rewind_run)


@_of_its_chat
async def api_run_from(request: web.Request) -> web.Response:
    return await _reentry(request, "workflow_run_from", service.run_from)


async def _reentry(request: web.Request, operation: str, fn: Any) -> web.Response:
    denied = _guard(request, operation, run_id=request.match_info.get("run_id", ""))
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    body = await json_object_body(request)
    node_id = str(body.get("node_id", "") or "")
    if not node_id:
        return web.json_response(
            {"error": {"code": "invalid_request", "message": "'node_id' is required"}}, status=400
        )
    kwargs: dict[str, Any] = {
        "supervisor": _supervisor(request),
        "confirm_cascade": confirm_granted(body, "confirm_cascade"),
        # The work of a run an allowed automation started changes only a run of its own.
        "session_key": approval_answer.work_of_request(request),
    }
    if fn is service.rewind_run:
        kwargs["redo_effects"] = bool_field(body, "redo_effects", default=False)
        kwargs["force"] = bool_field(body, "force", default=False)
    result = fn(run_id, node_id, **kwargs)
    _audit(request, operation, "success" if result.get("ok") else "failure", run_id)
    return _reply(result)


@_of_its_chat
async def api_run_fork(request: web.Request) -> web.Response:
    denied = _guard(request, "workflow_run_fork", run_id=request.match_info.get("run_id", ""))
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    body = await json_object_body(request)
    result = service.fork_run(
        run_id,
        checkpoint_id=str(body.get("checkpoint_id", "") or ""),
        note=str(body.get("note", "") or ""),
        supervisor=_supervisor(request),
        session_key=approval_answer.work_of_request(request),
    )
    _audit(request, "workflow_run_fork", "success" if result.get("ok") else "failure", run_id)
    return _reply(result, status=201 if result.get("ok") else 200)


@_of_its_chat
async def api_run_start_draft(request: web.Request) -> web.Response:
    """Start an existing DRAFT run — the launch a forked run had no verb for (#372).

    Distinct from `POST /api/workflows/runs`, which takes a def NAME and creates the row it
    starts. This one addresses a run that already exists, because the whole point of forking is
    that the child carries the parent's lineage and inherited state: creating a second run from
    the same def would launch something else entirely and leave the fork stranded.

    Guarded by `workflow_run_start`, the same operation the create-and-start route uses. A
    separate permission would let a caller who may not start a workflow start one through the
    other door — and starting a draft spends exactly the same money. The draft is a run that
    exists, so a Temporary or Incognito chat's call starts only one of its own (`_guard`), and the
    work of a run an allowed automation started starts none (`service.start_draft_run`).
    """
    denied = _guard(request, "workflow_run_start", run_id=request.match_info.get("run_id", ""))
    if denied is not None:
        return denied
    run_id = request.match_info.get("run_id", "")
    result = await service.start_draft_run(
        run_id,
        started_by=command_inputs.of_request(request),
        supervisor=_supervisor(request),
        session_key=approval_answer.work_of_request(request),
    )
    _audit(request, "workflow_run_start", "success" if result.get("ok") else "failure", run_id)
    # 202, matching the create-and-start route's non-blocking arm: the tick loop is scheduled, and
    # the run's own status endpoint is where its progress is read.
    return _reply(result, status=202 if result.get("ok") else 200)


@_of_its_chat
async def api_run_continuations(request: web.Request) -> web.Response:
    """The pending resume tokens for a run — what a needs-input inbox renders.

    The ask and the handoff ride along so a client can render the whole card from one call
    rather than fetching per token.

    🔴 A TERMINAL RUN HAS NO ANSWERABLE GATE, and this route used to say otherwise. It checked
    only that the run EXISTS, so a run that failed hours ago still handed out live resume tokens
    — measured on two of them (#583). The inbox faithfully rendered what the API advertised: a
    filled **Approve** button beside a "Handled" chip, on a run that could never consume the
    answer (`service.resume_run` refuses with `WF_RUN_NOT_LIVE`, because `_live()` returns None
    for a run with no controller). A control that cannot succeed is worse than an absent one:
    the user spends the click and gets a raw error code.

    The filter is HERE rather than in `list_continuations`, deliberately. That function's own
    docstring enumerates six consumers — including the controller's per-epoch idempotency check
    and the rewind drop — which need the pending records regardless of run status. Narrowing it
    would fix a rendering bug by breaking the engine. What is wrong is the ADVERTISEMENT.

    `run_status` rides along so a client can say WHY nothing is answerable without a second
    fetch: "this run failed" and "you already answered this" are different sentences, and an
    empty list alone cannot tell them apart.

    The ask and the handoff are masked as the cockpit masks them, and an app is handed no resume
    token (:func:`_answers_gates`): the routes that take one refuse an app.
    """
    from personalclaw.workflows.human_input import list_continuations
    from personalclaw.workflows.models import TERMINAL_RUN_STATUSES

    run_id = request.match_info.get("run_id", "")
    run = store.get(run_id)
    if run is None:
        return _fail({"code": "WF_RUN_NOT_FOUND", "message": f"no run {run_id!r}"})
    status = getattr(run, "status", "")
    pending = [] if status in TERMINAL_RUN_STATUSES else list_continuations(run_id)
    answers = _answers_gates(request)
    return web.json_response(
        {
            "continuations": [
                {
                    "resume_token": c.token if answers else "",
                    "node_id": c.node_id,
                    "instance_path": c.instance_path,
                    # As the run's cockpit shows them, through the journal's redactor.
                    "ask": journal.redact(c.ask),
                    "handoff": journal.redact(c.handoff),
                    "expires_at": c.expires_at,
                    "expired": c.expired,
                }
                for c in pending
            ],
            "run_status": str(getattr(status, "value", status) or ""),
        }
    )


async def api_audit(request: web.Request) -> web.Response:
    """Diagnose only: what a heal would change, which a heal of its own then runs."""
    dry_run = request.query.get("dry_run", "true").lower() not in ("false", "0", "no")
    if not dry_run:
        # A GET only reads: the cross-site check and the request log cover a POST, not a GET.
        return json_error(
            "bad_request",
            message="This only diagnoses. To heal the runs, POST /api/workflows/audit/heal.",
            status=400,
        )
    return _reply(await _audit_runs(request, dry_run=True))


async def api_audit_heal(request: web.Request) -> web.Response:
    """Heal the run store: terminal statuses onto runs no live controller drives."""
    denied = _guard(request, "workflow_audit_heal")
    if denied is not None:
        return denied
    result = await _audit_runs(request, dry_run=False)
    _audit(request, "workflow_audit_heal", "success")
    return _reply(result)


async def _audit_runs(request: web.Request, *, dry_run: bool) -> Any:
    """The audit over the runs its caller reads (`chat_runs`, walked off the loop): another chat's
    own run is neither listed nor healed."""
    reader = reader_of(request, request.app.get("state"))
    only = None if reader.everyone else await asyncio.to_thread(chat_runs.live_runs_read, reader)
    return service.audit(dry_run=dry_run, supervisor=_supervisor(request), only=only)


async def api_manifest(request: web.Request) -> web.Response:
    return _reply(service.manifest())


# ── per-run SSE ──────────────────────────────────────────────────────────────


@_of_its_chat
async def api_run_events(request: web.Request) -> web.Response | web.StreamResponse:
    """Per-run event stream, snapshot-then-subscribe.

    The snapshot goes out BEFORE subscribing: a client that subscribed first would
    miss everything between connect and the first event, and then render a run that looks
    stalled. A TERMINAL run closes immediately instead of holding a connection open forever
    waiting for events that will never arrive.

    The snapshot is schema-validated before transmission (`projection.project`): the widget
    builds its entire view-model from this one frame, so a malformed field does not degrade
    the widget, it corrupts it — and the failure would surface in a browser console rather
    than here where it is one line to fix.
    """
    from personalclaw.workflows.models import TERMINAL_RUN_STATUSES
    from personalclaw.workflows.projection import project
    from personalclaw.workflows.watchdog import registry_key

    run_id = request.match_info.get("run_id", "")
    run = store.get(run_id)
    if run is None:
        return _fail({"code": "WF_RUN_NOT_FOUND", "message": f"no run {run_id!r}"})

    state = request.app.get("state")
    registry = None
    if state is not None:
        getter = getattr(state, "workflow_sse", None)
        registry = getter() if callable(getter) else getter
    if registry is None:
        return web.json_response(
            {"error": {"code": "engine_unavailable", "message": "no event registry"}}, status=503
        )

    key = registry_key(run_id)
    snap, _issues = project(run_id)
    snapshot = json.dumps(shown_status(snap))
    return await stream_response(
        request,
        registry.hub(key),
        on_connect=[("workflow_snapshot", snapshot)],
        registry_evict=(registry, key),
        close_after_connect=run.status in TERMINAL_RUN_STATUSES,
    )


# ── registration ─────────────────────────────────────────────────────────────


def register_workflow_routes(app: web.Application) -> None:
    """Mount `/api/workflows/*`.

    Route order matters in aiohttp: the literal `/runs` paths are registered BEFORE
    `/{name}`, or a request for `/api/workflows/runs` would match the def-detail route and
    look for a definition named "runs".
    """
    app.router.add_get("/api/workflows/manifest", api_manifest)
    app.router.add_get("/api/workflows/audit", api_audit)
    app.router.add_post("/api/workflows/audit/heal", api_audit_heal)
    app.router.add_get("/api/workflows/attention", api_attention)

    # Runs — before the def wildcard.
    app.router.add_get("/api/workflows/runs", api_runs_list)
    app.router.add_post("/api/workflows/runs", api_run_start)
    app.router.add_post("/api/workflows/batches", api_batch_start)
    app.router.add_get("/api/workflows/batches/{name}", api_batch_state)
    app.router.add_post("/api/workflows/agent-saves", api_agent_save)
    app.router.add_post("/api/workflows/agent-plans", api_agent_plan)
    app.router.add_get("/api/workflows/runs/{run_id}", api_run_status)
    app.router.add_get("/api/workflows/runs/{run_id}/observe", api_run_observe)
    app.router.add_delete("/api/workflows/runs/{run_id}", api_run_delete)
    app.router.add_get("/api/workflows/runs/{run_id}/events", api_run_events)
    app.router.add_get("/api/workflows/runs/{run_id}/continuations", api_run_continuations)
    app.router.add_get("/api/workflows/runs/{run_id}/workspace", api_run_workspace)
    app.router.add_get("/api/workflows/runs/{run_id}/drop", api_run_drop_status)
    app.router.add_post("/api/workflows/runs/{run_id}/drop", api_run_drop)
    app.router.add_get("/api/workflows/runs/{run_id}/outbox", api_run_outbox)
    app.router.add_get("/api/workflows/runs/{run_id}/introspect", api_run_introspect)
    app.router.add_get("/api/workflows/runs/{run_id}/ledger-rails", api_run_ledger_rails)
    app.router.add_get("/api/workflows/runs/{run_id}/deliverable", api_run_deliverable)
    app.router.add_get("/api/workflows/runs/{run_id}/outputs/{node_id}", api_run_output)
    app.router.add_get("/api/workflows/runs/{run_id}/nodes/{node_id}/inspect", api_run_node_inspect)
    app.router.add_post("/api/workflows/runs/{run_id}/edit", api_run_edit)
    app.router.add_put("/api/workflows/runs/{run_id}/policy-overrides", api_run_policy_overrides)
    app.router.add_post("/api/workflows/runs/{run_id}/start", api_run_start_draft)
    app.router.add_post("/api/workflows/runs/{run_id}/cancel", api_run_cancel)
    app.router.add_post("/api/workflows/runs/{run_id}/pause", api_run_pause)
    app.router.add_post("/api/workflows/runs/{run_id}/resume", api_run_resume)
    app.router.add_post("/api/workflows/runs/{run_id}/confirm", api_run_confirm)
    app.router.add_post("/api/workflows/runs/{run_id}/steer", api_run_steer)
    app.router.add_get("/api/workflows/runs/{run_id}/steering", api_run_steering)
    app.router.add_get("/api/workflows/runs/{run_id}/review", api_run_review)
    app.router.add_post("/api/workflows/runs/{run_id}/review/triage", api_run_review_triage)
    app.router.add_post("/api/workflows/runs/{run_id}/rewind", api_run_rewind)
    app.router.add_post("/api/workflows/runs/{run_id}/run-from", api_run_from)
    app.router.add_post("/api/workflows/runs/{run_id}/fork", api_run_fork)

    # Definitions. `surfacing` is a literal path and MUST precede `/{name}`, or a request for it
    # would match the def-detail route and look for a definition named "surfacing" — the same
    # ordering hazard this function's docstring records for `/runs`.
    app.router.add_get("/api/workflows/surfacing", api_defs_surfacing)
    app.router.add_get("/api/workflows", api_defs_list)
    app.router.add_post("/api/workflows", api_def_save)
    # Versions + refiner. These carry a segment AFTER `{name}`, so they do not collide
    # with the one-segment def-detail/delete routes below; registered here beside their siblings.
    app.router.add_get("/api/workflows/{name}/versions", api_def_versions)
    app.router.add_get("/api/workflows/{name}/versions/diff", api_def_version_diff)
    # AFTER `/diff`: routes match in registration order, and `{version}` would swallow it.
    app.router.add_get("/api/workflows/{name}/versions/{version}", api_def_version_detail)
    app.router.add_get("/api/workflows/{name}/ledger", api_def_ledger)
    app.router.add_get("/api/workflows/{name}/automations", api_def_automations)
    app.router.add_post("/api/workflows/{name}/refine", api_def_refine)
    app.router.add_post("/api/workflows/{name}/a2a-publish", api_def_a2a_publish)
    app.router.add_get("/api/workflows/{name}", api_def_detail)
    app.router.add_get("/api/workflows/{name}/trajectory", api_template_trajectory)
    app.router.add_delete("/api/workflows/{name}", api_def_delete)
