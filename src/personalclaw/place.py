"""Where a session works: one answer for every part of PersonalClaw that asks (contracts §13.2).

:func:`place_of` answers a :class:`Place` for a session key: its project, its folder, the folder
whose memory, trust and folder skills it uses (``source_folder``), its memory partition, whether
that folder is trusted, the extra folders it may reach and where its folder came from. Memory's
readers, the context route, artifacts' project stamping and the file tools read it, and none looks
a session's folder or project up its own way (``tests/rails/test_place_has_one_resolver.py``).
:func:`calling_place` answers for the session whose tool call is running.

**A chat** is in its project while that project exists, and works in the folder it holds. A chat
working in the gateway's own workspace records no folder (``memory_locality.folder_on_record``) and
its open session holds the workspace, so either answers the workspace, as a restore gives it.
**Other work** follows its chain up to the chat it is done for: a subagent has the place of the
session it works for, a workflow step its run's project (:func:`of_project`), and an app's own work
and an unknown session have the empty place (:data:`EMPTY`), never a default project.

**Read per call.** Nothing is kept between calls, so a chat moved to another folder
(``running_turn.rebind``) answers its new place at the next call.

**Extra folders** are a chat's own: those its project's defaults gave it when it was made (origin
``project``, kept in its record's ``project_defaults``), and the folders the owner granted it on
the agent's request, kept in the chat record's ``access_grants`` (origin ``access``). One is in the
place only for a turn the owner asked for (*asked_by* is ``{}``, the landed who-asked rule) that
runs attended; for any other turn, and when nobody says who asked, the place has none. They widen
the file tools' reach (``file_scope``) and never an unattended run's bounds (``run_bounds``).

**Outside the import cycle.** Nearly every unit that asks imports this module, so it imports
nothing from the package: the units that keep the records are inside the package's biggest import
cycle, whose size is held release by release. They hand their lookups over once instead:
``memory_locality`` the records (:func:`wire_lookups`) and ``mcp_core`` the running call's binding
(:func:`wire_calling`), each at its import. A place asked for before they have is an error
(:class:`PlaceUnwired`), never an empty place that would read as "in no project".
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

#: Where a session works: its folder, its own worktree of that folder's repository, or a sandbox.
#: ``worktree`` and ``sandbox`` come with the changes that make a chat work in one.
WORKS_IN = ("folder", "worktree", "sandbox")
#: Where a session's folder came from (``origin["folder"]``), derived and never stored.
FOLDER_ORIGINS = ("thread", "project", "agent", "none")
#: Where an extra folder came from: the project's defaults, or the owner's grant in the chat.
EXTRA_ORIGINS = ("project", "access")
#: What an extra folder lets the file tools do.
EXTRA_ACCESS = ("read", "read_write")
#: How long an access grant lasts: the turn it was granted in, or the chat.
GRANT_LASTS = ("turn", "chat")


@dataclass(frozen=True)
class ExtraFolder:
    """A folder a session may reach beyond its own: ``path``, resolved; ``origin`` (project or
    access); ``access`` (read or read_write); and ``lasts`` (turn, chat, or None for no end)."""

    path: str
    origin: str
    access: str
    lasts: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "origin": self.origin,
            "access": self.access,
            "lasts": self.lasts,
        }


def _no_folder() -> Mapping[str, str]:
    return MappingProxyType({"folder": "none"})


@dataclass(frozen=True)
class Place:
    """Where a session works (shared contracts §13.2). The default is the empty place."""

    project_id: str = ""
    folder: str = ""
    source_folder: str = ""
    works_in: str = "folder"
    #: The memory partition's id: "" for the global memory, else its directory's name.
    partition: str = ""
    trusted: bool = False
    extra_folders: tuple[ExtraFolder, ...] = ()
    origin: Mapping[str, str] = field(default_factory=_no_folder)

    def to_dict(self) -> dict[str, Any]:
        return {
            "project_id": self.project_id,
            "folder": self.folder,
            "source_folder": self.source_folder,
            "works_in": self.works_in,
            "partition": self.partition,
            "trusted": self.trusted,
            "extra_folders": [extra.to_dict() for extra in self.extra_folders],
            "origin": dict(self.origin),
        }


#: The place of an unknown session, of an app's own work and of work in no chat or project.
EMPTY = Place()


@dataclass(frozen=True)
class Held:
    """What one session's own record says of where it works, as the wired lookups read it.

    ``kind`` is ``chat`` (a session with a folder of its own, open or saved), ``step`` (a workflow
    step whose run is in ``project_id``), ``up`` (read further up its chain: a subagent, a step of
    a run in no project) or ``none`` (no place: an app's own work, a run that is gone, an unknown
    session). For a chat, ``folder`` is the one it holds (the workspace for a record that holds
    none, as a restore gives it), ``agent`` the agent it runs, ``unattended`` whether its turn runs
    with nobody watching, ``grants`` its record's ``access_grants`` as stored, and
    ``project_folders`` the extra folders its project's defaults gave it when it was made."""

    kind: str
    project_id: str = ""
    folder: str = ""
    agent: str = ""
    unattended: bool = False
    grants: tuple[Any, ...] = ()
    #: The extra folders the copy of its project's defaults gives the chat
    #: (``tasks.project_defaults.taken_folders``), as recorded.
    project_folders: tuple[str, ...] = ()


