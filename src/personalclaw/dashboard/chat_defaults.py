"""A chat's start from its project's defaults, and where each value it starts from came from.

:func:`start_in` is what a new chat in a project takes when it is made (``POST
/api/chat/sessions``): the copy of the project's defaults it keeps
(``tasks.project_defaults.taken``), the agent it runs when the request names none, the folder it
works in (the project's bound folder, else its agent's declared one), and its effort.
:func:`effective_of` answers, for one chat, each value it starts from with its origin and the words
that origin is said in (``GET /api/chat/sessions/{session}``'s ``effective``).

:func:`checks` is what a save of a project's defaults is checked against now: a configured agent, a
model that can serve (``provider_bridge.named_model_problem``) and a folder an extra folder may be.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Any

from personalclaw.tasks import project_defaults

logger = logging.getLogger(__name__)


def extra_folder(folder: str) -> tuple[str, str]:
    """*folder* resolved, with why it cannot be an extra folder (``""`` when it can): an absolute
    path to a directory on this computer that is not a credential or system location, the home
    folder itself, or a folder the home lies inside (``/Users``, ``~/..``), which would reach
    the whole home. The rules a project's bound folder and a chat's working folder keep, and
    the last one besides."""
    from personalclaw.loop.validation import workspace_write_target_errors
    from personalclaw.security import is_sensitive_path, is_system_path

    named = os.path.expanduser(folder)
    if not os.path.isabs(named):
        return folder, "it is not an absolute path"
    resolved = os.path.realpath(named)
    if not os.path.isdir(resolved):
        return resolved, "it is not a folder on this computer"
    if is_sensitive_path(resolved) or is_system_path(resolved):
        return resolved, "it is a system or sensitive location"
    for problem in workspace_write_target_errors(resolved):
        return resolved, _WHY.get(problem, "it is a system or credential location")
    return resolved, _holds_the_home(resolved)


#: Why a folder the workspace rule refuses cannot be an extra folder, by the rule's own sentence.
_WHY = {"Workspace directory cannot be your home directory itself.": "it is your home folder"}


def _holds_the_home(resolved: str) -> str:
    """Why the folder at *resolved* cannot be an extra folder because the home lies inside it, or
    ``""``: the home itself, or a folder above it (``/Users``, ``~/..``), whose reach is a reach
    over the whole home. By the folder's identity, not its spelling: the home and each folder
    above it to the root, so a spelling the disk reads as the same folder is the same folder.
    Only an extra folder asks this; a project's bound folder keeps the workspace rule alone."""
    try:
        target = os.stat(resolved)
    except OSError:
        return ""
    try:
        place = os.path.realpath(os.path.expanduser("~"))
    except (OSError, ValueError):
        place = os.path.expanduser("~")
    above = False
    while True:
        try:
            seen = os.stat(place)
        except OSError:
            seen = None
        if seen is not None and (seen.st_dev, seen.st_ino) == (target.st_dev, target.st_ino):
            return (
                "it holds your home folder, so it would reach all of it"
                if above
                else "it is your home folder"
            )
        parent = os.path.dirname(place)
        if parent == place:
            return ""
        place, above = parent, True


def checks(cfg: Any) -> project_defaults.Checks:
    """What a save of a project's defaults is checked against now, with config *cfg*."""
    from personalclaw.providers.provider_bridge import named_model_problem

    agents = dict(getattr(cfg, "agents", None) or {})
    return project_defaults.Checks(
        agent=lambda name: name in agents,
        model=lambda ref: named_model_problem(ref),
        folder=extra_folder,
    )


@dataclass(frozen=True)
class Start:
    """What a new chat takes when it is made: its agent, its folder (``""`` for the workspace),
    its effort, and the copy of its project's defaults it keeps."""

    agent: str = ""
    folder: str = ""
    effort: str = ""
    taken: dict[str, Any] = field(default_factory=dict)


def start_in(project_id: str, *, agent: str) -> Start:
    """What a new chat in project *project_id* takes when its request names agent *agent* (``""``
    for none). The project's agent is taken when the request names none and the config still has
    it; the folder is the project's bound one, else the agent's declared one. A project or config
    that cannot be read takes nothing from it, and the chat starts as one in no project would."""
    from personalclaw.config.loader import AppConfig, resolve_session_workspace

    project = _project(project_id)
    pdir = project_folder(project_id) if project is not None else ""
    taken = (
        project_defaults.taken(project.id, project.name, project.defaults)
        if project is not None
        else {}
    )
    try:
        cfg = AppConfig.load()
    except Exception:  # noqa: BLE001 - a config that cannot be read binds no agent folder
        logger.warning("Failed to resolve bindings for session create", exc_info=True)
        return Start(agent=agent, folder=pdir, taken=taken)
    chosen = agent
    wanted = str(project_defaults.taken_value(taken, "agent") or "")
    if not chosen and wanted:
        if wanted in (cfg.agents or {}):
            chosen = wanted
        else:
            logger.warning("project %s: its default agent %r is not configured", project_id, wanted)
    folder = pdir
    if not folder and chosen and chosen in (cfg.agents or {}):
        folder = resolve_session_workspace(cfg, chosen)
    effort = str(project_defaults.taken_value(taken, "effort") or "")
    return Start(agent=chosen, folder=folder, effort=effort, taken=taken)


