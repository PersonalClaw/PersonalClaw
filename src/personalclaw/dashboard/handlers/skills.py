"""Skills marketplace API handlers.

Routes:
    GET  /api/skills                             — list the skills agents get, as the copy they get
    GET  /api/skills/marketplaces                — list registered marketplaces
    GET  /api/skills/search?q=...&marketplace=.. — search a marketplace
    POST /api/skills/install                     — install a skill
    POST /api/skills/bundled/update              — use the newer version of a bundled skill
    POST /api/skills/bundled/keep                — keep the owner's copy over it
    DELETE /api/skills/:name                     — remove a local skill
"""

import asyncio
import fnmatch
import logging
import shutil
import threading
from pathlib import Path
from typing import Any

from aiohttp import web

from personalclaw.http_errors import json_error
from personalclaw.providers.failure_copy import relayed_failure_copy
from personalclaw.request_validation import json_object_body, require_string, string_field
from personalclaw.sel import sel_log_async

logger = logging.getLogger(__name__)

# Skill-file read caps (responsiveness / DoS guard for the directory browser).
SKILL_FILE_MAX_BYTES = 1_048_576  # 1 MiB per returned file
SKILL_FILES_MAX = 500  # max tree entries returned


def _sel_log(op: str, outcome: str, resources: str, request: web.Request) -> None:
    try:
        from personalclaw.sel import sel as _s

        _s().log_api_access(
            caller=request.get("user", "dashboard"),
            operation=op,
            outcome=outcome,
            source="skills",
            resources=resources,
        )
    except Exception:
        pass


