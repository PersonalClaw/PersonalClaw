"""Pack dashboard routes.

The read + re-run surface behind the installed-pack ledger:

* ``GET /api/packs/installed`` — the durable ledger (:mod:`packs.installed`): each installed
  pack, its components, its connector resolutions + ``connector_missing:<name>`` markers, and
  whether a re-runnable setup interview is pending.
* ``POST /api/packs/{name}/finish-setup`` — the "Finish setup" chip's backend. A
  pack's ``setup/SKILL.md`` is a normal skill; "finishing setup" is invoking it. This route
  confirms the pack has a setup skill and returns its committed id + the chat slash-command
  the FE opens — it never runs the skill server-side (the interview runs under normal tool
  approval in a chat), and it is re-runnable (the ledger keeps ``setup_pending`` true).

The four pack KINDS' entry points, each one thin over a core function:

* ``GET /api/packs/bundled`` / ``POST /api/packs/bundled/{name}/install`` — the two shipped
  Domain OS packs, built from their authored source tree and imported through the import pipeline.
* ``POST /api/packs/{name}/roster/deploy`` — one-click team deploy. Deploys the
  ``always`` tier ONLY; the response names the dormant tiers so the caller can show what was
  deliberately not hired.
* ``POST /api/packs/{name}/triggers/deploy`` — the trigger sibling of the roster deploy.
  Adds a pack's staged triggers to Automations as DISABLED rows the user arms one at a time; it
  never lands one enabled (a pack cannot arm automation, even through its enable path).
* ``POST /api/packs/{name}/bindings`` — record one setup-interview answer. A
  ``folder`` binding must be an existing directory.
* ``POST /api/packs/prompt-card`` — the prompt-card importer. Files a proposal for
  review; writes no entity.
* ``POST /api/packs/one-link`` — import a one-link JSON document through the same
  import pipeline.

The discovery + maintenance half:

* ``GET /api/packs/proposals`` — the propose-only fingerprint cards. An ON-DEMAND scan
  ("Suggest packs"); it writes nothing, and it is one of only two callers of
  :func:`packs.fingerprint.scan_project` (the other is project-create).
* ``POST /api/packs/proposals/reject`` — remember a "no" per (project, pack), forever.
* ``POST /api/packs/{name}/update`` — the ``pack_owned`` update flow. DRY-RUN by default:
  it returns which components would be overwritten and which are skipped, with the drift note
  for each user-edited copy. ``confirm: true`` applies it.
* ``POST /api/packs/{name}/uninstall`` — the same rule run to removal (:mod:`packs.uninstall`).
  DRY-RUN by default; ``confirm: true`` removes every component you have not edited, and it is
  refused while an agent or automation deployed from the pack is still live.

Kept deliberately thin: every route is a few lines over a core function. Errors use the shared
envelope (``{"error": {"code", "message"}}``) so a caller branches on a stable code.

An import, an update or an uninstall reads, scans and hashes a whole pack, and the proposals scan
reads a project's files, so each runs on a worker thread, never on the event loop: there it would
hold every other request for as long. Every route that writes a pack's state (the installed-pack
ledger, its staged files, the agents and Automations rows a deploy adds) runs on a worker thread
too, and they run one at a time (:data:`_PACK_WRITES`), as they did when all of them ran on the
loop: the ledger is read, changed and written back whole, so two writers at once would drop one's
change.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any

from aiohttp import web

from personalclaw.http_errors import json_error
from personalclaw.request_validation import bool_field, json_object_body
from personalclaw.safety_flags import confirm_granted

logger = logging.getLogger(__name__)

#: One pack write at a time (an import, update or uninstall, a roster or trigger deploy, a setup
#: answer), each on a worker thread.
_PACK_WRITES = threading.Lock()


async def api_packs_installed(request: web.Request) -> web.Response:
    """List installed packs with connector-resolution, roster + setup-binding state."""
    from personalclaw.packs.installed import load_installed

    packs = [p.to_view() for p in load_installed()]
    return web.json_response({"packs": packs})


async def api_pack_finish_setup(request: web.Request) -> web.Response:
    """Return a pack's re-runnable setup interview (the "Finish setup" chip)."""
    name = request.match_info.get("name", "")
    from personalclaw.packs.installed import load_installed

    pack = next((p for p in load_installed() if p.name == name), None)
    if pack is None:
        return web.json_response({"error": f"pack not installed: {name}"}, status=404)
    if not pack.setup_skill:
        return web.json_response({"error": "pack has no setup skill"}, status=404)
    # The interview IS a skill invocation — re-runnable, under normal tool approval in chat.
    # We hand the FE the committed skill id + the slash-command that opens it; we never run
    # it server-side (no new execution surface). setup_pending stays true.
    return web.json_response(
        {
            "pack": pack.name,
            "setup_skill": pack.setup_skill,
            "command": f"/{pack.setup_skill}",
            "pending": pack.setup_pending,
        }
    )


