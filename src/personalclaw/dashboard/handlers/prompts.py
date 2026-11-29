"""Prompts (Agent SOPs) and Skills API handlers."""

import logging
import re
from pathlib import Path
from typing import Any

from aiohttp import web

from personalclaw.dashboard.state import DashboardState
from personalclaw.http_errors import json_error
from personalclaw.security import MASK_CONFLICT, redact_for_display, restore_masked_spans
from personalclaw.skills.loader import (
    DASHBOARD_SKILL_SOURCE_VALUE,
    DIRECT_SKILL_MAX_CONTENT_CHARS,
    SkillsLoader,
    validate_skill_md,
    with_source_marker,
)
from personalclaw.stale_write import revision_of, stale_write_refusal

from ._shared import _get_skills, _list_marketplace_skills

logger = logging.getLogger(__name__)

MAX_PROMPT_BYTES = 100_000  # 100 KB — public constant, imported across dashboard + gateway + tests


def _sel():
    """Late-binding sel() — allows monkeypatching at parent package level."""
    import personalclaw.dashboard.handlers as _pkg

    return _pkg.sel()


# ── Prompts (Agent SOPs) ──


def _provider_prompt_to_listing(tpl: "Any") -> dict[str, Any]:
    """Adapter: format a PromptTemplate into the listing shape, including the
    structured fields (kind, title, description, variables, tags) so the UI can
    render them.
    """
    out = {
        "name": tpl.name,
        "fullName": tpl.name,
        "kind": tpl.kind,
        "title": tpl.title,
        "description": tpl.description,
        "path": "",  # provider-managed; opaque to clients
        "package": "",
        "source": tpl.source,
        "variables": [v.to_dict() for v in tpl.variables],
        "tags": list(tpl.tags),
        "updated_at": getattr(tpl, "updated_at", 0.0),
    }
    # Runnable "campaign template": surface launch_spec so the list/detail can
    # show the "runnable" badge + fill-and-launch. Omitted when empty (plain prompt).
    spec = getattr(tpl, "launch_spec", None)
    if spec:
        out["launch_spec"] = dict(spec)
    return out


def _snippet_to_listing(snip: "Any") -> dict[str, Any]:
    """Adapter: format a PromptSnippet into the listing shape, with whether PersonalClaw ships it
    (``bundled``) and, for one it ships, whether its copy here differs from the shipped words
    (``edited``), which the Prompts library marks and offers to Reset."""
    return {
        "name": snip.name,
        "title": snip.title,
        "description": snip.description,
        "source": snip.source,
        "variables": [v.to_dict() for v in snip.variables],
        "tags": list(snip.tags),
        "updated_at": getattr(snip, "updated_at", 0.0),
        **_shipped_state(snip),
    }


def _shipped_state(snip: "Any") -> dict[str, bool]:
    """``bundled``: PersonalClaw ships a snippet of this name; ``edited``: its copy here no longer
    reads as shipped. A shipped file that cannot be read says neither."""
    from personalclaw.prompt_providers.runtime import shipped_snippet

    try:
        shipped = shipped_snippet(snip.name)
    except OSError:
        logger.warning("the shipped copy of snippet %r cannot be read", snip.name, exc_info=True)
        shipped = None
    if shipped is None:
        return {"bundled": False, "edited": False}
    return {"bundled": True, "edited": str(snip.content or "").rstrip("\n") != shipped.content}


# ── What a detail read's `revision` describes ──
#
# The editors save a prompt or a snippet WHOLE — every field is rebuilt from the copy the page
# read — so a save from a copy that went stale would undo whatever changed since
# (`personalclaw/stale_write.py`). The revision is taken over exactly the fields the editor sends
# back, as the detail read shows them (content redacted, as it is on the wire). The fields the
# page never sends are left out on purpose: `updated_at` is the file's mtime, which the
# migrate-on-read and the bundled-snippet seeder rewrite without touching the content, and
# `used_by`/`merged_variables`/`includes` move when ANOTHER record changes. Counting any of them
# would refuse a save over a change that did not touch this record's text.


def _shown(item: "Any") -> dict[str, Any]:
    """A saved prompt or snippet as a write answers with it: its content masked like the detail
    read's. A save restores every marker it was sent, so answering with ``to_dict()`` handed the
    editor back the very values its read had masked."""
    return {**item.to_dict(), "content": redact_for_display(item.content)}


def _prompt_document(tpl: "Any") -> dict[str, Any]:
    """The part of a prompt its editor edits and sends back, as the detail read shows it."""
    return {
        "name": tpl.name,
        "kind": tpl.kind,
        "title": tpl.title,
        "description": tpl.description,
        "content": redact_for_display(tpl.content),
        "variables": [v.to_dict() for v in tpl.variables],
        "tags": list(tpl.tags),
        "launch_spec": dict(tpl.launch_spec or {}),
    }


def _snippet_document(snip: "Any") -> dict[str, Any]:
    """The part of a snippet its editor edits and sends back, as the detail read shows it."""
    return {
        "name": snip.name,
        "title": snip.title,
        "description": snip.description,
        "content": redact_for_display(snip.content),
        "variables": [v.to_dict() for v in snip.variables],
        "tags": list(snip.tags),
    }


def _snippet_resolver(provider: "Any"):
    """A name → PromptSnippet resolver for the render engine's {{> name}} includes."""
    return lambda n: provider.get_snippet(n) if provider is not None else None


def _snippet_usages(provider: "Any", name: str) -> dict[str, list[str]]:
    """Which prompts + OTHER snippets include ``{{> name}}`` directly. Used to warn
    before deleting an in-use snippet (deleting it would make every includer render a
    ``[missing snippet: name]`` marker) and to surface the reverse dependency in the
    detail view. Best-effort: any provider error yields empty lists."""
    from personalclaw.prompt_providers.engine import included_snippet_names

    prompts: list[str] = []
    snippets: list[str] = []
    try:
        for p in provider.list_prompts():
            if name in included_snippet_names(p.content):
                prompts.append(p.name)
        for s in provider.list_snippets():
            if s.name != name and name in included_snippet_names(s.content):
                snippets.append(s.name)
    except Exception:
        logger.debug("snippet usage scan failed for %s", name, exc_info=True)
    return {"prompts": prompts, "snippets": snippets}


