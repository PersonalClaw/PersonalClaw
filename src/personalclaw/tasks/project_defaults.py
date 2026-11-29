"""How new chats in a project start: the defaults a project carries (contracts §13.3).

A project may say how a new chat in it starts: its agent, model, reasoning effort, permission mode
(Normal or Trust reads, nothing looser), extra folders and starters. Every key is optional, from
one closed table (:data:`KEYS`), and a project that sets nothing changes nothing.

**Taken at the start.** A new chat in the project records a copy of its defaults when it is made
(:func:`taken`), and reads that copy from then on: a later edit of the project changes the chats
made after it, never one already running. The agent and the effort become the chat's at its start;
the model is a choice of its own after the chat's pick and before the agent's pin
(``providers.provider_bridge``); the extra folders reach the chat's file tools only through its
place (``place.extra_folders``, origin ``project``); the starters fill its empty thread.

**One writer.** Only ``HierarchyStore.set_project_defaults`` writes them, and only the owner's
route calls it (``dashboard/handlers/project_defaults.py``,
``tests/rails/test_project_defaults_have_one_writer_tree.py``). A project made by an agent, an app
or an import has none.

**One precedence.** :func:`effective` answers each value a chat starts from with where it came
from: the chat's own pick, then its project's, then its agent's, then the global one. The project
comes before the agent because it is the narrower scope. :func:`origin_words` is the only composer
of the words each origin is said in.

Imports nothing from the package but the store-free checks it is handed (:class:`Checks`), so the
store, the routes and the chat all read one table.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: The keys a project's defaults may set, in the order a page shows them.
KEYS = ("agent", "model", "effort", "permission_mode", "extra_folders", "starters")
#: The reasoning efforts a default may name ("" for the provider's own).
EFFORTS = ("", "low", "medium", "high", "max")
#: The permission modes a default may name: the chat mode that asks, or Trust reads. Nothing looser.
PERMISSION_MODES = ("normal", "trust_reads")
TRUST_READS = "trust_reads"
MAX_EXTRA_FOLDERS = 10
MAX_STARTERS = 6
TITLE_MAX = 80
PROMPT_MAX = 2000
#: The two refusals a save answers (``http_errors``).
INVALID = "project_default_invalid"
REFUSED = "project_default_refused"
#: Where a value a chat starts from came from, narrowest first.
ORIGINS = ("thread", "project", "agent", "global")
#: The keys :func:`effective` answers. ``permission_mode`` joins them with the floor it seeds.
EFFECTIVE_KEYS = ("agent", "model", "effort", "folder", "extra_folders", "starters")


class DefaultRefused(ValueError):
    """A project default that cannot be saved: *key* names it, the message says why, and *code* is
    :data:`INVALID` or :data:`REFUSED`."""

    def __init__(self, key: str, message: str, *, code: str = INVALID) -> None:
        super().__init__(message)
        self.key = key
        self.code = code


@dataclass(frozen=True)
class Checks:
    """What a save checks against now: whether *agent* names a configured agent, why *model*
    cannot serve (``provider_bridge.named_model_problem``: ``(why, fix)``, else ``None``), and a
    folder's resolved path with why it cannot be an extra folder (``""`` when it can)."""

    agent: Callable[[str], bool]
    model: Callable[[str], tuple[str, str] | None]
    folder: Callable[[str], tuple[str, str]]


def _text(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key, "")
    if not isinstance(value, str):
        raise DefaultRefused(key, f"The {_named(key)} must be text.")
    return value.strip()


def _named(key: str) -> str:
    return key.replace("_", " ")