def _loaded_by_agents(skill_keys: list[str]) -> dict[str, list[str]]:
    """Map each known skill key → the agent names that load it (Agent entity).

    Two sources, unioned:
      (a) ``AgentProfile.skills`` lists — the native per-agent skill list
          (config ``agents`` section), read by its one reader
          (``agents.skill_list.agent_skills``): an agent on an agent CLI, which no
          list holds, is not named. Primary, cheap, no filesystem walk.
      (b) ``resources`` ``skill://`` globs on agent JSON files (the ACP-agent
          layout) — fnmatched against each known skill key, guarding each
          agent-file read with ``is_sensitive_path``.

    Empty list for a skill means "loaded via triggers/always only" — honest, not
    an error.
    """
    out: dict[str, list[str]] = {key: [] for key in skill_keys}

    def _add(skill_key: str, agent_name: str) -> None:
        bucket = out.get(skill_key)
        if bucket is not None and agent_name not in bucket:
            bucket.append(agent_name)

    # (a) AgentProfile.skills — the native primary path, as the turns read it.
    try:
        from personalclaw.agents.skill_list import agent_skills
        from personalclaw.config import AppConfig

        cfg = AppConfig.load()
        for agent_name in cfg.agents or {}:
            for skill_key in agent_skills(agent_name, cfg).names:
                _add(skill_key, agent_name)
    except Exception:
        logger.debug("loaded_by_agents: AppConfig scan failed", exc_info=True)

    # (b) resources skill:// globs on agent JSON files (ACP-agent layout).
    try:
        import json

        from personalclaw.agent import agents_dir
        from personalclaw.security import is_sensitive_path

        if agents_dir().is_dir():
            for agent_file in sorted(agents_dir().glob("*.json")):
                if is_sensitive_path(str(agent_file)):
                    continue
                try:
                    data = json.loads(agent_file.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                agent_name = str(data.get("name") or agent_file.stem)
                resources = data.get("resources")
                if not isinstance(resources, list):
                    continue
                globs = [
                    r[len("skill://") :]
                    for r in resources
                    if isinstance(r, str) and r.startswith("skill://")
                ]
                if not globs:
                    continue
                for skill_key in skill_keys:
                    if any(fnmatch.fnmatch(skill_key, g) for g in globs):
                        _add(skill_key, agent_name)
    except Exception:
        logger.debug("loaded_by_agents: agent-resources scan failed", exc_info=True)

    return {k: sorted(v) for k, v in out.items()}


def _parse_always(skill_md: Path) -> bool:
    """Extract the 'always' field from SKILL.md frontmatter.

    Delegates to the one parser rather than re-deriving it: this copy lacked the
    loader's BOM/leading-blank tolerance, so a BOM'd skill reported
    ``always: false`` regardless of what it actually declared.
    """
    from personalclaw.skills.loader import SkillsLoader

    try:
        text = skill_md.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return False
    value = SkillsLoader._parse_frontmatter_text(text).get("always", "")
    return value.strip().lower() in ("true", "yes", "1")


def _parse_provenance(skill_md: Path) -> str:
    """Extract HOW the skill came to exist from SKILL.md frontmatter's ``source:``.

    This is deliberately NOT the listing's ``source`` field (#576). That one is derived
    from the directory the skill lives in — ``bundled`` / ``local`` / ``agent-local`` —
    and every surface that decides whether a skill is editable or deletable reads it, so
    letting frontmatter override it would make a taught skill read as a tier it is not.
    Provenance is the orthogonal fact the tier cannot carry: the auto-extractor writes
    ``source: auto``, promotion writes ``source: taught`` and the dashboard's create route
    writes ``source: dashboard``, and before this the first two were write-only — a skill the
    user explicitly taught the agent was indistinguishable from one dropped into the same
    directory by hand, on every surface.

    The returned vocabulary is CLOSED to the three values their writers actually produce.
    Frontmatter is free-form text a hand-authored skill can put anything in, and this
    value reaches the UI; passing it through would let an arbitrary string render as
    provenance. An unrecognized or absent value returns ``""`` — nothing recorded where the
    skill came from, which is what the absence of the marker has always meant.
    """
    from personalclaw.skills.ephemeral import TAUGHT_SKILL_SOURCE_VALUE
    from personalclaw.skills.loader import (
        AUTO_SKILL_SOURCE_VALUE,
        DASHBOARD_SKILL_SOURCE_VALUE,
        SkillsLoader,
    )

    try:
        text = skill_md.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""
    value = SkillsLoader._parse_frontmatter_text(text).get("source", "").strip().lower()
    known = (AUTO_SKILL_SOURCE_VALUE, TAUGHT_SKILL_SOURCE_VALUE, DASHBOARD_SKILL_SOURCE_VALUE)
    return value if value in known else ""


def _synthesis_producer(key: str, provenance: str) -> dict[str, str] | None:
    """Feedback-Signal producer meta for a SYNTHESIZED skill, or None (#1783).

    ``skills.surfacing.surface_skills`` withholds a matched skill whose identity
    ``("skill_synthesis", <key>)`` is in :func:`feedback.suppressed_producers` — the one
    membership in :data:`feedback.ENFORCED_SUPPRESSION_KINDS` that has a real surfacing
    gate behind it. Nothing ever stamped that identity onto a surface a user could thumb,
    so the pair could never enter the withholding set and a persistently-wrong synthesized
    skill kept surfacing forever. This is the missing writer's provenance half; the
    ``synthesized_skill`` thumbs in the skill inspector are the verdict half.

    ``auto`` ONLY, deliberately. ``taught`` shares the machinery but not the attribution:
    the user reviewed that draft and promoted it themselves, so a 👎 on it is a verdict on
    their own curation, not on the synthesizer — folding the two together would retire the
    extractor over skills it never chose. ``key`` is the loader-relative name
    (``auto/<slug>``), which is exactly what ``surface_skills`` matches on; the agent-local
    tier below is keyed ``<agent>/<name>`` for the listing, so it does NOT get a stamp —
    that string is not the identity the gate sees.
    """
    from personalclaw.skills.loader import AUTO_SKILL_SOURCE_VALUE

    if provenance != AUTO_SKILL_SOURCE_VALUE:
        return None
    return {"producer_kind": "skill_synthesis", "producer_id": key}


def _integrity_and_offer(
    folder: Path, name: str, offers: Any | None
) -> tuple[str, dict[str, str] | None, str]:
    """A library copy's integrity, the newer version that comes with PersonalClaw offered over it
    (``{"digest"}``, or ``None``), and its record's source (``""`` for none or a damaged one)."""
    from personalclaw.skills.marketplace import (
        DamagedInstallRecord,
        install_record,
        verify_skill_integrity,
    )

    rep = verify_skill_integrity(folder)
    try:
        record = install_record(folder)
    except DamagedInstallRecord:
        record = None
    source = record.source if record is not None else ""
    digest = offers(name, current=rep.digest) if offers is not None else None
    return rep.state, ({"digest": digest} if digest else None), source


async def api_skills_list(request: web.Request) -> web.Response:
    """GET /api/skills — every skill agents get, each row the copy they get.

    The rows follow ``SkillsLoader``'s own order, the one rule for which copy of a skill wins:
    the library in the home (``source`` ``local``, or ``bundled`` for a skill that comes with
    PersonalClaw), then the folder other AI tools share once the owner allows it (``shared``);
    a name in both is the library's. Each agent's own copies follow as ``agent-local`` rows. The
    package's own copy of a bundled skill is never a row: no agent reads it, and each start
    copies it into the library (``skills.shipped``), where agents read it and the owner edits it.

    ``integrity`` is the copy's files against its install record (``verify_skill_integrity``):
    ``intact``, ``edited`` (changed since it was installed: the owner's edit, never called
    tampering), ``tampered`` (its record is there and cannot be read) or ``unverified`` (no
    record).

    ``bundled_update`` is, for a bundled skill whose copy the owner changed, the newer version
    that comes with PersonalClaw: ``{"digest"}``, what ``POST /api/skills/bundled/update`` takes
    to install it, and ``null`` on every other row. Her copy is kept; taking the version or
    keeping hers (``POST /api/skills/bundled/keep``) is hers to do.

    Each also carries ``provenance`` — ``auto`` (extracted), ``taught`` (promoted from a
    session draft), ``dashboard`` (created with New skill), or ``""`` (nothing recorded) —
    read from the file's own frontmatter and kept separate from the tier in ``source``; see
    ``_parse_provenance``.

    An ``auto`` skill additionally carries ``feedback_producer`` (see
    :func:`_synthesis_producer`) so the inspector's ``synthesized_skill`` thumbs attribute a
    verdict to the synthesizer with no lookup — the identity Feedback-Signal's one enforced
    suppression gate keys on.

    Off the event loop: each row hashes its skill's files."""
    return web.json_response(await asyncio.to_thread(_skill_rows))


def _skill_rows() -> list[dict[str, Any]]:
    """The rows of ``GET /api/skills`` (:func:`api_skills_list`)."""
    from personalclaw.skills import shipped
    from personalclaw.skills.loader import SkillsLoader, skills_dir
    from personalclaw.skills.marketplace import _parse_description

    library = skills_dir()
    offers = shipped.Offers(library)
    skills: list[dict[str, Any]] = []
    # 🔴 THE LOADER'S OWN ORDER AND ENUMERATION (`list_skills`), shared rather than re-derived. The
    # listing walked its own folders, sorted by path, and listed the package's copy of each bundled
    # skill: a row described whichever copy's folder sorted first while agents loaded another,
    # and a NAMESPACE directory (`auto/`) was once skipped whole by a one-level walk (#302). The
    # loader and the listing must agree about what a skill is and which copy is it.
    for listed in SkillsLoader(install_builtins=False).list_skills():
        name = listed["key"]
        skill_md = Path(listed["path"])
        in_library = library in skill_md.parents
        integrity, update, recorded = _integrity_and_offer(
            skill_md.parent, name, offers if in_library else None
        )
        bundled = in_library and offers.ships(name) and recorded in ("", shipped.SOURCE)
        provenance = _parse_provenance(skill_md)
        row: dict[str, Any] = {
            "key": name,
            "name": name,
            "description": _parse_description(skill_md),
            "always": _parse_always(skill_md),
            "path": str(skill_md),
            "source": "bundled" if bundled else ("local" if in_library else "shared"),
            "provenance": provenance,
            "type": "bundled" if bundled else ("installed" if in_library else "read-only"),
            "integrity": integrity,
            "bundled_update": update,
        }
        producer = _synthesis_producer(name, provenance)
        if producer is not None:
            row["feedback_producer"] = producer
        skills.append(row)
    # Annotate which agents load each skill (PersonalClaw Agent entity).
    by_agent = _loaded_by_agents([s["key"] for s in skills])
    for s in skills:
        s["loaded_by_agents"] = by_agent.get(s["key"], [])

    # Agent-local tier: each configured agent may carry
    # its own skills under ~/.personalclaw/agents/<slug>/skills/ that override
    # global for that agent only. They're per-agent (a slug can repeat across
    # agents), so they're listed separately with source="agent-local" + the owner,
    # NOT merged into the global-dedup set above.
    try:
        from personalclaw.agents.defaults import DEFAULT_NATIVE_AGENT_NAME
        from personalclaw.config.loader import AppConfig
        from personalclaw.skills.loader import agent_skills_dir, iter_skill_files

        # The default agent's runtime name (what build_message passes) is the
        # canonical DEFAULT_NATIVE_AGENT_NAME, not its config key ('default'), so
        # include it explicitly alongside the configured agents — the listing must
        # match the dir the injection path actually resolves.
        agent_names = [DEFAULT_NATIVE_AGENT_NAME, *AppConfig.load().agents.keys()]
        seen_agent_dirs: set[str] = set()
        for ag_name in agent_names:
            if not ag_name:
                continue
            adir = agent_skills_dir(ag_name)
            if str(adir) in seen_agent_dirs:
                continue  # dedup: distinct names may normalize to one slug
            seen_agent_dirs.add(str(adir))
            if not adir.is_dir():
                continue
            # Recursive, via the loader's own enumeration — the agent-local tier is the same
            # directory shape as the global one, so a one-level walk hid a nested agent-local
            # skill exactly the way it hid `auto/*` above (#302's fourth site).
            for skill_name, skill_md in iter_skill_files(adir):
                integrity, _, _ = _integrity_and_offer(skill_md.parent, skill_name, None)
                skills.append(
                    {
                        "key": f"{ag_name}/{skill_name}",
                        "name": skill_name,
                        "description": _parse_description(skill_md),
                        "always": _parse_always(skill_md),
                        "path": str(skill_md),
                        "source": "agent-local",
                        "provenance": _parse_provenance(skill_md),
                        "type": "agent-local",
                        "integrity": integrity,
                        "bundled_update": None,
                        "agent": ag_name,
                        "loaded_by_agents": [ag_name],
                    }
                )
    except Exception:
        logger.debug("agent-local skill listing failed", exc_info=True)
    return skills


async def api_skills_marketplaces(request: web.Request) -> web.Response:
    """GET /api/skills/marketplaces — list registered skill marketplaces."""
    from personalclaw.skills.marketplace import get_default_skills_registry

    return web.json_response(get_default_skills_registry().info())


def _mark_installed(entries: "list") -> "list":
    """Stamp ``SkillEntry.installed`` from the user's own skills dir, in place.

    ONE reader of installed-ness for BOTH branches of the search endpoint. The scoped
    branch used to report ``installed: false`` for the very row the unscoped branch
    dropped as installed — the same skill, two answers — and the frontend cannot annotate
    a row the server never labelled. Matched on ``id`` OR ``name`` because a marketplace
    keyed on the bare directory name (``native``) and one keyed on ``owner/repo/skill``
    both have to line up against ``SkillsLoader.list_skills()``'s ``key``.
    """
    from personalclaw.skills.loader import SkillsLoader

    installed_names = {s["key"] for s in SkillsLoader(install_builtins=False).list_skills()}
    for entry in entries:
        entry.installed = entry.id in installed_names or entry.name in installed_names
    return entries


async def api_skills_search(request: web.Request) -> web.Response:
    """GET /api/skills/search — search across all registered skill providers.

    Fans out the query to every registered marketplace and merges results.
    An optional ``marketplace`` param restricts to a single provider.

    ``counts`` carries the per-source matched count computed BEFORE the global cap, so
    the store's source filter can show how many of a large catalog's skills match even
    when the merged, capped result list only shows the top few.

    Every refusal is the shared error envelope: a missing ``q`` or an unusable ``limit``
    (``bad_request``), a catalogue that is not set up (``skills_marketplace_not_found``) and a
    scoped search whose one catalogue could not answer (``skills_search_failed``).
    """
    query = request.rel_url.query.get("q", "").strip()
    if not query:
        return json_error(
            "bad_request", message="Say what to search for: `q` is required.", status=400
        )
    marketplace_name = request.rel_url.query.get("marketplace", "")
    try:
        limit = int(request.rel_url.query.get("limit", "20"))
    except ValueError:
        limit = 0
    if limit < 1:
        return json_error(
            "bad_request", message="`limit` is a whole number of 1 or more.", status=400
        )
    limit = min(limit, 200)

    from personalclaw.skills.marketplace import get_default_skills_registry

    registry = get_default_skills_registry()

    if marketplace_name:
        try:
            mp = registry.get(marketplace_name)
        except KeyError:
            return json_error(
                "skills_marketplace_not_found",
                message=f"No skill catalogue named {marketplace_name!r} is set up here.",
                status=404,
            )
        try:
            results = _mark_installed(mp.search(query, limit=limit))
            return web.json_response(
                {
                    "results": [r.to_dict() for r in results],
                    "counts": {marketplace_name: len(results)},
                    # A named marketplace resolved, so this branch is never the
                    # "nothing to install from" case. Reported so both branches of this
                    # endpoint answer the same shape.
                    "installable_sources": 1,
                    # And never a partial one: this search either answered or is the 500 below.
                    "unreachable": [],
                }
            )
        except Exception as exc:
            logger.warning("skills search failed for %s: %s", marketplace_name, exc)
            return json_error(
                "skills_search_failed",
                message=f"Couldn't search {marketplace_name}. {relayed_failure_copy(exc)}",
                status=500,
            )

    results, counts, unreachable = search_marketplaces_counted(query, limit=limit)
    # 🔴 `installable_sources` is what tells zero MATCHES apart from nothing to install FROM.
    #
    # Two sources register at import (`skills/native.py`): `native` mirrors the bundled
    # catalogue and `installed` mirrors the user's own skills. Both report
    # `marketplace_type == "native"`, and neither is somewhere to install FROM — the fan-out
    # skips `installed` outright and reports every `native` hit as `installed: true`, because
    # a stock install has already copied that whole bundle into the user's skills dir. So a
    # fresh install can MATCH plenty and still have nothing to install from, and
    # `{"results": [], "counts": {}}` was byte-identical to a query that genuinely matched
    # nothing (issue 1780). The user searched, got silence, and the panel blamed the query.
    #
    # Counting non-native sources rather than all of them is the whole point: `len(info())` is
    # 2 on a fresh install and would have made this field say "configured" about two mirrors of
    # what the user already has. The type is what the interface already declares, so this reads
    # a property rather than hardcoding the two names.
    catalogues = [m for m in registry.info() if m.get("type") != "native"]
    return web.json_response(
        {
            "results": [r.to_dict() for r in results],
            "counts": counts,
            "installable_sources": len(catalogues),
            # The catalogues that could not be searched, each with why. Their skills are missing
            # from `results`, and without this a search none of them answered read as "no results".
            "unreachable": unreachable,
        }
    )


def search_marketplaces_counted(
    query: str, limit: int = 20
) -> "tuple[list, dict[str, int], list[dict[str, str]]]":
    """Fan a query out to every registered marketplace and return
    ``(results, per_source_counts, unreachable)``.

    The counts are taken BEFORE the merged list is capped at *limit*, so a source that
    matched 40 skills reports 40 even though only its top rows survive the cap.
    Never raises — a failing marketplace (an unreachable catalog) is logged and skipped,
    so one bad source cannot empty the store — and it is NAMED in ``unreachable``
    (``[{"source", "reason"}]``, the reason in the same words a search of that one source
    answers with): a catalogue that could not be searched is not one that matched nothing.

    🔴 Already-installed hits are ANNOTATED (``SkillEntry.installed``), never withheld.
    Dropping them read as "no results" for every query a stock install can make (#301):
    the gateway copies the whole bundled tree into the user's skills dir at startup
    (``skills/shipped.py:sync``) and the ``native`` marketplace is
    registered against that same bundled dir, so ``native``'s ids were ALWAYS a subset of
    the installed set and the filter emptied the catalogue structurally rather than
    occasionally. It also inverted this endpoint's documented contract — an unscoped
    search returned strictly LESS than the same search scoped to one marketplace. The
    ``installed`` source itself is still skipped, which is a different fact: it mirrors the
    user's own skills dir, so including it would list every skill twice.
    """
    from personalclaw.skills.marketplace import get_default_skills_registry

    registry = get_default_skills_registry()

    results = []
    unreachable: list[dict[str, str]] = []
    for name in registry.list():
        if name == "installed":
            continue
        try:
            mp = registry.get(name)
            results.extend(mp.search(query, limit=limit))
        except Exception as exc:
            logger.warning("skills search failed for %s: %s", name, exc)
            unreachable.append({"source": name, "reason": relayed_failure_copy(exc)})
    _mark_installed(results)

    counts: dict[str, int] = {}
    for r in results:
        counts[r.source] = counts.get(r.source, 0) + 1
    results.sort(key=lambda r: r.installs, reverse=True)
    return results[:limit], counts, unreachable


async def api_skills_marketplace_detail(request: web.Request) -> web.Response:
    """GET /api/skills/marketplace/detail?id=...&marketplace=...

    Fetch the full marketplace skill detail — SKILL.md content, parsed
    frontmatter, audit status, and any other metadata the marketplace exposes.
    Used by the dashboard to render a rich preview before install.
    """
    skill_id = request.rel_url.query.get("id", "").strip()
    if not skill_id:
        return web.json_response({"error": "id parameter required"}, status=400)
    marketplace_name = request.rel_url.query.get("marketplace", "skills.sh").strip()

    from personalclaw.skills.marketplace import (
        SkillNotFoundError,
        get_default_skills_registry,
    )

    try:
        mp = get_default_skills_registry().get(marketplace_name)
    except KeyError:
        return web.json_response(
            {"error": f"Marketplace '{marketplace_name}' not registered"}, status=404
        )

    try:
        detail = mp.fetch(skill_id)
    except SkillNotFoundError as exc:
        return json_error("not_found", message=str(exc), status=404)
    except Exception as exc:
        logger.warning("skills detail fetch failed for %s/%s: %s", marketplace_name, skill_id, exc)
        return web.json_response({"error": relayed_failure_copy(exc)}, status=500)

    skill_md = detail.skill_md() or ""
    # Parse the SKILL.md frontmatter so the dashboard can render structured fields
    # (name, description, triggers, tags, version, author, license). Both halves
    # delegate to the one parser — a marketplace preview must show the same
    # metadata the loader will read once installed, or the consent surface lies.
    from personalclaw.skills.loader import SkillsLoader

    frontmatter: dict[str, Any] = dict(SkillsLoader._parse_frontmatter_text(skill_md))
    body = SkillsLoader.strip_frontmatter(skill_md) if frontmatter else skill_md

    # JSON-safe file view: paths + a binary marker only. Raw ``data`` bytes from a binary
    # entry aren't JSON-serializable, and the preview UI only needs the tree — file
    # contents are fetched on demand via the per-file browser endpoint.
    file_view = [{"path": f.get("path", ""), "binary": "data" in f} for f in detail.files]
    return web.json_response(
        {
            "id": detail.id,
            "name": detail.name,
            "audit_status": detail.audit_status,
            "files": file_view,
            "frontmatter": frontmatter,
            "body": body,
            "marketplace": marketplace_name,
        }
    )


def _safe_skill_name(name: str) -> bool:
    """Reject path-traversal / absolute skill keys."""
    return bool(name) and ".." not in name and "\\" not in name and not name.startswith("/")


def _row_loader(request: web.Request) -> Any:
    """The loader a Skills page row's routes resolve through: the agent's (``?agent=``) for the
    row of an agent's own skill, so it reaches that agent's copy; the library's otherwise."""
    from personalclaw.skills.loader import SkillsLoader

    agent = request.rel_url.query.get("agent", "").strip()
    return SkillsLoader(install_builtins=False, agent=agent or None)


def _skill_folder(request: web.Request, name: str) -> Path | None:
    """The folder of the copy of ``name`` the row describes, by the loader's own order (the one
    the list follows), or None."""
    skill_md = _row_loader(request).skill_file(name)
    return skill_md.parent if skill_md is not None else None


async def api_skill_files(request: web.Request) -> web.Response:
    """GET /api/skills/{name}/files[?path=<rel>][&agent=<agent>] — provider-backed file browser.

    No ``path``: return the skill's file tree ``{name, files: [{path, size}]}``
    (contents omitted). With ``path``: return that one file ``{name, path,
    content}``. The files are those of the copy the row describes (:func:`_skill_folder`): the
    agent's own with ``agent``, the copy agents get otherwise. Reads go through the Skills entity
    provider's ``fetch()``, which only ever enumerates under that one folder — that single-root
    read is the containment boundary. ``is_sensitive_path`` + size/entry caps are the
    defense-in-depth backstop. Every access (incl. rejections) is SEL-audited.
    """
    from personalclaw.security import is_sensitive_path
    from personalclaw.skills.marketplace import LOCK_FILENAME
    from personalclaw.skills.native import NativeSkillsMarketplace

    name = request.match_info["name"]
    rel = request.rel_url.query.get("path", "").strip()

    if not _safe_skill_name(name) or (rel and (".." in rel or rel.startswith("/") or "\\" in rel)):
        await sel_log_async(_sel_log, "skills.files", "denied", f"unsafe:{name}:{rel}", request)
        return web.json_response({"error": "invalid skill or path"}, status=400)

    skill_dir = _skill_folder(request, name)
    if skill_dir is None:
        await sel_log_async(_sel_log, "skills.files", "denied", f"notfound:{name}", request)
        return web.json_response({"error": f"Skill '{name}' not found"}, status=404)

    try:
        detail = NativeSkillsMarketplace(root=skill_dir.parent).fetch(skill_dir.name)
    except Exception:
        await sel_log_async(_sel_log, "skills.files", "denied", f"fetch-failed:{name}", request)
        return web.json_response({"error": f"Skill '{name}' not found"}, status=404)

    def _is_sensitive(entry_path: str) -> bool:
        return is_sensitive_path(str(skill_dir / entry_path))

    if not rel:
        # Tree view — paths + sizes, sensitive entries dropped, capped. The install record is not
        # one of the skill's files (it describes them, and Integrity reads it), so it is not listed.
        files: list[dict[str, Any]] = []
        for f in detail.files:
            p = f.get("path", "")
            if not p or p == LOCK_FILENAME or _is_sensitive(p):
                continue
            files.append({"path": p, "size": len(f.get("contents", "").encode("utf-8"))})
            if len(files) >= SKILL_FILES_MAX:
                break
        await sel_log_async(_sel_log, "skills.files", "ok", f"tree:{name}:{len(files)}", request)
        return web.json_response({"name": name, "files": files})

    # Single-file view.
    match = next((f for f in detail.files if f.get("path") == rel), None)
    if match is None:
        await sel_log_async(
            _sel_log, "skills.files", "denied", f"file-notfound:{name}:{rel}", request
        )
        return web.json_response({"error": f"File '{rel}' not found"}, status=404)
    if _is_sensitive(rel):
        await sel_log_async(_sel_log, "skills.files", "denied", f"sensitive:{name}:{rel}", request)
        return web.json_response({"error": "access denied"}, status=403)
    content = match.get("contents", "")
    if len(content.encode("utf-8")) > SKILL_FILE_MAX_BYTES:
        await sel_log_async(_sel_log, "skills.files", "denied", f"too-large:{name}:{rel}", request)
        return web.json_response({"error": "file too large"}, status=413)
    await sel_log_async(_sel_log, "skills.files", "ok", f"file:{name}:{rel}", request)
    return web.json_response({"name": name, "path": rel, "content": content})


#: One skill install at a time. An install fetches and scans the whole skill on a worker thread,
#: off the event loop, where it would hold every other request for as long; this keeps two
#: installs from interleaving, as they never did on the loop.
_INSTALLS = threading.Lock()


async def api_skills_install(request: web.Request) -> web.Response:
    """POST /api/skills/install — install a skill from a marketplace into the home.

    Body: ``{id: "<skill-id>", marketplace: "skills.sh", force?: bool}``. A skill always lands
    in ``<home>/skills``: there is no target, so no caller can have it written anywhere else.
    """
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    skill_id = str(body.get("id", "")).strip()
    if not skill_id:
        return web.json_response({"error": "id is required"}, status=400)
    marketplace_name = str(body.get("marketplace", "skills.sh"))
    from personalclaw.skills.loader import skills_dir

    target = skills_dir()
    # Explicit override for an overridable WARNING verdict — a calculated risk the user
    # takes. A DANGEROUS verdict is NEVER overridable, force or not (the security floor).
    force = bool(body.get("force", False))

    from personalclaw.skills.marketplace import (
        SkillInstallRefused,
        SkillNotFoundError,
        get_default_skills_registry,
    )

    registry = get_default_skills_registry()
    try:
        registry.get(marketplace_name)
    except KeyError:
        return web.json_response(
            {"error": f"Marketplace '{marketplace_name}' not registered"}, status=404
        )

    def install() -> Any:
        with _INSTALLS:
            return registry.install_guarded(marketplace_name, skill_id, target, force=force)

    try:
        result = await asyncio.to_thread(install)
        await sel_log_async(
            _sel_log, "skills.install", "ok", f"{marketplace_name}/{skill_id}", request
        )
        return web.json_response(
            {"ok": True, "path": str(result.path), "scan": result.report.to_dict()},
            status=201,
        )
    except SkillNotFoundError as exc:
        await sel_log_async(
            _sel_log, "skills.install", "denied", f"notfound:{marketplace_name}/{skill_id}", request
        )
        return json_error("not_found", message=str(exc), status=404)
    except SkillInstallRefused as exc:
        # 409 = a WARNING the user can re-attempt with force=true; 403 = a DANGEROUS
        # verdict that no force overrides. The findings power the "N warnings" UX.
        status = 403 if exc.dangerous else 409
        return web.json_response(
            {
                "error": str(exc),
                "verdict": exc.report.verdict.value,
                "tier": exc.report.tier.value,
                "overridable": not exc.dangerous,
                "scan": exc.report.to_dict(),
            },
            status=status,
        )
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except Exception as exc:
        logger.warning("skills install failed: %s", exc)
        return web.json_response({"error": relayed_failure_copy(exc)}, status=500)


async def api_skills_delete(request: web.Request) -> web.Response:
    """DELETE /api/skills/:name[?agent=<agent>] — remove a skill the home holds.

    With ``agent``: that agent's own copy, and only it (the library's skill of the same name is
    another skill). Without: the copy agents get (the loader's order, which the list follows),
    when it is in the home's library. A skill that lives anywhere else (the folder AI tools
    share) is not PersonalClaw's to delete: 409, and the folder is left exactly as it is. A
    folder that holds skills but is not one (``auto/``) is not a skill, and is not found."""
    name = request.match_info["name"]
    # Reject path-traversal before any rmtree — ``name`` is a single URL segment
    # but ``..`` alone still resolves to a skill dir's parent.
    if not _safe_skill_name(name):
        await sel_log_async(_sel_log, "skills.delete", "denied", f"unsafe:{name}", request)
        return web.json_response({"error": "invalid skill name"}, status=400)
    from personalclaw.skills.loader import agent_skills_dir, skills_dir

    agent = request.rel_url.query.get("agent", "").strip()
    home = agent_skills_dir(agent) if agent else skills_dir()
    if agent:
        own = home / name
        folder = own if (own / "SKILL.md").is_file() else None
    else:
        folder = _skill_folder(request, name)
    if folder is not None and home in folder.parents:
        shutil.rmtree(folder)
        await sel_log_async(
            _sel_log, "skills.delete", "ok", f"{agent}:{name}" if agent else name, request
        )
        return web.json_response({"ok": True, "removed": str(folder)})
    if folder is not None:
        await sel_log_async(_sel_log, "skills.delete", "denied", f"outside-home:{name}", request)
        return web.json_response(
            {
                "error": (
                    f"Skill '{name}' is in {folder.parent}, outside PersonalClaw's home, so "
                    "PersonalClaw does not delete it. Remove it there if you no longer want it."
                )
            },
            status=409,
        )
    return web.json_response({"error": f"Skill '{name}' not found"}, status=404)


async def api_skill_verify(request: web.Request) -> web.Response:
    """POST /api/skills/:name/verify[?agent=<agent>] — compare one skill with its install record.

    The copy the row describes (:func:`_skill_folder`), its files hashed against the install
    record (``.pclaw-lock.json``) and the difference named (``mutated``/``missing``/``added``):
    ``integrity`` is ``intact``, ``edited`` (the owner's edit, never called tampering),
    ``tampered`` (a damaged record) or ``unverified`` (no record)."""
    name = request.match_info["name"]
    if not _safe_skill_name(name):
        await sel_log_async(_sel_log, "skills.verify", "denied", f"unsafe:{name}", request)
        return web.json_response({"error": "invalid skill name"}, status=400)

    folder = _skill_folder(request, name)
    if folder is None:
        await sel_log_async(_sel_log, "skills.verify", "denied", f"notfound:{name}", request)
        return web.json_response({"error": f"Skill '{name}' not found"}, status=404)

    from personalclaw.skills.marketplace import TAMPERED, verify_skill_integrity

    rep = await asyncio.to_thread(verify_skill_integrity, folder)
    await sel_log_async(
        _sel_log,
        "skills.verify",
        "tampered" if rep.state == TAMPERED else "ok",
        f"{name}:{rep.state}",
        request,
    )
    return web.json_response(
        {
            "name": name,
            "integrity": rep.state,
            "ok": rep.ok,
            "unlocked": rep.unlocked,
            "mutated": rep.mutated,
            "missing": rep.missing,
            "added": rep.added,
            "summary": rep.summary(),
        }
    )


async def api_skill_bundled_update(request: web.Request) -> web.Response:
    """POST /api/skills/bundled/update — use a bundled skill's newer version over the owner's copy.

    The version of a skill that comes with PersonalClaw, in place of the owner's copy of it. Body
    ``{name, digest}``: ``digest`` is the version she was offered (the list's
    ``bundled_update.digest``), so what is installed is the version she saw offered, exactly, and
    her copy is replaced by it. 404 ``not_found``: PersonalClaw ships no skill of that name.
    409 ``skill_bundled_version_changed``: the version that ships now is another (PersonalClaw was
    updated since the offer was read), and nothing changed. 500 ``skill_bundled_update_failed``:
    it could not be installed, and her copy is as it was."""
    from personalclaw.skills import shipped
    from personalclaw.skills.loader import skills_dir

    body = await json_object_body(request)
    name = require_string(body, "name")
    digest = require_string(body, "digest")
    try:
        await asyncio.to_thread(shipped.use_shipped, skills_dir(), name, digest)
    except shipped.NotShipped:
        return json_error(
            "not_found", message=f"No skill named {name!r} comes with PersonalClaw.", status=404
        )
    except shipped.VersionChanged:
        return json_error("skill_bundled_version_changed", status=409)
    except shipped.NotInstalled:
        await sel_log_async(_sel_log, "skills.bundled_update", "error", name, request)
        return json_error("skill_bundled_update_failed", status=500)
    await sel_log_async(_sel_log, "skills.bundled_update", "ok", name, request)
    return web.json_response({"ok": True, "name": name})


async def api_skill_bundled_keep(request: web.Request) -> web.Response:
    """POST /api/skills/bundled/keep — keep the owner's copy over a bundled skill's newer version.

    The owner's copy of a skill that comes with PersonalClaw, over the version offered. Body
    ``{name, digest}``, the version offered: it is not offered again, and a later version
    is. Her copy is not touched. 404 ``not_found`` and 409 ``skill_bundled_version_changed`` as
    for ``…/update``, recording nothing."""
    from personalclaw.skills import shipped

    body = await json_object_body(request)
    name = require_string(body, "name")
    digest = require_string(body, "digest")
    try:
        await asyncio.to_thread(shipped.keep_own, name, digest)
    except shipped.NotShipped:
        return json_error(
            "not_found", message=f"No skill named {name!r} comes with PersonalClaw.", status=404
        )
    except shipped.VersionChanged:
        return json_error("skill_bundled_version_changed", status=409)
    await sel_log_async(_sel_log, "skills.bundled_keep", "declined", name, request)
    return web.json_response({"ok": True, "name": name})


async def api_skill_overlay_revert(request: web.Request) -> web.Response:
    """POST /api/skills/overlay/revert — revert accepted refinements of a skill.

    Body: ``{name: "<skill name>", refinement?: "<id>"}`` (the name may carry a namespace slash,
    e.g. ``auto/release-flow``, which is why it rides the body rather than a URL segment). With
    ``refinement``, an id from the skill's read (``GET /api/skills/{name}``), that one refinement
    is reverted and 404 ``not_found`` answers an id that is no longer applied; without it, every
    one. Answers how many were reverted and the refinements still applied. The skill then loads
    without what was reverted: a copy an earlier save wrote into its ``SKILL.md`` is taken out of
    the file first, and nothing else of the skill changes, so a marketplace skill whose file was
    never doubled stays verifiable across the round trip."""
    try:
        body: dict[str, Any] = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    name = require_string(body, "name")
    refinement = string_field(body, "refinement")

    from personalclaw.skills import overlays

    from ._shared import _get_skills

    removed = _get_skills(request.app["state"]).revert_refinements(name, refinement)
    await sel_log_async(
        _sel_log, "skills.overlay_revert", "ok" if removed else "noop", name, request
    )
    if refinement and not removed:
        return json_error(
            "not_found",
            message=(
                f"No refinement {refinement!r} is applied to the skill {name!r}: it was reverted "
                "already, or the skill's refinements changed since they were read."
            ),
            status=404,
        )
    return web.json_response(
        {
            "ok": True,
            "name": name,
            "reverted": removed,
            "refinements": [a.to_dict() for a in overlays.applied(name)],
        }
    )


# ── Ephemeral session skills ─────────────────────────────────────────────────


async def api_ephemeral_skills_list(request: web.Request) -> web.Response:
    """GET /api/skills/ephemeral/{session} — the session-live drafts awaiting a
    promote/forget decision (drives the end-of-session modal)."""
    from personalclaw.dashboard.handlers.sessions import _session_exists
    from personalclaw.skills import ephemeral

    session = request.match_info.get("session", "")
    if not _session_exists(request.app["state"], session):
        return json_error("session_not_found", status=404)
    drafts = [
        {"slug": d.slug, "title": d.title, "body": d.body, "created_at": d.created_at}
        for d in ephemeral.list_drafts(session)
    ]
    return web.json_response({"drafts": drafts})


async def api_ephemeral_skill_promote(request: web.Request) -> web.Response:
    """POST /api/skills/ephemeral/{session}/promote — promote ONE draft to a tier.

    Body: {slug, scope: "agent"|"global", agent?, title?, body?}. Edits (title/body)
    override the draft. Refuses the bundled/read-only tier. Clears the draft on success."""
    from personalclaw.skills import ephemeral

    session = request.match_info.get("session", "")
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "body must be an object"}, status=400)
    slug = str(body.get("slug", "")).strip()
    scope = str(body.get("scope", "")).strip()
    if not slug or scope not in ("agent", "global"):
        return web.json_response({"error": "slug + scope('agent'|'global') required"}, status=400)
    try:
        name = ephemeral.promote(
            session,
            slug,
            scope,
            agent=(str(body.get("agent", "")).strip() or None),
            title=(string_field(body, "title") or None),
            body=(str(body["body"]) if body.get("body") else None),
        )
    except ephemeral.PromotionError as exc:
        await sel_log_async(
            _sel_log, "skills.ephemeral_promote", "rejected", f"{slug}:{exc}", request
        )
        return web.json_response({"error": str(exc)}, status=409)
    await sel_log_async(_sel_log, "skills.ephemeral_promote", "ok", f"{scope}:{name}", request)
    return web.json_response({"ok": True, "name": name, "scope": scope})