def _project(project_id: str) -> Any:
    if not project_id:
        return None
    try:
        from personalclaw.tasks.hierarchy import HierarchyStore

        return HierarchyStore().get_project(project_id)
    except Exception:  # noqa: BLE001 - an unreadable project gives its chats nothing
        logger.debug("project workspace resolve failed for %s", project_id, exc_info=True)
        return None


def project_folder(project_id: str) -> str:
    """The folder project *project_id* binds, as its place reads it (``place.of_project``): ``""``
    for none, for no project, and for a place that cannot be read."""
    from personalclaw import memory_locality, place  # noqa: F401 - memory_locality wires place

    if not project_id:
        return ""
    try:
        return place.of_project(project_id).folder
    except (place.PlaceUnwired, place.PlaceUnreadable):
        logger.debug("project %s: its folder cannot be read", project_id, exc_info=True)
        return ""


# ── where each value came from ─────────────────────────────────────────────────────────────────

#: The place's folder origins (``place.FOLDER_ORIGINS``) as the precedence's.
_FOLDER_ORIGINS = {"thread": "thread", "project": "project", "agent": "agent", "none": "global"}


def effective_of(session: Any, *, where: Any) -> dict[str, dict[str, Any]]:
    """Each value the open chat *session* starts from, with its origin and its words
    (``project_defaults.effective``). *where* is its place (``place.Place``), which says its folder
    and where that came from. Its agent and effort read as its project's while they are the ones
    its copy of the project's defaults gave it. A chat that names no agent runs without the default
    one's model (``provider_bridge._agent_config``), so it doesn't read as its model either."""
    from personalclaw.agents.defaults import default_agent_name
    from personalclaw.config.loader import AppConfig, default_workspace_dir

    taken = getattr(session, "project_defaults", None) or {}
    values = taken.get("values") or {}
    try:
        cfg = AppConfig.load()
    except Exception:  # noqa: BLE001 - an unreadable config answers from the chat's own alone
        logger.debug("config unreadable for a chat's effective values", exc_info=True)
        cfg = None
    agent = str(getattr(session, "agent", "") or "")
    effort = str(getattr(session, "reasoning_effort", "") or "")
    runs_as = agent or default_agent_name(cfg)
    profile = (getattr(cfg, "agents", None) or {}).get(runs_as) if cfg is not None else None
    folder = where.folder
    origin = _FOLDER_ORIGINS.get(where.origin.get("folder", "none"), "global")
    own = {"agent": agent, "effort": effort}
    from_project = {k: v for k, v in own.items() if v and v == values.get(k)}
    sources = project_defaults.Sources(
        thread={
            **{k: v for k, v in own.items() if k not in from_project},
            "model": str(getattr(session, "model", "") or ""),
            "folder": folder if origin == "thread" else "",
        },
        project={
            **from_project,
            "model": values.get("model", ""),
            "folder": folder if origin == "project" else "",
            "extra_folders": list(values.get("extra_folders") or ()),
            "starters": list(values.get("starters") or ()),
        },
        agent={
            "model": str(getattr(profile, "model", "") or "") if agent else "",
            "folder": folder if origin == "agent" else "",
        },
        globals={
            "agent": default_agent_name(cfg),
            "model": _chain_head(session),
            "effort": "",
            "folder": default_workspace_dir(),
            "extra_folders": _always_allowed(cfg),
            "starters": _saved_starters(),
        },
        project_name=str(taken.get("project_name") or ""),
        agent_name=runs_as,
    )
    return project_defaults.effective(sources)


def _chain_head(session: Any) -> str:
    """The first model of the chain a turn of *session* runs on when no model is chosen."""
    try:
        from personalclaw.dashboard.chat_runner import model_axis_for
        from personalclaw.providers.provider_bridge import governing_axis
        from personalclaw.providers.use_cases import active_model_refs

        refs = active_model_refs(governing_axis(model_axis_for(session)) or "chat")
    except Exception:  # noqa: BLE001 - a chain that cannot be read names no model
        logger.debug("chat chain unreadable for a chat's effective model", exc_info=True)
        return ""
    return refs[0] if refs else ""


def _always_allowed(cfg: Any) -> list[str]:
    roots = getattr(getattr(cfg, "agent", None), "subagent_cwd_allowed_roots", None) or []
    return [str(r) for r in roots if isinstance(r, str)]


def _saved_starters() -> list[dict[str, str]]:
    try:
        from personalclaw.dashboard import session_templates

        saved = session_templates.list_templates()
    except Exception:  # noqa: BLE001 - starters that cannot be read are none
        logger.debug("saved starters unreadable", exc_info=True)
        return []
    return [
        {"title": str(t.get("name") or ""), "prompt": str(t.get("first_prompt") or "")}
        for t in saved
    ]