def validate(raw: Any, checks: Checks | None = None) -> dict[str, Any]:
    """*raw* as the defaults a project keeps, or :class:`DefaultRefused` naming the first key that
    cannot be saved. A key left empty is not set and is left out. With no *checks*, the shape alone
    is checked (the store's own guard): an agent, a model and a folder are not looked up, and a
    folder must already be an absolute path."""
    if not isinstance(raw, Mapping):
        raise DefaultRefused("", "A project's defaults are an object of keys.")
    unknown = next((k for k in raw if k not in KEYS), None)
    if unknown is not None:
        raise DefaultRefused(str(unknown), f"{unknown!r} is not a project default.")
    out: dict[str, Any] = {}
    agent = _text(raw, "agent")
    if agent and checks is not None and not checks.agent(agent):
        raise DefaultRefused("agent", f"There is no agent named {agent!r}.")
    model = _text(raw, "model")
    if model and checks is not None and (problem := checks.model(model)) is not None:
        raise DefaultRefused("model", f"{problem[0]} {problem[1]}".strip())
    effort = _text(raw, "effort")
    if effort not in EFFORTS:
        raise DefaultRefused("effort", "The effort is one of low, medium, high or max.")
    mode = _text(raw, "permission_mode")
    if mode and mode not in PERMISSION_MODES:
        raise DefaultRefused(
            "permission_mode",
            "A project's new chats may start in Normal or Trust reads only; nothing looser.",
            code=REFUSED,
        )
    for key, value in (("agent", agent), ("model", model), ("effort", effort)):
        if value:
            out[key] = value
    if mode:
        out["permission_mode"] = mode
    folders = _folders(raw.get("extra_folders", []), checks)
    if folders:
        out["extra_folders"] = folders
    starters = _starters(raw.get("starters", []))
    if starters:
        out["starters"] = starters
    return out


def _folders(raw: Any, checks: Checks | None) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(f, str) for f in raw):
        raise DefaultRefused("extra_folders", "The extra folders are a list of folder paths.")
    named = [f.strip() for f in raw if f.strip()]
    if len(named) > MAX_EXTRA_FOLDERS:
        raise DefaultRefused(
            "extra_folders", f"A project may give its chats at most {MAX_EXTRA_FOLDERS} folders."
        )
    out: list[str] = []
    for folder in named:
        if checks is None:
            resolved, why = folder, "" if os.path.isabs(folder) else "it is not an absolute path"
        else:
            resolved, why = checks.folder(folder)
        if why:
            raise DefaultRefused("extra_folders", f"{folder} cannot be an extra folder: {why}.")
        if resolved not in out:
            out.append(resolved)
    return out


def _starters(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        raise DefaultRefused("starters", "The starters are a list of {title, prompt}.")
    if len(raw) > MAX_STARTERS:
        raise DefaultRefused("starters", f"A project may have at most {MAX_STARTERS} starters.")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, Mapping) or set(item) != {"title", "prompt"}:
            raise DefaultRefused("starters", "Each starter is {title, prompt}.")
        title, prompt = item["title"], item["prompt"]
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= TITLE_MAX:
            raise DefaultRefused("starters", f"A starter's title is 1 to {TITLE_MAX} characters.")
        if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= PROMPT_MAX:
            raise DefaultRefused(
                "starters", f"A starter's prompt is 1 to {PROMPT_MAX:,} characters."
            )
        out.append({"title": title.strip(), "prompt": prompt.strip()})
    return out


def read(raw: Any, *, project_id: str = "") -> dict[str, Any]:
    """The defaults a stored record holds, or none: a record whose defaults cannot be read applies
    none of them, and says so in the log."""
    if raw is None or raw == {}:
        return {}
    try:
        return validate(raw)
    except DefaultRefused as refused:
        logger.warning(
            "project %s: its defaults cannot be read (%s), so none apply", project_id, refused
        )
        return {}


# ── a save that loosens ────────────────────────────────────────────────────────────────────────


def loosened(before: Mapping[str, Any], after: Mapping[str, Any], *, project: str) -> list[str]:
    """What a save of *after* over *before* lets project *project*'s new chats do without asking
    that they did not: Trust reads where there was none, and each extra folder added. One sentence
    each, ``[]`` for a save that loosens nothing."""
    said: list[str] = []
    if after.get("permission_mode") == TRUST_READS != before.get("permission_mode"):
        said.append(f"New chats in {project} will run read-only shell commands without asking.")
    had = set(before.get("extra_folders") or ())
    for folder in after.get("extra_folders") or ():
        if folder not in had:
            said.append(
                f"New chats in {project} will read and change files in {folder} without "
                "asking you first, as in their working folder."
            )
    return said


# ── what a chat takes at its start ─────────────────────────────────────────────────────────────


def taken(project_id: str, project_name: str, defaults: Mapping[str, Any]) -> dict[str, Any]:
    """The copy of project *project_id*'s *defaults* a new chat in it records at its start, and
    reads from then on; ``{}`` when the project sets none."""
    values = read(dict(defaults), project_id=project_id)
    if not values:
        return {}
    return {"project_id": project_id, "project_name": project_name, "values": values}