@dataclass(frozen=True)
class Lookups:
    """What ``memory_locality`` hands over (:func:`wire_lookups`): the records a place is read from.

    ``chain(state, key)`` is the sessions *key*'s work is done for, itself first
    (``memory_reads.reach_of``); ``held(state, log, key)`` what one of them holds;
    ``session(open_chat)`` what an open chat's session holds; ``project(id)``
    the folder project *id* binds ("" for none), None when there is no such project;
    ``agent_folder(name)`` the folder agent *name* declares ("" for none); ``partition(folder)`` the
    id of the memory partition a session working in *folder* reads; ``is_the_workspace(folder)``
    whether *folder* is the gateway's own workspace; ``trusted(folder)`` whether the owner trusts
    *folder*'s own scripts."""

    chain: Callable[[Any, str], Iterable[str]]
    held: Callable[[Any, Any, str], Held]
    session: Callable[[Any], Held]
    project: Callable[[str], str | None]
    agent_folder: Callable[[str], str]
    partition: Callable[[str], str]
    is_the_workspace: Callable[[str], bool]
    trusted: Callable[[str], bool]


@dataclass(frozen=True)
class Calling:
    """What ``mcp_core`` hands over (:func:`wire_calling`): the running tool call's binding.

    ``session()`` is the session the call is made for ("" for none); ``asker()`` who asked for the
    turn it is made in (``memory_writes.asker``: ``{}`` for the owner); ``in_tool_process()``
    whether this process is an agent CLI's tool server; ``ask_gateway()`` the gateway's answer to
    ``GET /api/chat/sessions/place`` for the session the tool server serves."""

    session: Callable[[], str]
    asker: Callable[[], Mapping[str, Any]]
    in_tool_process: Callable[[], bool]
    ask_gateway: Callable[[], Any]


class PlaceUnwired(RuntimeError):
    """A place was asked for before the units that keep its records handed their lookups over."""


class PlaceUnreadable(RuntimeError):
    """The gateway gave an agent CLI's tool server no usable place; the message says why."""


_lookups: Lookups | None = None
_calling: Calling | None = None


def wire_lookups(lookups: Lookups) -> None:
    """Hand the place its record lookups. For wiring only: ``memory_locality`` calls it once, at
    its import, and nothing else does."""
    global _lookups
    _lookups = lookups


def wire_calling(calling: Calling) -> None:
    """Hand the place the running call's binding. For wiring only: ``mcp_core`` calls it once, at
    its import, and nothing else does."""
    global _calling
    _calling = calling


def _wired() -> Lookups:
    if _lookups is None:
        raise PlaceUnwired(
            "place_of was asked before personalclaw.memory_locality was imported: it hands the "
            "place the records it reads (place.wire_lookups)"
        )
    return _lookups


def place_of(
    session_key: str,
    *,
    state: Any = None,
    log: Any = None,
    asked_by: Mapping[str, Any] | None = None,
) -> Place:
    """Where the session *session_key* works, read now.

    *state* is the gateway's dashboard state, for its open chats (the gateway's own when not
    given); *log* the conversation log a chat that is not open is read from (*state*'s when not
    given; one that is not *state*'s own is the chat's only record); *asked_by* who asked for the
    turn this is read for (``memory_writes.asker``: ``{}`` for the owner), which decides whether
    the chat's access folders are in it. An empty or unknown key answers :data:`EMPTY`."""
    lookups = _wired()
    key = (session_key or "").strip()
    if not key:
        return EMPTY
    for n, link in enumerate(lookups.chain(state, key)):
        held = lookups.held(state, log, link)
        if held.kind == "up":
            continue
        if held.kind == "step":
            return _project_place(lookups, held.project_id)
        if held.kind != "chat":
            return EMPTY
        own = n == 0 and asked_by is not None and not asked_by and not held.unattended
        return _chat_place(lookups, held, own=own)
    return EMPTY


def of_session(session: Any, *, asked_by: Mapping[str, Any] | None = None) -> Place:
    """Where the open chat whose session is *session* works, read from it now: for a caller that
    holds the session, as :func:`place_of` reads it for the chat's key. *asked_by* as there."""
    lookups = _wired()
    held = lookups.session(session)
    own = asked_by is not None and not asked_by and not held.unattended
    return _chat_place(lookups, held, own=own)


def of_project(project_id: str) -> Place:
    """Where project *project_id*'s work keeps its memory: the folder it binds, where its chats
    work. :data:`EMPTY` when there is no such project; a project that binds no folder is in the
    global memory."""
    return _project_place(_wired(), project_id)