def _list_provider_prompts(kind: str = "") -> list[dict[str, Any]]:
    from personalclaw.prompt_providers import get_default_provider
    from personalclaw.prompt_providers.registry import _ensure_default_providers_registered

    _ensure_default_providers_registered()
    provider = get_default_provider()
    if provider is None:
        return []
    prompts = provider.list_prompts()
    if kind:
        prompts = [p for p in prompts if p.kind == kind]
    return [_provider_prompt_to_listing(p) for p in prompts]


def _value_map(body: dict, *, documented: str) -> tuple[dict[str, Any] | None, str | None]:
    """The variable→value map for render/preview bodies, accepting both wire keys.

    Render/launch/snippet-render documented ``variables``; preview documented
    ``values`` (its ``variables`` key is the DECLARATIONS list). Each endpoint read
    only its own key and silently ignored the other's, so the same well-formed map
    produced a false ``missing required variable`` on render and a silent
    no-substitution preview (#635). One contract for all four: the documented key
    wins when present; the sibling key is accepted as an alias only when it
    unambiguously holds a value map (a dict — preview's declarations LIST never
    qualifies); a non-dict under the documented key is still a 400 naming that key.

    Returns ``(values, None)`` or ``(None, error_message)``.
    """
    alias = "values" if documented == "variables" else "variables"
    raw = body.get(documented)
    if raw is None and isinstance(body.get(alias), dict):
        raw = body.get(alias)
    raw = raw or {}
    if not isinstance(raw, dict):
        return None, f"{documented} must be an object"
    return raw, None


async def api_prompts(request: web.Request) -> web.Response:
    """GET /api/prompts[?kind=system|user] — list prompt templates via the provider."""
    kind_q = request.query.get("kind", "")
    kind = kind_q.strip() if isinstance(kind_q, str) else ""
    prompts = _list_provider_prompts(kind)
    _sel().log_tool_invocation(
        session_key="",
        agent="api",
        source="dashboard",
        tool_name="api_prompts_list",
        tool_kind="prompt",
        outcome="ok",
        metadata={"count": len(prompts), "kind": kind or "all"},
    )
    return web.json_response(prompts)


def _get_default_prompt_provider():
    """Return the registered native PromptProvider, ensuring the default
    bundled provider has been registered before first use.
    """
    from personalclaw.prompt_providers import get_default_provider
    from personalclaw.prompt_providers.registry import _ensure_default_providers_registered

    _ensure_default_providers_registered()
    return get_default_provider()


async def api_prompt_detail(request: web.Request) -> web.Response:
    """GET /api/prompts/{name} — read a prompt template via the PromptProvider."""
    raw = request.match_info["name"]
    bare = raw.split("/", 1)[-1] if "/" in raw else raw

    provider = _get_default_prompt_provider()
    tpl = provider.get_prompt(bare) if provider is not None else None
    if tpl is None:
        _sel().log_tool_invocation(
            session_key="",
            agent="api",
            source="dashboard",
            tool_name="api_prompt_detail",
            tool_kind="prompt",
            outcome="not_found",
            metadata={"name": raw},
        )
        return web.json_response({"error": "not found"}, status=404)

    content = redact_for_display(tpl.content)
    # The full variable set the fill-in UI must render = the prompt's own vars ∪
    # the vars of every snippet it transitively includes (host wins on name clash).
    from personalclaw.prompt_providers.engine import included_snippet_names, merged_variables

    merged = merged_variables(tpl, _snippet_resolver(provider))
    _sel().log_tool_invocation(
        session_key="",
        agent="api",
        source="dashboard",
        tool_name="api_prompt_detail",
        tool_kind="prompt",
        outcome="ok",
        metadata={"name": bare, "source": "provider"},
    )
    return web.json_response(
        {
            **_provider_prompt_to_listing(tpl),
            "content": content,
            "merged_variables": [v.to_dict() for v in merged],
            "includes": included_snippet_names(tpl.content),
            # What `PUT /api/prompts/{name}` must name in `If-Match` (see `_prompt_document`).
            "revision": revision_of(_prompt_document(tpl)),
        }
    )


def _restore_masked_content(body: dict[str, Any], stored_content: str) -> dict[str, Any] | None:
    """Return `body` with any echoed-back redaction mask in `content` restored from the store.

    A write path that accepts a string the server itself generated as a mask overwrites the
    real content with the mask. Both save handlers route their body through here so neither can
    regress independently; a body with no `content` key is passed through untouched (a partial
    update is not an attempt to rewrite the body).
    """
    submitted = body.get("content")
    if not isinstance(submitted, str):
        return body
    restored = restore_masked_spans(submitted, stored_content)
    if restored is None:
        return None
    if restored == submitted:
        return body
    return {**body, "content": restored}


def _build_prompt_template(body: dict[str, Any], default_name: str = "") -> Any:
    """Construct a PromptTemplate from a request body, raising ValueError on
    bad shape so callers can return a 400.
    """
    from personalclaw.prompt_providers.base import PromptTemplate

    raw_name = body.get("name") or default_name or ""
    if not isinstance(raw_name, str):
        raise ValueError("'name' must be a string")
    name = raw_name.strip()
    if not name:
        raise ValueError("Missing 'name' field")
    return PromptTemplate.from_dict(
        {
            "name": name,
            "kind": body.get("kind") or "",  # from_dict infers system/user when blank
            "title": body.get("title") or "",
            "description": body.get("description") or "",
            "content": body.get("content") or "",
            "variables": body.get("variables") or [],
            "tags": body.get("tags") or [],
            # Runnable template: a launch_spec turns a prompt into a campaign
            # template. from_dict ignores a non-dict, so a plain prompt stays plain.
            "launch_spec": body.get("launch_spec") or {},
        }
    )