async def api_packs_bundled(request: web.Request) -> web.Response:
    """List the Domain OS packs shipped in this build."""
    from personalclaw.packs.bundled import bundled_packs

    return web.json_response({"packs": [p.to_dict() for p in bundled_packs()]})


async def api_pack_bundled_install(request: web.Request) -> web.Response:
    """Build a shipped Domain OS pack and import it through the pack import pipeline.

    The archive is built into a SYSTEM tempdir and deleted afterwards: a bundled pack is
    reproducible from the wheel, so keeping the ZIP would be state nothing reads. Trust tier is
    BUILTIN (``_tier_for_origin`` — this pack came out of the installed package, not a
    URL), and `consent` is not a parameter: a BUILTIN pack that scanned DANGEROUS is a release
    defect, and the import refuses it regardless.
    """
    import shutil
    import tempfile
    from pathlib import Path

    from personalclaw.packs.bundled import BundledPackError, build_bundled, get_bundled
    from personalclaw.packs.import_ import PackImportRefused, import_pack
    from personalclaw.supply_chain import TrustTier

    name = request.match_info.get("name", "")
    if get_bundled(name) is None:
        return json_error("pack_not_bundled", message=f"no bundled pack named {name!r}", status=404)
    body = await json_object_body(request)
    staging = Path(tempfile.mkdtemp(prefix="pclaw-bundled-"))

    def build_and_import() -> Any:
        with _PACK_WRITES:
            archive = build_bundled(name, staging / f"{name}.pclaw")
            return import_pack(
                archive,
                tier=TrustTier.BUILTIN,
                connector_choices=_connector_choices(body),
            )

    try:
        plan = await asyncio.to_thread(build_and_import)
    except BundledPackError as exc:
        logger.error("bundled pack %s failed to build: %s", name, exc)
        return json_error("pack_build_failed", message=str(exc), status=500)
    except PackImportRefused as exc:
        return json_error(
            f"pack_refused_{exc.reason}",
            message=str(exc),
            status=409 if exc.reason == "needs_consent" else 400,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return web.json_response({"ok": True, "plan": plan.to_dict()})


async def api_pack_roster_deploy(request: web.Request) -> web.Response:
    """One-click team deploy: promote a pack's ``always`` roster tier.

    Only the ``always`` tier is deployed — the response's ``dormant`` list names every staged
    member deliberately left un-hired, so a UI can say so rather than implying the whole roster
    went live.
    """
    from personalclaw.packs.installed import load_installed
    from personalclaw.packs.roster import deploy_roster, load_roster

    name = request.match_info.get("name", "")

    def deploy() -> dict[str, list[str]] | str:
        with _PACK_WRITES:
            if not any(p.name == name for p in load_installed()):
                return "pack_not_installed"
            entries, _ = load_roster(name)
            if not entries:
                return "pack_has_no_roster"
            return deploy_roster(name)

    result = await asyncio.to_thread(deploy)
    if result == "pack_not_installed":
        return json_error("pack_not_installed", message=f"pack not installed: {name}", status=404)
    if isinstance(result, str):
        return json_error(
            "pack_has_no_roster", message=f"pack {name!r} ships no roster", status=404
        )
    return web.json_response({"ok": True, "pack": name, **result})


async def api_pack_triggers_deploy(request: web.Request) -> web.Response:
    """Add a pack's staged triggers to Automations — DISABLED.

    The trigger sibling of :func:`api_pack_roster_deploy`. Pack install stages triggers disabled
    (a pack must never arm automation); this makes them visible and manageable in
    Automations (``#/triggers``) as ordinary DISABLED rows the user arms one at a time. Every
    ``deployed`` id lands ``enabled=False``; ``skipped`` names any staged file too broken to run
    (reported, never raised, and never armed).
    """
    from personalclaw.config.loader import config_dir
    from personalclaw.packs.installed import load_installed
    from personalclaw.packs.triggers import deploy_triggers, staged_trigger_ids

    name = request.match_info.get("name", "")

    def deploy() -> dict[str, list[str]] | str:
        with _PACK_WRITES:
            if not any(p.name == name for p in load_installed()):
                return "pack_not_installed"
            if not staged_trigger_ids(name, config_dir()):
                return "pack_has_no_triggers"
            return deploy_triggers(name)

    result = await asyncio.to_thread(deploy)
    if result == "pack_not_installed":
        return json_error("pack_not_installed", message=f"pack not installed: {name}", status=404)
    if isinstance(result, str):
        return json_error(
            "pack_has_no_triggers", message=f"pack {name!r} staged no triggers", status=404
        )
    return web.json_response({"ok": True, "pack": name, **result})


async def api_pack_bindings(request: web.Request) -> web.Response:
    """Record one setup-interview answer — the folder the pack will read."""
    from personalclaw.packs.installed import BindingError, bind_answer

    name = request.match_info.get("name", "")
    body = await json_object_body(request)
    key = str(body.get("key", "") or "")
    value = str(body.get("value", "") or "")
    if not key:
        return json_error("binding_key_required", message="a `key` is required", status=400)

    def bind() -> Any:
        with _PACK_WRITES:
            return bind_answer(name, key, value)

    try:
        pack = await asyncio.to_thread(bind)
    except BindingError as exc:
        message = str(exc)
        status = 404 if message.startswith("pack not installed") else 400
        return json_error("binding_rejected", message=message, status=status)
    return web.json_response({"ok": True, "pack": pack.name, "unbound": pack.unbound})


async def api_pack_prompt_card(request: web.Request) -> web.Response:
    """Import a pasted prompt card — files a proposal, writes no entity."""
    from personalclaw.packs.prompt_cards import PromptCardError, import_prompt_card

    body = await json_object_body(request)
    try:
        result = await import_prompt_card(str(body.get("card", "") or ""))
    except PromptCardError as exc:
        return json_error("prompt_card_rejected", message=str(exc), status=400)
    except Exception as exc:  # noqa: BLE001 — a model/provider failure is the caller's answer
        logger.warning("prompt-card import failed: %s", exc, exc_info=True)
        return json_error("prompt_card_failed", message=f"{type(exc).__name__}: {exc}", status=502)
    return web.json_response({"ok": True, **result})


async def api_pack_one_link(request: web.Request) -> web.Response:
    """Import a one-link JSON document through the same import pipeline."""
    from personalclaw.packs.import_ import PackImportRefused
    from personalclaw.packs.onelink import OneLinkError, import_onelink

    body = await json_object_body(request)
    doc = body.get("link")
    if not isinstance(doc, dict):
        return json_error("one_link_required", message="a `link` object is required", status=400)
    consent = bool_field(body, "consent", default=False)

    def link_import() -> Any:
        with _PACK_WRITES:
            return import_onelink(doc, consent=consent, connector_choices=_connector_choices(body))

    try:
        plan = await asyncio.to_thread(link_import)
    except OneLinkError as exc:
        return json_error("one_link_rejected", message=str(exc), status=400)
    except PackImportRefused as exc:
        return json_error(
            f"pack_refused_{exc.reason}",
            message=str(exc),
            status=409 if exc.reason == "needs_consent" else 400,
        )
    return web.json_response({"ok": True, "plan": plan.to_dict()})


def _proposals_of(projects: list[Any]) -> tuple[list[dict], list[dict]]:
    """The on-demand fingerprint cards of *projects*, and the ones it could not scan: on a worker
    thread, since it reads each project's files."""
    from personalclaw.onboarding_import.floors import screened_failure
    from personalclaw.packs.fingerprint import SCAN_REASON_ON_DEMAND, scan_project, unscannable

    out: list[dict] = []
    unscanned: list[dict] = []
    for project in projects:
        refused = unscannable(project)
        if refused:
            unscanned.append({"project_id": project.id, "project": project.name, "reason": refused})
            continue
        try:
            out.extend(p.to_dict() for p in scan_project(project, reason=SCAN_REASON_ON_DEMAND))
        # one unscannable workspace must not blank the rest
        except Exception as exc:  # noqa: BLE001
            logger.warning("fingerprint scan failed for project %s: %s", project.id, exc)
            unscanned.append(
                {
                    "project_id": project.id,
                    "project": project.name,
                    "reason": screened_failure(exc),
                }
            )
    return out, unscanned


async def api_pack_proposals(request: web.Request) -> web.Response:
    """The propose-only fingerprint cards — an ON-DEMAND scan. Writes nothing.

    ``?project_id=`` scans one project; omitted, it scans every project that binds a workspace.
    Each card carries its confidence, the arithmetic behind it, and the inspect report of
    what the pack WOULD install. Already-installed packs and already-rejected (project, pack)
    pairs never appear, so this can be polled by a user without becoming nagware.

    ``unscanned`` names each project that was not scanned, and why: its folder is a protected
    location or is not there, or its scan failed. One unscannable workspace must not blank the
    others' cards, and it must not vanish either: without it a failed scan of every project
    answered the same empty list as a scan that matched nothing.

    ``fingerprinting`` is ``false`` when project fingerprinting is turned off, and then nothing
    was scanned at all: the empty list is "off", never "no pack matches".
    """
    from personalclaw.packs.fingerprint import fingerprinting_enabled
    from personalclaw.tasks.hierarchy import HierarchyStore

    wanted = str(request.query.get("project_id", "") or "").strip()
    projects = [p for p in HierarchyStore().list_projects() if not wanted or p.id == wanted]
    if wanted and not projects:
        return json_error("project_not_found", message=f"no project {wanted!r}", status=404)
    if not fingerprinting_enabled():
        return web.json_response({"proposals": [], "unscanned": [], "fingerprinting": False})

    out, unscanned = await asyncio.to_thread(_proposals_of, projects)
    return web.json_response({"proposals": out, "unscanned": unscanned, "fingerprinting": True})


async def api_pack_proposal_reject(request: web.Request) -> web.Response:
    """Remember that this project's user does not want this pack — the never-re-nag write."""
    from personalclaw.packs.fingerprint import reject_proposal

    body = await json_object_body(request)
    project_id = str(body.get("project_id", "") or "").strip()
    pack = str(body.get("pack", "") or "").strip()
    try:
        reject_proposal(project_id, pack)
    except ValueError as exc:
        return json_error("rejection_incomplete", message=str(exc), status=400)
    return web.json_response({"ok": True, "project_id": project_id, "pack": pack})


async def api_pack_update(request: web.Request) -> web.Response:
    """The ``pack_owned`` update flow. DRY-RUN unless ``confirm`` is true.

    A dry run is the default because the interesting output is the SKIP list: which of your
    edited copies this update would leave alone. Applying without seeing that first is the
    mistake the whole ``pack_owned`` rule exists to prevent.
    """
    import shutil
    import tempfile
    from pathlib import Path

    from personalclaw.packs.bundled import BundledPackError, build_bundled, get_bundled
    from personalclaw.packs.update import PackUpdateError, apply_update, plan_update

    name = request.match_info.get("name", "")
    body = await json_object_body(request)
    if get_bundled(name) is None:
        # v1 updates a pack from the version shipped in THIS build — the only archive the
        # gateway can produce on its own. A URL/file source is the export UI's later scope.
        return json_error(
            "pack_not_bundled", message=f"no bundled pack named {name!r} to update from", status=404
        )
    from personalclaw.supply_chain import TrustTier

    staging = Path(tempfile.mkdtemp(prefix="pclaw-update-"))
    confirmed = confirm_granted(body)

    def build_and_update() -> Any:
        with _PACK_WRITES:
            archive = build_bundled(name, staging / f"{name}.pclaw")
            if confirmed:
                return apply_update(name, archive, tier=TrustTier.BUILTIN)
            return plan_update(name, archive, tier=TrustTier.BUILTIN)

    try:
        plan = await asyncio.to_thread(build_and_update)
    except BundledPackError as exc:
        return json_error("pack_build_failed", message=str(exc), status=500)
    except PackUpdateError as exc:
        message = str(exc)
        return json_error(
            "pack_update_refused",
            message=message,
            status=404 if "not installed" in message else 400,
        )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return web.json_response({"ok": True, "update": plan.to_dict()})


async def api_pack_uninstall(request: web.Request) -> web.Response:
    """Uninstall a pack, never a copy you edited. DRY-RUN unless ``confirm`` is true.

    The dry run is the default for the update's reason: what matters is what STAYS — the
    components you edited, the MCP servers you set up for it, and anything deployed from it that
    has to go first (:mod:`packs.uninstall`).
    """
    from personalclaw.packs.uninstall import PackUninstallError, apply_uninstall, plan_uninstall

    name = request.match_info.get("name", "")
    body = await json_object_body(request)
    confirmed = confirm_granted(body)

    def uninstall() -> Any:
        with _PACK_WRITES:
            return apply_uninstall(name) if confirmed else plan_uninstall(name)

    try:
        plan = await asyncio.to_thread(uninstall)
    except PackUninstallError as exc:
        return json_error(exc.code, message=str(exc), status=exc.status)
    return web.json_response({"ok": True, "uninstall": plan.to_dict()})


def _connector_choices(body: dict) -> dict | None:
    """The ``connector_choices`` map, or None when the caller supplied none."""
    raw = body.get("connector_choices")
    if not isinstance(raw, dict):
        return None
    return {str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)}