def calling_place() -> Place:
    """The place of the session whose tool call is running, as the owner's turn reads it.

    In the gateway, the session the call is bound to, with the running turn's asker. In an agent
    CLI's tool server, the gateway's answer for the session it serves (``GET
    /api/chat/sessions/place``); an answer that is no place raises :class:`PlaceUnreadable`. No
    session bound answers :data:`EMPTY`."""
    if _calling is None:
        raise PlaceUnwired(
            "calling_place was asked before personalclaw.mcp_core was imported: it hands the "
            "place the running call's binding (place.wire_calling)"
        )
    key = _calling.session()
    if not key:
        return EMPTY
    if _calling.in_tool_process():
        return from_dict(_calling.ask_gateway())
    return place_of(key, asked_by=_calling.asker())


def from_dict(answer: Any) -> Place:
    """The :class:`Place` the place route answered (:meth:`Place.to_dict`). Raises
    :class:`PlaceUnreadable` for anything else: an error, a field of the wrong type, an origin or
    access outside the closed sets."""
    if not isinstance(answer, Mapping):
        raise PlaceUnreadable(f"the answer was {type(answer).__name__}")
    if answer.get("error"):
        raise PlaceUnreadable(str(answer["error"]))
    text = {k: answer.get(k, "") for k in ("project_id", "folder", "source_folder", "partition")}
    for name, value in text.items():
        if not isinstance(value, str):
            raise PlaceUnreadable(f"{name} was {type(value).__name__}")
    works_in = answer.get("works_in", "folder")
    origin = answer.get("origin", {"folder": "none"})
    trusted = answer.get("trusted", False)
    if works_in not in WORKS_IN or not isinstance(trusted, bool):
        raise PlaceUnreadable("works_in or trusted is not one the place answers")
    if not isinstance(origin, Mapping) or origin.get("folder") not in FOLDER_ORIGINS:
        raise PlaceUnreadable("origin is not one the place answers")
    extras = []
    for item in answer.get("extra_folders", ()) or ():
        if not isinstance(item, Mapping) or not isinstance(item.get("path"), str):
            raise PlaceUnreadable("an extra folder is not one the place answers")
        if item.get("origin") not in EXTRA_ORIGINS or item.get("access") not in EXTRA_ACCESS:
            raise PlaceUnreadable("an extra folder is not one the place answers")
        if item.get("lasts") not in (*GRANT_LASTS, None):
            raise PlaceUnreadable("an extra folder is not one the place answers")
        extras.append(ExtraFolder(item["path"], item["origin"], item["access"], item["lasts"]))
    return Place(
        **text,
        works_in=works_in,
        trusted=trusted,
        extra_folders=tuple(extras),
        origin=MappingProxyType({"folder": origin["folder"]}),
    )


def _real(folder: str) -> str:
    return os.path.realpath(os.path.expanduser(folder)) if folder else ""


def _place(lookups: Lookups, project_id: str, folder: str, origin: str, extras=()) -> Place:
    return Place(
        project_id=project_id,
        folder=folder,
        source_folder=folder,
        works_in="folder",
        partition=lookups.partition(folder),
        trusted=bool(folder) and lookups.trusted(folder),
        extra_folders=tuple(extras),
        origin=MappingProxyType({"folder": origin}),
    )


def _project_place(lookups: Lookups, project_id: str) -> Place:
    bound = lookups.project(project_id) if project_id else None
    if bound is None:
        return EMPTY
    folder = os.path.expanduser(bound) if bound else ""
    return _place(lookups, project_id, folder, "project" if folder else "none")


def _chat_place(lookups: Lookups, held: Held, *, own: bool) -> Place:
    """*held*'s place. *own*: the turn is the owner's own, attended, so its extra folders are in
    it: its project's, then its access grants."""
    bound = lookups.project(held.project_id) if held.project_id else None
    project_id = held.project_id if bound is not None else ""
    folder = held.folder
    real = _real(folder)
    if not folder or lookups.is_the_workspace(folder):
        origin = "none"
    elif bound and real == _real(bound):
        origin = "project"
    elif held.agent and real == _real(lookups.agent_folder(held.agent)):
        origin = "agent"
    else:
        origin = "thread"
    extras = [*_project_folders(held.project_folders), *_access_folders(held.grants)] if own else []
    return _place(lookups, project_id, folder, origin, extras)


def _project_folders(folders: Iterable[str]) -> list[ExtraFolder]:
    """The extra folders the chat's project gave it, each resolved, with no end: the chat may read
    and change files in them as in its working folder."""
    return [
        ExtraFolder(_real(f), "project", "read_write", None)
        for f in folders
        if isinstance(f, str) and os.path.isabs(os.path.expanduser(f))
    ]


def _access_folders(grants: Iterable[Any]) -> list[ExtraFolder]:
    """The chat's access grants as extra folders: each with an absolute path, a known access and
    a known end. Anything else in the record is no grant."""
    found: list[ExtraFolder] = []
    for grant in grants:
        if not isinstance(grant, Mapping):
            continue
        path, access, lasts = grant.get("path"), grant.get("access"), grant.get("lasts", "chat")
        if not isinstance(path, str) or not os.path.isabs(os.path.expanduser(path)):
            continue
        if access in EXTRA_ACCESS and lasts in GRANT_LASTS:
            found.append(ExtraFolder(_real(path), "access", access, lasts))
    return found