async def api_prompt_create(request: web.Request) -> web.Response:
    """POST /api/prompts — create a new prompt template via the registered provider."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)

    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    try:
        tpl = _build_prompt_template(body)
        provider.create_prompt(tpl)
    except ValueError as exc:
        msg = str(exc)
        status = 409 if "already exists" in msg else 400
        return web.json_response({"error": msg}, status=status)
    return web.json_response({"ok": True, "name": tpl.name, "prompt": _shown(tpl)})


#: Use cases whose rendered prompt is WRITTEN TO DISK rather than rendered per turn — so a
#: change to the binding, or to the bound prompt's text, reaches nothing until the file is
#: regenerated. The orchestrator skill is rendered into ``skills/orchestrator/SKILL.md`` and
#: that file is what loads; saving a binding used to leave it on the previous prompt.
_MATERIALIZED_USE_CASES = ("orchestrator_skill",)


def _serves(use_case: str, prompt_name: str) -> bool:
    """Whether ``prompt_name`` (a native prompt) is the one ``use_case`` resolves to now."""
    from personalclaw.providers.prompt_use_cases import DEFAULT_PROMPT_PROVIDER, active_prompt_ref

    return active_prompt_ref(use_case) == f"{DEFAULT_PROMPT_PROVIDER}:{prompt_name}"


def _rematerialize(use_cases: "list[str] | tuple[str, ...]") -> None:
    """Regenerate every on-disk rendering among ``use_cases`` so the saved binding or text
    is what loads. Each regenerator honours its own feature gate."""
    if "orchestrator_skill" in use_cases:
        from personalclaw.dashboard.handlers.agents import _regen_orchestrator

        _regen_orchestrator()


async def api_prompt_save(request: web.Request) -> web.Response:
    """PUT /api/prompts/{name} — update an existing prompt template.

    Every field is replaced by the body, so the request names the revision it was built from
    in ``If-Match`` — the detail read's ``revision``. A copy that went stale is refused with
    ``409 stale_write`` and nothing is written; the response carries the new revision.
    """
    raw = request.match_info["name"]
    bare = raw.split("/", 1)[-1] if "/" in raw else raw
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)

    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    stored = provider.get_prompt(bare)
    if stored is not None:
        # 🔴 THE WHOLE PROMPT IS WRITTEN ONLY OVER THE COPY IT WAS BUILT FROM. The editor rebuilds
        # every field — `variables`, `tags` and `launch_spec` wholesale — from what it read, so a
        # save from a tab opened before another save (or before an app update or a history
        # rollback rewrote the file) replaced that newer prompt without a word. Checked before the
        # mask restore below, which reads hidden values back from what is stored NOW — right only
        # for a copy that was built from it.
        stale = stale_write_refusal(request, _prompt_document(stored), what=f"the prompt {bare!r}")
        if stale is not None:
            return stale
        # The editor is seeded from the REDACTED read, so it echoes our own masks back. Restore
        # them from the stored value before anything is written — otherwise a save (even a
        # title-only one) persists `[REDACTED: …]` over the real content, and prompts keep no
        # history to recover it from. See `restore_masked_spans`.
        merged = _restore_masked_content(body, stored.content)
        if merged is None:
            return web.json_response({"error": MASK_CONFLICT}, status=409)
        body = merged
    try:
        tpl = _build_prompt_template(body, default_name=bare)
        provider.update_prompt(bare, tpl)
    except FileNotFoundError:
        return web.json_response({"error": "not found"}, status=404)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    _rematerialize([uc for uc in _MATERIALIZED_USE_CASES if _serves(uc, bare)])
    # The new revision is taken from a re-read: it must describe what is STORED, because that
    # is what the next save from this editor is compared against.
    saved = provider.get_prompt(bare) or tpl
    return web.json_response(
        {"ok": True, "prompt": _shown(tpl), "revision": revision_of(_prompt_document(saved))}
    )


async def api_prompt_delete(request: web.Request) -> web.Response:
    """DELETE /api/prompts/{name} — remove a user prompt via the provider."""
    raw = request.match_info["name"]
    bare = raw.split("/", 1)[-1] if "/" in raw else raw

    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    # Decided BEFORE the delete: afterwards the binding still names the prompt, but it is
    # no longer there to compare against.
    served = [uc for uc in _MATERIALIZED_USE_CASES if _serves(uc, bare)]
    if not provider.delete_prompt(bare):
        return web.json_response({"error": "not found"}, status=404)
    _rematerialize(served)
    return web.json_response({"ok": True})


async def api_prompt_render(request: web.Request) -> web.Response:
    """POST /api/prompts/{name}/render — render a prompt template with the
    supplied variable values. Returns the substituted content.
    """
    raw = request.match_info["name"]
    bare = raw.split("/", 1)[-1] if "/" in raw else raw
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)
    values, verr = _value_map(body, documented="variables")
    if verr is not None:
        return web.json_response({"error": verr}, status=400)

    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    tpl = provider.get_prompt(bare)
    if tpl is None:
        return web.json_response({"error": "not found"}, status=404)
    from personalclaw.prompt_providers.base import PromptRenderError
    from personalclaw.prompt_providers.engine import render_template

    try:
        # Compose-aware: resolve {{> snippet}} includes through the provider.
        rendered = render_template(tpl, values, resolver=_snippet_resolver(provider))
    except PromptRenderError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    rendered = redact_for_display(rendered)
    return web.json_response({"name": bare, "rendered": rendered})


# Fields a template's launch_spec may carry through to the loop create body. The
# rendered content becomes `task`; everything else is a loop-launch knob. Kept to the
# spine + goal knobs a fill-and-launch needs — the same fields LoopComposer sends.
_LAUNCH_SPEC_FIELDS = (
    "kind",
    "agent",
    "model",
    "provider",
    "provider_agent",
    "reasoning_effort",
    "execution",
    "roster",
    "strategy_id",
    "intake_rigor",
    "attended",
    "autopilot",
    "max_cycles",
    "skill_ids",
    "workflow_ids",
    "project_id",
    "success_criteria",
    "kind_config",
)


async def api_campaign_template_launch(request: web.Request) -> web.Response:
    """POST /api/prompts/{name}/launch {variables} — instantiate a RUNNABLE template
    — render the content with the supplied values into a task, then create + start
    a loop from the template's ``launch_spec``.

    Pure composition of existing seams — the Prompts render engine + the loop
    create/start path (``_build_loop_from_body`` → ``store.create`` → ``manager.start``),
    exactly what LoopComposer + the loop action handler do. No new engine, no dual path:
    a template without a ``launch_spec`` is a plain prompt and can't launch (400)."""
    raw = request.match_info["name"]
    bare = raw.split("/", 1)[-1] if "/" in raw else raw
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)
    values, verr = _value_map(body, documented="variables")
    if verr is not None:
        return web.json_response({"error": verr}, status=400)

    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    tpl = provider.get_prompt(bare)
    if tpl is None:
        return web.json_response({"error": "not found"}, status=404)
    spec = tpl.launch_spec if isinstance(tpl.launch_spec, dict) else {}
    if not spec:
        return web.json_response(
            {"error": "This template isn't runnable — it has no launch spec."}, status=400
        )

    # 1) Render the task via the SAME engine the render endpoint uses (compose-aware).
    from personalclaw.prompt_providers.base import PromptRenderError
    from personalclaw.prompt_providers.engine import render_template

    try:
        task = render_template(tpl, values, resolver=_snippet_resolver(provider))
    except PromptRenderError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    task = task.strip()
    if len(task) < 12:
        return web.json_response(
            {"error": "The rendered task is too short — fill in more of the template."}, status=400
        )

    # 2) Build a loop create body from the launch_spec (over the rendered task). Allow
    # a per-launch project_id override (a template run scoped to the active project).
    create_body: dict[str, Any] = {k: spec[k] for k in _LAUNCH_SPEC_FIELDS if k in spec}
    create_body["task"] = task
    if body.get("project_id"):
        create_body["project_id"] = str(body["project_id"])
    if not str(create_body.get("name") or "").strip():
        create_body["name"] = tpl.title or bare
    # Tag the loop's origin so the launched run is identifiable as a template instance.
    kc = dict(create_body.get("kind_config") or {})
    kc.setdefault("origin", "campaign_template")
    kc.setdefault("template_name", bare)
    create_body["kind_config"] = kc

    # 3) Create + start via the loop seam — reused verbatim (validation included), never
    # re-implemented. Import here to avoid a module-load cycle (loop_routes imports late).
    from personalclaw.dashboard.handlers import loop_routes as LR
    from personalclaw.loop import kinds, manager, store, validation
    from personalclaw.loop.loop import KINDS

    kinds.ensure_loaded()
    kind = str(create_body.get("kind", "goal")).strip().lower() or "goal"
    if kind not in KINDS:
        return web.json_response({"error": f"Unknown loop kind: {kind!r}"}, status=400)
    create_body["kind"] = kind
    v = validation.validate(create_body, agent_exists=LR._agent_exists(create_body))
    if not v.can_start:
        return web.json_response({"error": "Validation failed", **v.to_dict()}, status=400)
    # A loops-table loop, whatever its kind: its worker runs on the Loops chain.
    no_tools = await validation.worker_tools_blocker(create_body)
    if no_tools:
        return LR._cannot_use_tools(no_tools)
    loop = store.create(LR._build_loop_from_body(create_body))

    # Launch-time re-validation (a kind may block start, e.g. brownfield-no-workspace).
    strat = kinds.get_or_none(loop.kind)
    blocker = getattr(strat, "launch_blocker", None)
    reason = blocker(loop) if blocker else None
    if reason:
        # Leave the created (unstarted) draft so the user can fix + launch from the UI.
        return web.json_response(
            {"error": reason, "loop_id": loop.id, "started": False}, status=422
        )

    from personalclaw.triggers.nudge import get_instance

    svc = get_instance()
    if svc is None:
        return web.json_response(
            {"error": "autonudge unavailable", "loop_id": loop.id, "started": False}, status=503
        )
    await manager.start(request.app["state"], svc, loop.id)
    return web.json_response(
        {"ok": True, "loop_id": loop.id, "kind": loop.kind, "started": True}, status=201
    )