async def api_ephemeral_skill_discard(request: web.Request) -> web.Response:
    """DELETE /api/skills/ephemeral/{session}/{slug} — forget one draft, or
    (slug='*') clear the whole session's drafts (the modal's 'forget all')."""
    from personalclaw.skills import ephemeral

    session = request.match_info.get("session", "")
    slug = request.match_info.get("slug", "")
    if slug == "*":
        n = ephemeral.clear_session(session)
        return web.json_response({"ok": True, "cleared": n})
    # A missing draft is the sibling api_skills_delete's condition and gets its
    # shape: 404, not 200 {ok:false} — no UI caller read the flag, so a stale
    # slug reported "Forgotten" for a request that changed nothing (#636).
    if not ephemeral.discard(session, slug):
        return web.json_response({"error": f"draft '{slug}' not found"}, status=404)
    return web.json_response({"ok": True})


# ── Skill proposals inbox ────────────────────────────────────────────────────


def _last_review_for(request: web.Request, review: dict | None) -> dict | None:
    """The last ladder pass as the caller of *request* reads it: whole for you; for an app, without
    the chat it reviewed and what it said about it unless the app started that chat
    (:func:`_reads_proposal`), so the marker names no chat of yours."""
    if review is None or _reads_proposal(request, str(review.get("session_key") or "")):
        return review
    return {**review, "session_key": "", "detail": ""}