def taken_from(raw: Any) -> dict[str, Any]:
    """The copy a chat's record holds (:func:`taken`), read back; ``{}`` for none or for one that
    cannot be read."""
    if not isinstance(raw, Mapping):
        return {}
    project_id, name = raw.get("project_id"), raw.get("project_name")
    if not isinstance(project_id, str) or not project_id or not isinstance(name, str):
        return {}
    values = read(raw.get("values"), project_id=project_id)
    return {"project_id": project_id, "project_name": name, "values": values} if values else {}


def taken_value(snapshot: Mapping[str, Any], key: str) -> Any:
    """The value a chat's copy (:func:`taken`) holds for *key*, ``None`` when it sets none."""
    values = snapshot.get("values") if isinstance(snapshot, Mapping) else None
    return values.get(key) if isinstance(values, Mapping) else None


def taken_folders(snapshot: Mapping[str, Any]) -> tuple[str, ...]:
    """The extra folders a chat's copy gives it, as recorded."""
    folders = taken_value(snapshot, "extra_folders")
    return tuple(f for f in folders or () if isinstance(f, str) and os.path.isabs(f))


# ── where each value comes from ────────────────────────────────────────────────────────────────


def origin_words(origin: str, *, project_name: str = "", agent_name: str = "") -> str:
    """The words origin *origin* is said in: the only composer of them."""
    if origin == "thread":
        return "Your pick for this chat"
    if origin == "project":
        return f"From project {project_name}"
    if origin == "agent":
        return f"From agent {agent_name}"
    return "From Settings"


@dataclass(frozen=True)
class Sources:
    """What :func:`effective` reads for one chat, by origin: *thread* the chat's own picks (agent,
    model, effort, folder), *project* its copy's values with the project's bound folder, *agent*
    its agent's (the model it pins, the folder it declares), *globals* the global ones (the default
    agent, the chain's model, the effort, the workspace, the always-allowed folders, the saved
    starters)."""

    thread: Mapping[str, Any] = field(default_factory=dict)
    project: Mapping[str, Any] = field(default_factory=dict)
    agent: Mapping[str, Any] = field(default_factory=dict)
    globals: Mapping[str, Any] = field(default_factory=dict)
    project_name: str = ""
    agent_name: str = ""


def _set(value: Any) -> bool:
    return value not in (None, "", [], ())


def effective(sources: Sources) -> dict[str, dict[str, Any]]:
    """Each value a chat starts from, ``{key: {value, origin, origin_words}}``: the first origin
    that sets it, in :data:`ORIGINS` order (the chat's own, its project's, its agent's, the global
    one). Its extra folders are the project's added to the always-allowed ones, each with its own
    origin; its starters are the project's in place of the saved ones."""
    rows = (
        ("thread", sources.thread),
        ("project", sources.project),
        ("agent", sources.agent),
        ("global", sources.globals),
    )
    out: dict[str, dict[str, Any]] = {}
    for key in EFFECTIVE_KEYS:
        if key == "extra_folders":
            out[key] = _extra_folders(sources)
            continue
        origin, value = next(
            ((o, held.get(key)) for o, held in rows if _set(held.get(key))), ("global", "")
        )
        out[key] = {"value": value, "origin": origin, "origin_words": _words(origin, sources)}
    return out


def _extra_folders(sources: Sources) -> dict[str, Any]:
    folders = [
        *({"path": f, "origin": "project"} for f in sources.project.get("extra_folders") or ()),
        *({"path": f, "origin": "global"} for f in sources.globals.get("extra_folders") or ()),
    ]
    origin = "project" if sources.project.get("extra_folders") else "global"
    return {"value": folders, "origin": origin, "origin_words": _words(origin, sources)}


def _words(origin: str, sources: Sources) -> str:
    return origin_words(origin, project_name=sources.project_name, agent_name=sources.agent_name)


def keys_of(defaults: Mapping[str, Any]) -> list[str]:
    """The keys *defaults* sets, in :data:`KEYS` order."""
    return [k for k in KEYS if k in defaults]


def changed_keys(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """The keys whose value a save of *after* over *before* changes, in :data:`KEYS` order."""
    return [k for k in KEYS if before.get(k) != after.get(k)]