async def api_prompt_preview(request: web.Request) -> web.Response:
    """POST /api/prompts/preview — render ARBITRARY (unsaved) template content
    through the real engine, for the live authoring preview.

    Body: ``{content, variables?: [PromptVariable], values?: {name: value},
    kind?}``. Returns ``{rendered, ok, error?, detected_variables, includes}`` —
    the same render path the runtime uses, so the preview can never drift from
    what the agent receives (the key lesson from peer prompt UIs)."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)
    content = body.get("content")
    if not isinstance(content, str):
        return web.json_response({"error": "content must be a string"}, status=400)
    values, verr = _value_map(body, documented="values")
    if verr is not None:
        return web.json_response({"error": verr}, status=400)

    from personalclaw.prompt_providers.base import PromptRenderError, PromptVariable
    from personalclaw.prompt_providers.engine import (
        extract_inline_variables,
        included_snippet_names,
        render,
    )

    # Mirror the create path's contract: a malformed variables[] entry is a 400,
    # not a 500. from_dict raises ValueError on an unknown `type` (and TypeError
    # on non-iterable `options`); create routes those through its ValueError→400
    # handler, so the preview of the SAME payload must not crash instead.
    try:
        variables = [
            PromptVariable.from_dict(v)
            for v in (body.get("variables") or [])
            if isinstance(v, dict) and v.get("name")
        ]
    except (ValueError, TypeError) as exc:
        return json_error("invalid_request", message=str(exc), status=400)
    provider = _get_default_prompt_provider()
    resolver = _snippet_resolver(provider) if provider is not None else None

    detected = [v.to_dict() for v in extract_inline_variables(content)]
    includes = included_snippet_names(content)
    try:
        rendered = render(content, variables, values, resolver=resolver)
    except PromptRenderError as exc:
        return web.json_response(
            {
                "ok": False,
                "error": str(exc),
                "detected_variables": detected,
                "includes": includes,
            }
        )
    rendered = redact_for_display(rendered)
    return web.json_response(
        {
            "ok": True,
            "rendered": rendered,
            "detected_variables": detected,
            "includes": includes,
        }
    )


async def api_prompt_syntax(_request: web.Request) -> web.Response:
    """GET /api/prompts/syntax — the template-language reference the authoring UI
    renders as a click-to-insert cheatsheet + autocomplete source. Generated from
    the live engine so docs can never drift from behavior."""
    from personalclaw.prompt_providers.engine import BUILT_IN_FUNCTIONS

    # Function catalog grouped by category (name + a one-line signature/desc).
    fn_meta: dict[str, tuple[str, str, str]] = {
        # name: (category, signature, description)
        "upper": ("string", "upper(s)", "Uppercase."),
        "lower": ("string", "lower(s)", "Lowercase."),
        "capitalize": ("string", "capitalize(s)", "Capitalize the first letter."),
        "title": ("string", "title(s)", "Title-case each word."),
        "trim": ("string", "trim(s)", "Strip leading/trailing whitespace."),
        "replace": ("string", "replace(s, a, b)", "Replace occurrences of a with b."),
        "length": ("string", "length(s)", "Length of a string/list/dict."),
        "truncate": ("string", "truncate(s, n=80)", "Truncate to n chars with an ellipsis."),
        "split": ("string", "split(s, sep=',')", "Split a string into a list."),
        "substring": ("string", "substring(s, start, end?)", "Slice a string by index."),
        "join": ("array", "join(xs, sep=', ')", "Join a list into a string."),
        "first": ("array", "first(xs)", "First element."),
        "last": ("array", "last(xs)", "Last element."),
        "count": ("array", "count(xs)", "Number of elements."),
        "sort": ("array", "sort(xs)", "Sorted copy."),
        "slice": ("array", "slice(xs, start, end?)", "Sub-list by index."),
        "push": ("array", "push(xs, item)", "List with item appended."),
        "filter": ("array", "filter(xs)", "Drop falsy elements."),
        "map": ("array", "map(xs, prop)", "Pluck a property from each item."),
        "contains": ("array", "contains(coll, item)", "Membership test (string/list/dict)."),
        "min": ("array", "min(xs)", "Smallest element."),
        "max": ("array", "max(xs)", "Largest element."),
        "keys": ("object", "keys(o)", "Object keys."),
        "values": ("object", "values(o)", "Object values."),
        "entries": ("object", "entries(o)", "[[key, value], …] pairs."),
        "get": ("object", "get(o, 'a.b', fallback?)", "Nested dot-path access with a fallback."),
        "json": ("util", "json(v)", "Serialize to JSON."),
        "parse": ("util", "parse(s)", "Parse a JSON string."),
        "default": ("util", "default(v, fallback)", "Fallback when v is empty/None."),
        "uuid": ("util", "uuid()", "Random UUID."),
        "date": ("util", "date()", "Current UTC ISO-8601 timestamp."),
        "timestamp": ("util", "timestamp()", "Current UTC unix seconds."),
        "add": ("math", "add(a, b)", "a + b."),
        "subtract": ("math", "subtract(a, b)", "a - b."),
        "multiply": ("math", "multiply(a, b)", "a × b."),
        "divide": ("math", "divide(a, b)", "a ÷ b (0 on divide-by-zero)."),
        "round": ("math", "round(a, n=0)", "Round to n decimals."),
        "abs": ("math", "abs(a)", "Absolute value."),
        "if": ("logic", "if(cond, a, b)", "Inline ternary — a when cond is truthy, else b."),
        "unless": (
            "logic",
            "unless(cond, a, b)",
            "Inverse ternary — b when cond is truthy, else a.",
        ),
        "isString": ("type", "isString(v)", "True if v is a string."),
        "isNumber": ("type", "isNumber(v)", "True if v is a number."),
        "isBoolean": ("type", "isBoolean(v)", "True if v is a boolean."),
        "isArray": ("type", "isArray(v)", "True if v is a list."),
        "isObject": ("type", "isObject(v)", "True if v is an object."),
        "isEmpty": ("type", "isEmpty(v)", "True if v is empty/None."),
    }
    functions = [
        {
            "name": name,
            "category": fn_meta.get(name, ("util", f"{name}(…)", ""))[0],
            "signature": fn_meta.get(name, ("util", f"{name}(…)", ""))[1],
            "description": fn_meta.get(name, ("util", f"{name}(…)", ""))[2],
            "insert": f"{name}()",
        }
        for name in sorted(BUILT_IN_FUNCTIONS)
    ]
    constructs = [
        {
            "category": "variable",
            "label": "Variable",
            "snippet": "{{ name }}",
            "description": "Insert a variable's value. Dot-paths and list indexes work: {{ user.name }}, {{ items.0 }}.",  # noqa: E501
        },
        {
            "category": "variable",
            "label": "Typed variable",
            "snippet": "{{ name::text }}",
            "description": "Declare a variable's input type inline: text, textarea, number, boolean, or select::[a, b].",  # noqa: E501
        },
        {
            "category": "conditional",
            "label": "If / elif / else",
            "snippet": "{% if cond %}\n…\n{% elif other %}\n…\n{% else %}\n…\n{% endif %}",
            "description": "Branch on a condition. Operators: == != > < >= <=, membership (x in y), booleans (and / or / not), grouping ( ).",  # noqa: E501
        },
        {
            "category": "loop",
            "label": "For loop",
            "snippet": "{% for item in items %}\n{{ item }}\n{% endfor %}",
            "description": "Iterate a list/object/string. Inside: loop.index, loop.index1, loop.first, loop.last, loop.length.",  # noqa: E501
        },
        {
            "category": "function",
            "label": "Function call",
            "snippet": "{{ upper(name) }}",
            "description": "Call a built-in. Calls nest: {{ upper(trim(name)) }}.",
        },
        {
            "category": "include",
            "label": "Include snippet",
            "snippet": "{{> snippet-name }}",
            "description": "Inline a reusable snippet (recursive, cycle-safe).",
        },
        {
            "category": "comment",
            "label": "Comment",
            "snippet": "{# note #}",
            "description": "A comment — stripped from the output.",
        },
        {
            "category": "whitespace",
            "label": "Whitespace trim",
            "snippet": "{%- … -%}",
            "description": "A leading/trailing '-' trims adjacent whitespace: {{- x -}}, {%- if … -%}.",  # noqa: E501
        },
    ]
    return web.json_response({"functions": functions, "constructs": constructs})


# ── Prompt snippets (reusable {{> name}} fragments) ──


def _build_snippet(body: dict[str, Any], default_name: str = "") -> Any:
    from personalclaw.prompt_providers.base import PromptSnippet

    raw_name = body.get("name") or default_name or ""
    if not isinstance(raw_name, str):
        raise ValueError("'name' must be a string")
    name = raw_name.strip()
    if not name:
        raise ValueError("Missing 'name' field")
    return PromptSnippet.from_dict(
        {
            "name": name,
            "title": body.get("title") or "",
            "description": body.get("description") or "",
            "content": body.get("content") or "",
            "variables": body.get("variables") or [],
            "tags": body.get("tags") or [],
        }
    )


async def api_snippets(request: web.Request) -> web.Response:
    """GET /api/prompt-snippets — list reusable snippets via the provider."""
    provider = _get_default_prompt_provider()
    snippets = provider.list_snippets() if provider is not None else []
    return web.json_response([_snippet_to_listing(s) for s in snippets])


async def api_snippet_detail(request: web.Request) -> web.Response:
    """GET /api/prompt-snippets/{name} — read a snippet (with redacted content)."""
    bare = request.match_info["name"]
    provider = _get_default_prompt_provider()
    snip = provider.get_snippet(bare) if provider is not None else None
    if snip is None:
        return web.json_response({"error": "not found"}, status=404)
    content = redact_for_display(snip.content)
    return web.json_response(
        {
            **_snippet_to_listing(snip),
            "content": content,
            "used_by": _snippet_usages(provider, bare),
            # What `PUT /api/prompt-snippets/{name}` must name in `If-Match` (`_snippet_document`).
            "revision": revision_of(_snippet_document(snip)),
        }
    )


async def api_snippet_create(request: web.Request) -> web.Response:
    """POST /api/prompt-snippets — create a snippet."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)
    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    try:
        snip = _build_snippet(body)
        provider.create_snippet(snip)
    except ValueError as exc:
        msg = str(exc)
        status = 409 if "already exists" in msg else 400
        return web.json_response({"error": msg}, status=status)
    return web.json_response({"ok": True, "name": snip.name, "snippet": _shown(snip)})