def _reads_proposal(request: web.Request, session_key: str) -> bool:
    """Whether the caller of *request* reads a skill proposal filed from *session_key*: you read
    every one, and an app only one from a conversation it started, the rule the Learning
    proposals follow (``handlers.learning._reads``) and the draft skills already did."""
    from ._shared import caller_reads_filed_from

    return caller_reads_filed_from(request, session_key)


async def api_skill_proposals_list(request: web.Request) -> web.Response:
    """GET /api/skills/proposals — the pending autonomous-synthesis proposals
    awaiting human review (propose-only; nothing here is installed).

    ``lastReview`` carries the most recent skill-ladder pass (``null`` when none has
    ever run). It is here rather than on a route of its own because it is the answer
    to a question this route's own payload otherwise cannot answer: an empty
    ``proposals`` list with a ``lastReview`` is a working ladder that found nothing,
    and an empty list with ``lastReview: null`` is a ladder that never fired.

    An app is served only the proposals from a conversation it started, and each row's words are
    masked (``SkillProposal.summary``).
    """
    from personalclaw.skills import proposals

    # One existence probe for every row: each card says, as of this read, whether its skill is
    # installed.
    resolves = proposals._live_resolver()
    return web.json_response(
        {
            "proposals": [
                p.summary(resolves=resolves)
                for p in proposals.list_pending()
                if _reads_proposal(request, p.session_key)
            ],
            "lastReview": _last_review_for(request, proposals.last_review()),
        }
    )