def register_pack_routes(app: web.Application) -> None:
    """Mount the ledger/finish-setup routes + the pack-kind entry points."""
    app.router.add_get("/api/packs/installed", api_packs_installed)
    app.router.add_get("/api/packs/bundled", api_packs_bundled)
    # Literal-segment routes before the ``{name}`` patterns: `proposals` would otherwise be a
    # legal value for `{name}`, and relying on registration luck for that is how a route starts
    # answering for the wrong thing.
    app.router.add_get("/api/packs/proposals", api_pack_proposals)
    app.router.add_post("/api/packs/proposals/reject", api_pack_proposal_reject)
    app.router.add_post("/api/packs/bundled/{name}/install", api_pack_bundled_install)
    app.router.add_post("/api/packs/prompt-card", api_pack_prompt_card)
    app.router.add_post("/api/packs/one-link", api_pack_one_link)
    app.router.add_post("/api/packs/{name}/finish-setup", api_pack_finish_setup)
    app.router.add_post("/api/packs/{name}/roster/deploy", api_pack_roster_deploy)
    app.router.add_post("/api/packs/{name}/triggers/deploy", api_pack_triggers_deploy)
    app.router.add_post("/api/packs/{name}/bindings", api_pack_bindings)
    app.router.add_post("/api/packs/{name}/update", api_pack_update)
    app.router.add_post("/api/packs/{name}/uninstall", api_pack_uninstall)