async def api_snippet_save(request: web.Request) -> web.Response:
    """PUT /api/prompt-snippets/{name} — update a snippet.

    A whole-record replace, like a prompt save: the request names the detail read's
    ``revision`` in ``If-Match``, a stale one is refused with ``409 stale_write``, and the
    response carries the new revision.
    """
    bare = request.match_info["name"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)
    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    stored_snip = provider.get_snippet(bare)
    if stored_snip is not None:
        # The whole snippet is rebuilt from the page's copy — the prompt save's rule, for the same
        # reason: a stale copy is refused before anything is restored or written.
        stale = stale_write_refusal(
            request, _snippet_document(stored_snip), what=f"the snippet {bare!r}"
        )
        if stale is not None:
            return stale
        # Same read/write asymmetry as a prompt save — `api_snippet_detail` redacts too.
        merged = _restore_masked_content(body, stored_snip.content)
        if merged is None:
            return web.json_response({"error": MASK_CONFLICT}, status=409)
        body = merged
    try:
        snip = _build_snippet(body, default_name=bare)
        provider.update_snippet(bare, snip)
    except FileNotFoundError:
        return web.json_response({"error": "not found"}, status=404)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    saved = provider.get_snippet(bare) or snip
    return web.json_response(
        {"ok": True, "snippet": _shown(snip), "revision": revision_of(_snippet_document(saved))}
    )