async def api_skill_proposal_detail(request: web.Request) -> web.Response:
    """GET /api/skills/proposals/{id} — full proposal incl. procedure + fenced source.

    For a ``kind="refine"`` proposal the payload also carries ``diff`` (a unified diff) and
    ``version`` (the refinement version accepting it would create). Both are DERIVED here,
    per-request, from the skill's current body — never stored on the proposal. A diff frozen
    at enqueue time would go stale the moment anything else refined the same skill, and an
    approval surface showing a stale diff asks the user to approve a change they were not
    shown. Empty ``diff`` is meaningful: the target no longer resolves, or the refinement
    would change nothing.

    Its words are masked for display (``SkillProposal.shown``), and an app reads only a proposal
    from a conversation it started.
    """
    from personalclaw.security import redact_for_display
    from personalclaw.skills import proposals, refine

    prop = proposals.get(request.match_info.get("id", ""))
    # Another chat's proposal is no proposal to an app: the answer an id never filed gets.
    if prop is None or not _reads_proposal(request, prop.session_key):
        return json_error("skill_proposal_gone", status=404)
    payload = prop.shown()
    # Where its Accept lands, as of this read: the skill it refines, or "" when accepting adds a
    # new one (its skill removed since).
    payload["accept_target"] = proposals.accept_target(prop)
    payload["target_resolves"] = bool(payload["accept_target"])
    if prop.kind == "refine" and prop.refine_target:
        from personalclaw.skills import overlays

        # Built from the proposal as filed, so its description is in it as written: masked like
        # every other field here (the skill's own page shows its lines whole).
        payload["diff"] = redact_for_display(refine.proposal_diff(prop))
        payload["version"] = overlays.next_version(prop.refine_target)
    return web.json_response(payload)