async def api_snippet_delete(request: web.Request) -> web.Response:
    """DELETE /api/prompt-snippets/{name} — remove a snippet.

    Refuses while the snippet is still included by any prompt/snippet (deleting it
    would make every includer render a ``[missing snippet: name]`` marker — silent
    breakage). The caller must remove the ``{{> name}}`` references first. A `?force=1`
    override is honored for the rare intentional orphan-delete."""
    bare = request.match_info["name"]
    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    if provider.get_snippet(bare) is None:
        return web.json_response({"error": "not found"}, status=404)
    force = str(request.query.get("force", "")).strip() in ("1", "true")
    if not force:
        usages = _snippet_usages(provider, bare)
        refs = usages["prompts"] + usages["snippets"]
        if refs:
            return web.json_response(
                {
                    "error": f"Snippet is included by {len(refs)} item(s): {', '.join(refs[:6])}"
                    f"{'…' if len(refs) > 6 else ''}. Remove those {{{{> {bare}}}}} references first, or pass force=1.",  # noqa: E501
                    "used_by": usages,
                },
                status=409,
            )
    if not provider.delete_snippet(bare):
        return web.json_response({"error": "not found"}, status=404)
    return web.json_response({"ok": True})


async def api_snippet_reset(request: web.Request) -> web.Response:
    """POST /api/prompt-snippets/{name}/reset — put a bundled snippet's shipped words back.

    The owner's Reset of a snippet PersonalClaw ships that they edited: its copy is written back
    as shipped, so a later shipped change reaches it again. It discards their edit, so it needs
    their explicit ``{"confirm": true}`` (``safety_flags.confirm_granted``), which the Prompts
    library's Reset sends once they have said yes; ``400 confirmation_required`` without it, and
    the copy is left as it was. ``404 not_found`` for a snippet PersonalClaw does not ship.
    Answers the snippet as the detail read does, with its revision.
    """
    from personalclaw.prompt_providers.native_provider import reset_bundled_snippet
    from personalclaw.request_validation import json_object_body
    from personalclaw.safety_flags import confirm_granted

    bare = request.match_info["name"]
    if not confirm_granted(await json_object_body(request)):
        return json_error("confirmation_required", status=400)
    try:
        written = reset_bundled_snippet(bare)
    except OSError:
        logger.warning("could not reset snippet %r", bare, exc_info=True)
        return json_error("internal_error", status=500)
    provider = _get_default_prompt_provider()
    snip = provider.get_snippet(bare) if written and provider is not None else None
    if snip is None:
        return json_error("not_found", status=404)
    return web.json_response(
        {
            "ok": True,
            "snippet": {**_snippet_to_listing(snip), "content": redact_for_display(snip.content)},
            "revision": revision_of(_snippet_document(snip)),
        }
    )


def register_snippet_reset_route(app: web.Application) -> None:
    """``POST /api/prompt-snippets/{name}/reset`` (:func:`api_snippet_reset`), registered beside
    its handler: a route whose verb discards state is read with the handler it names, which must
    gate on the owner's confirm (``tests/rails/test_destructive_actions_confirm_tree.py``)."""
    app.router.add_post("/api/prompt-snippets/{name:.+}/reset", api_snippet_reset)


async def api_snippet_render(request: web.Request) -> web.Response:
    """POST /api/prompt-snippets/{name}/render — preview a snippet standalone."""
    bare = request.match_info["name"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)
    values, verr = _value_map(body, documented="variables")
    if verr is not None:
        return web.json_response({"error": verr}, status=400)
    provider = _get_default_prompt_provider()
    if provider is None:
        return web.json_response({"error": "no prompt provider registered"}, status=503)
    snip = provider.get_snippet(bare)
    if snip is None:
        return web.json_response({"error": "not found"}, status=404)
    from personalclaw.prompt_providers.base import PromptRenderError
    from personalclaw.prompt_providers.engine import render_snippet

    try:
        rendered = render_snippet(snip, values, resolver=_snippet_resolver(provider))
    except PromptRenderError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    rendered = redact_for_display(rendered)
    return web.json_response({"name": bare, "rendered": rendered})


# ── Prompt use-case bindings ──


async def api_prompt_bindings(_request: web.Request) -> web.Response:
    """GET /api/prompts/bindings — which prompt serves each runtime use-case.

    Returns the use-case vocabulary, the current binding per use-case (or the
    bundled default when unbound), and the available prompts to pick from.
    """
    from personalclaw.providers.prompt_use_cases import (
        DEFAULT_PROMPT_NAME,
        DEFAULT_PROMPT_PROVIDER,
        PROMPT_CATEGORY_HINT,
        PROMPT_CATEGORY_LABEL,
        PROMPT_CATEGORY_ORDER,
        active_prompt_ref,
        all_prompt_use_cases,
        load_active_prompts,
        use_case_category,
        use_case_hint,
        use_case_label,
    )

    active = load_active_prompts()
    default_ref = f"{DEFAULT_PROMPT_PROVIDER}:{DEFAULT_PROMPT_NAME}"
    # The full bindable vocabulary = core catalog UNION app-owned use-cases, so an
    # app that ships its own prompts surfaces them in the bindings UI too.
    use_cases = all_prompt_use_cases()
    bindings = [
        {
            "use_case": uc,
            "ref": active.get(uc, ""),  # "" = unbound (uses the use-case default)
            # The prompt that actually resolves: bound ref, else this use-case's
            # own tailored bundled prompt (NOT the shared chat default).
            "effective_ref": active_prompt_ref(uc),
            # How the row describes itself. The vocabulary owns this, so a UI cannot
            # cover four of forty contexts and fall back to printing the raw key —
            # and an app-owned use case arrives already described.
            "label": use_case_label(uc),
            "hint": use_case_hint(uc),
            "category": use_case_category(uc),
        }
        for uc in use_cases
    ]
    # Only the groups that actually hold a row, in the catalog's declared order — a
    # heading over nothing is worse than no heading.
    present = {b["category"] for b in bindings}
    categories = [
        {"key": key, "label": PROMPT_CATEGORY_LABEL[key], "hint": PROMPT_CATEGORY_HINT[key]}
        for key in PROMPT_CATEGORY_ORDER
        if key in present
    ]
    return web.json_response(
        {
            "use_cases": list(use_cases),
            "default_ref": default_ref,
            "bindings": bindings,
            "categories": categories,
            "available": _list_provider_prompts(),
        }
    )


async def api_prompt_bindings_save(request: web.Request) -> web.Response:
    """PUT /api/prompts/bindings — set the prompt bound to one use-case.

    Body: ``{"use_case": "<uc>", "ref": "<provider:prompt>" | ""}``. An empty
    ``ref`` clears the binding (the use-case falls back to the bundled default).
    """
    from personalclaw.providers.prompt_use_cases import (
        load_active_prompts,
        save_active_prompts,
        split_ref,
        valid_prompt_use_cases,
    )

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)

    use_case = body.get("use_case", "")
    ref = body.get("ref", "")
    # Type-check BEFORE the membership test: `in` against the use-case frozenset
    # raises TypeError on an unhashable body value (list/dict) — a 500 where the
    # adjacent `ref` guard correctly returns 400.
    if not isinstance(use_case, str) or use_case not in valid_prompt_use_cases():
        return web.json_response({"error": f"unknown use_case: {use_case!r}"}, status=400)
    if ref and not isinstance(ref, str):
        return web.json_response({"error": "ref must be a string"}, status=400)

    active = load_active_prompts()
    if ref:
        parsed = split_ref(ref)
        if not parsed:
            return web.json_response(
                {"error": "ref must be '<provider>:<prompt-name>'"}, status=400
            )
        provider_name, prompt_name = parsed
        # Validate the target prompt exists before binding.
        from personalclaw.prompt_providers.registry import (
            _ensure_default_providers_registered,
            get_prompt_provider,
        )

        _ensure_default_providers_registered()
        provider = get_prompt_provider(provider_name)
        if provider is None or provider.get_prompt(prompt_name) is None:
            return web.json_response({"error": f"prompt not found: {ref!r}"}, status=404)
        active[use_case] = ref
    else:
        active.pop(use_case, None)  # clear → falls back to default
    save_active_prompts(active)
    if use_case in _MATERIALIZED_USE_CASES:
        _rematerialize([use_case])
    _sel().log_api_access(
        caller=request.get("user") or "dashboard",
        operation="prompt.binding.set",
        outcome="ok",
        source="dashboard",
        resources=f"{use_case}={ref or '(default)'}",
    )
    return await api_prompt_bindings(request)


# ── Skills ──