async def api_skill_proposal_accept(request: web.Request) -> web.Response:
    """POST /api/skills/proposals/{id}/accept — refine the skill it names, or add it as a skill.

    A refinement rides beside the skill it names as an overlay, whatever folder holds the skill,
    and leaves the skill's own files (an imported skill's lock among them) as they were; a new
    skill, or a refinement whose skill was removed since, is added under ``auto/``. Optional
    reviewer edits apply either way, and the proposal leaves the queue."""
    from personalclaw.security import MaskConflict, keep_masked_spans
    from personalclaw.skills import proposals

    pid = request.match_info.get("id", "")
    body = await json_object_body(request)
    body = body if isinstance(body, dict) else {}
    description = str(body["description"]) if body.get("description") else None
    procedure_md = str(body["procedure_md"]) if body.get("procedure_md") else None
    # An edit seeded from the masked read sends each marker back: it keeps the value it stood for,
    # so a marker is never installed in place of what the proposal said.
    stored = proposals.get(pid) if description is not None or procedure_md is not None else None
    if stored is not None:
        try:
            if description is not None:
                description = keep_masked_spans(description, stored.description)
            if procedure_md is not None:
                procedure_md = keep_masked_spans(procedure_md, stored.procedure_md)
        except MaskConflict as exc:
            return json_error("mask_conflict", message=str(exc), status=409)
    try:
        result = proposals.accept(pid, description=description, procedure_md=procedure_md)
    except proposals.ProposalGone as exc:
        await sel_log_async(_sel_log, "skills.proposal_accept", "rejected", f"{pid}:{exc}", request)
        return json_error("skill_proposal_gone", status=404, error_extra={"id": pid})
    except proposals.AcceptError as exc:
        # Refused, and still waiting: the reason goes back, so the panel can say it and keep the
        # proposal's buttons.
        await sel_log_async(_sel_log, "skills.proposal_accept", "rejected", f"{pid}:{exc}", request)
        return json_error(
            "skill_proposal_not_installed",
            message=f"The skill could not be installed ({exc}), so the proposal is still waiting.",
            status=409,
        )
    # The version is on the audit line, not only in the response: two refinements of one skill
    # are two different approvals, and an audit that records both as the bare skill name cannot
    # say which one a reader is looking at.
    await sel_log_async(
        _sel_log,
        "skills.proposal_accept",
        "ok",
        f"{result.name} v{result.version}" if result.version else result.name,
        request,
    )
    return web.json_response({"ok": True, "name": result.name, "version": result.version})


async def api_skill_proposal_reject(request: web.Request) -> web.Response:
    """DELETE /api/skills/proposals/{id} — drop a proposal (never installed)."""
    from personalclaw.skills import proposals

    pid = request.match_info.get("id", "")
    ok = proposals.reject(pid)
    await sel_log_async(
        _sel_log, "skills.proposal_reject", "ok" if ok else "rejected", pid, request
    )
    # Same condition, same shape as api_skills_delete: a nonexistent proposal is
    # a 404 — the 200 {ok:false} told every ignore-the-body caller "Rejected"
    # while a double-submit or stale surface (Skills page / Inbox / ActionCenter
    # all offer the same id) had changed nothing (#636).
    if not ok:
        return json_error("skill_proposal_gone", status=404, error_extra={"id": pid})
    return web.json_response({"ok": True})