def _skill_write_refusal(name: str, content: str) -> web.Response | None:
    errors = validate_skill_md(
        content,
        expected_name=name,
        max_chars=DIRECT_SKILL_MAX_CONTENT_CHARS,
    )
    if not errors:
        return None
    return web.json_response(
        {"error": f"SKILL.md validation failed: {'; '.join(errors)}"},
        status=400,
    )


async def api_skill_detail(request: web.Request) -> web.Response:
    """GET/PUT /api/skills/{name} — get or update a skill. (Listing is served by
    handlers/skills.py::api_skills_list; deletion by api_skills_delete.)

    The read's ``content`` is the skill's own text — its SKILL.md as its author wrote it — with
    that text's ``revision``; ``refinements`` are the accepted refinements applied on top of it
    when it loads, and ``loaded`` is the body a session is given. The PUT replaces the own text
    and must name the read's revision in ``If-Match``: a stale one is refused with ``409
    stale_write`` and nothing is written. A refinement stays where it is kept and is applied once:
    a copy of one in the PUT's text is not written into the file.

    Both read and write the copy agents get, the one the Skills list shows: with ``?agent=``, the
    one that agent gets (its own copy, where it has one), so the row of an agent's own skill edits
    that copy and not the library's skill of the same name."""
    state: DashboardState = request.app["state"]
    name = request.match_info["name"]
    agent = request.query.get("agent", "").strip()
    skills = SkillsLoader(install_builtins=False, agent=agent) if agent else _get_skills(state)

    if request.method == "PUT":
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON body must be an object"}, status=400)
        content = body.get("content", "")
        if not isinstance(content, str):
            return web.json_response({"error": "content must be a string"}, status=400)
        if not content:
            return web.json_response({"error": "content is required"}, status=400)
        refusal = _skill_write_refusal(name, content)
        if refusal is not None:
            return refusal
        what = f"the skill {name!r}"
        current = skills.skill_text(name)
        if current is not None:
            # 🔴 A SKILL.md IS REPLACED ONLY OVER THE COPY IT WAS BUILT FROM. The gateway rewrites
            # skills on its own — the curator ages them, a session refines them, an app or pack
            # update re-seeds them — and an editor opened before any of that used to save its old
            # copy straight over it. Compared against the skill's own text, the document this
            # replaces, and again by the writer under the library's lock (`over`), so a write
            # from another process between the two is refused too.
            stale = stale_write_refusal(request, current, what=what)
            if stale is not None:
                return stale
            if skills.update_skill(name, content, over=current):
                return web.json_response(
                    {"ok": True, "revision": revision_of(skills.skill_text(name))}
                )
            now = skills.skill_text(name)
            if now is not None and now != current:
                stale = stale_write_refusal(request, now, what=what)
                if stale is not None:
                    return stale
        # A skill no read can find is not written either: there is no copy to be based on. Nor is
        # one outside this library (the folder other AI tools share), which PersonalClaw only reads.
        return web.json_response({"error": "not found"}, status=404)

    # GET. `load_skill` first: it is the gate a suppressed skill is held at, and the load that puts
    # a file an earlier save doubled back to its own text.
    own: str | None = None
    if skills.load_skill(name) is not None:
        own = skills.skill_text(name)
    elif name.startswith("marketplace/"):
        bare_name = name.split("/", 1)[1]  # strip prefix
        for s in await _list_marketplace_skills():
            if s["name"] == bare_name or s["key"] == name:
                if s["path"]:
                    from personalclaw.hooks import validate_file_path  # noqa: F811

                    resolved = validate_file_path(s["path"])
                    if resolved is None:
                        return web.json_response({"error": "access denied"}, status=403)
                    try:
                        own = Path(resolved).read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        pass
                break
    if own is None:
        return web.json_response({"error": "not found"}, status=404)
    from personalclaw.skills import overlays

    # The skill's own text and that text's revision, the accepted refinements applied on top of it
    # in the order they load, and the skill as a session loads it.
    applied = overlays.applied(name)
    return web.json_response(
        {
            "name": name,
            "content": own,
            "revision": revision_of(own),
            "refinements": [a.to_dict() for a in applied],
            "loaded": overlays.render(own, [a.block for a in applied]),
        }
    )


async def api_skills_create(request: web.Request) -> web.Response:
    """POST /api/skills — create a new skill.

    The body's frontmatter ``name`` must equal the key (``validate_skill_md``): the key is the
    skill's directory and the id every other skills route addresses it by, so a body that names
    a different skill is refused rather than rewritten. The dashboard's dialog keeps its template's
    ``name:`` in step with the key as the user types, which is what lets its default path succeed.

    The route also records HOW the skill came to exist — ``source: dashboard``, appended to the
    frontmatter when the body declares no ``source`` of its own — because it is the only party
    that knows: a body pasted into the dialog cannot say where it is being created. The stamped
    body is what gets validated, so the stored file passes the same check a later edit applies.
    """
    state: DashboardState = request.app["state"]
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON body must be an object"}, status=400)
    name = body.get("name", "")
    content = body.get("content", "")
    if not isinstance(name, str) or not isinstance(content, str):
        return web.json_response({"error": "name/content must be strings"}, status=400)
    name = name.strip()
    content = content.strip()
    if not name:
        return web.json_response({"error": "name is required"}, status=400)
    if not content:
        return web.json_response({"error": "content is required"}, status=400)
    # Sanitize name: lowercase, alphanumeric + hyphens + slashes for nesting
    safe_name = re.sub(r"[^a-z0-9\-/]", "-", name.lower()).strip("-").strip("/")
    safe_name = re.sub(r"/+", "/", safe_name)  # collapse multiple slashes
    if not safe_name:
        return web.json_response({"error": "invalid skill name"}, status=400)
    content = with_source_marker(content, DASHBOARD_SKILL_SOURCE_VALUE)
    refusal = _skill_write_refusal(safe_name, content)
    if refusal is not None:
        return refusal
    skills = _get_skills(state)
    ok = skills.create_skill(safe_name, content)
    if not ok:
        return web.json_response({"error": f"skill '{safe_name}' already exists"}, status=409)
    return web.json_response({"ok": True, "name": safe_name})
