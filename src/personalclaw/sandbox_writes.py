"""Where a sandboxed process writes in PersonalClaw's home, and the rules that hold it there.

A sandbox is shown more of the home to read (``sandbox.home_view_admits``) than it writes. Under
each home the security log is fenced for (``owner_only.audit_homes``), a sandboxed process writes,
links and clones nothing but these places, in the home in use:

* the folder a chat works in when it names none (``config.loader.resolve_workspace_root``), with
  the outbox in it, and the home's own workspace (``config.loader.memory_root``), with the memory
  folders in it, where the memory fence still holds;
* the installers' cache of the runs in the sandbox (``sandbox._written_by_the_sandbox``);
* the task worktrees (``loop.worktree.SESSION_FOLDERS``);
* each loop's folder, whose records stay refused (``sandbox._loop_record_rules``);
* the run's own temp folder (``sandbox._scratch_rules``), and its own folder of the security log's
  spool (``sandbox._spool_rules``);
* for an agent CLI, the folders its tool server writes in (``mcp_core.make_its_folders``), and the
  folder it keeps its own state in, when it keeps it in the home, which its own launches alone
  are shown (:func:`keeping`);
* the data folder of an app whose backend starts in the sandbox with its storage permission
  (``apps.backend_runtime.build_backend_sandbox_spec``, :func:`granting`).

The folder a chat works in, the one of them a setting moves, is one only at a name the home view
admits (:func:`_admitted`), and none is in an entry no sandbox writes in (:func:`_never_written`).

Everything else there is refused, at every level and in any case of its letters: the sign-in key
and the sessions file, the apps and all in them, the credential store, the settings and the
governance ceiling among the rest. No app's key file is read either, and the internal credential
(``owner_only.INTERNAL_SECRET``) only inside :func:`serving_tools`, where the tool server reads it
(``mcp_core._internal_secret``). macOS holds this in the profile (:func:`seatbelt_rules`); the
Linux launcher binds back writable only the places that are there when it starts, and hides the
files not read (:func:`linux_launch`).
"""

from __future__ import annotations

import contextlib
import contextvars
import fnmatch
import json
import logging
import os
import stat
from collections.abc import Iterator

logger = logging.getLogger(__name__)

#: What a sandboxed process may not do under a home outside the places it writes.
WRITE_OPS = "file-write* file-link file-clone"

#: What a sandboxed process may do, in the home in use alone, to a lock file the home view shows
#: it alone (:func:`lock_files_shown`): write its data, which opening it to read and to write
#: (``durability.home_paths.open_lock``, an open of a file that is there) needs beside the read
#: the home view gives. Nothing else: making a file there, removing or renaming it, linking or
#: cloning it, changing its mode, owner or times, or setting its extended attributes are each
#: another operation, refused there as everywhere in the home outside the places it writes. The
#: lock itself (``fcntl.flock``) is no file operation of the profile's.
LOCK_OPS = "file-write-data"

#: The name of an app's data folder in its own folder (``apps.manager.app_data_dir``).
APP_DATA = "data"

#: The paths the launches wrapped inside :func:`granting` may write too.
_GRANTED: contextvars.ContextVar[tuple[str, ...]] = contextvars.ContextVar(
    "personalclaw_sandbox_granted", default=()
)

#: Whether the launches wrapped now start PersonalClaw's tool server (:func:`serving_tools`).
_TOOL_SERVER: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "personalclaw_sandbox_tool_server", default=False
)


#: The folder at the top of the home the launches wrapped now keep their CLI's own state in
#: (:func:`keeping`), or ``""``.
_STATE: contextvars.ContextVar[str] = contextvars.ContextVar(
    "personalclaw_sandbox_state", default=""
)


@contextlib.contextmanager
def granting(*paths: str) -> Iterator[None]:
    """Let each launch wrapped inside write *paths* too. In a home only an app's data folder is
    one (:func:`_granted`): any other path there is left out, and a path outside every home needs
    no rule of these."""
    token = _GRANTED.set(tuple(paths))
    try:
        yield
    finally:
        _GRANTED.reset(token)


@contextlib.contextmanager
def serving_tools() -> Iterator[None]:
    """Let each launch wrapped inside write the folders PersonalClaw's tool server writes in: an
    agent CLI's, whose tool server runs in its sandbox (``acp.transport.AcpProcess.spawn``)."""
    token = _TOOL_SERVER.set(True)
    try:
        yield
    finally:
        _TOOL_SERVER.reset(token)


@contextlib.contextmanager
def keeping(folder: str) -> Iterator[None]:
    """Let each launch wrapped inside read and write *folder*, a name at the top of the home in
    use: where the CLI it starts keeps its own settings and sessions, as that CLI's dialect says
    (``acp.dialect.ACPDialect.keeps_its_state_in``) and nothing else does. It is made first, 0700,
    when it is not there, since on Linux nothing can be added at the top of the home from inside
    the sandbox. ``""`` adds nothing, and neither does a name that is not such a folder
    (:func:`_state_folder`)."""
    token = _STATE.set(folder)
    try:
        if _state_name():
            _make_state_folder(folder)
        yield
    finally:
        _STATE.reset(token)


def _make_state_folder(name: str) -> None:
    """Make *name* at the top of the home, 0700, when nothing is there. One that cannot be made is
    logged and the CLI still starts, without a place for its state."""
    from personalclaw.config.loader import config_dir

    try:
        os.mkdir(config_dir() / name, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        why = exc.strerror or type(exc).__name__
        logger.warning("could not make the home's %s folder for an agent CLI (%s)", name, why)


def _state_name() -> str:
    """The name :func:`keeping` holds for the launches wrapped now, when a dialect names it
    (``acp.dialect.state_folders``) and nothing else in the home answers to it: not one the home
    view shows, nor one no sandbox is shown (``sandbox.home_view_holds``) or writes in
    (:func:`_never_written`), in any case of its letters. ``""`` otherwise."""
    name = _STATE.get()
    if not name:
        return ""
    from personalclaw.acp.dialect import state_folders
    from personalclaw.path_form import folded
    from personalclaw.sandbox import home_view_holds

    if name not in state_folders() or os.sep in name:
        return ""
    if any(fnmatch.fnmatchcase(folded(name), folded(held)) for held in home_view_holds()):
        return ""
    return "" if _admitted(name) or _never_written(name) else name


def _state_folder() -> str:
    """The folder at the top of the home in use the launches wrapped now keep their CLI's state in
    (:func:`_state_name`), while it is a folder of this user's and not a link; ``""`` when there
    is none."""
    from personalclaw.sandbox import _owner_only_home

    home, name = _owner_only_home()[0], _state_name()
    if not home or not name:
        return ""
    try:
        st = os.lstat(os.path.join(home, name))
    except OSError:
        return ""
    return name if stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() else ""


def home_writes() -> tuple[str, ...]:
    """The places in the home in use a sandboxed process writes, home-relative, each ``*`` any
    one name: the folder a chat works in and the home's own workspace, the installers' cache, the
    task worktrees and what is in each loop's folder; inside :func:`serving_tools`, the folders
    the tool server writes in too, and inside :func:`keeping`, the folder the CLI keeps its state
    in. The chat's folder, the one place a setting moves, is kept only at a name the home view
    admits (:func:`_admitted`); the rest are fixed by code. No place is kept in an entry no
    sandbox writes in (:func:`_never_written`)."""
    from personalclaw.config.loader import memory_root, resolve_workspace_root
    from personalclaw.loop.worktree import SESSION_FOLDERS
    from personalclaw.owner_only import LOOPS_ROOT
    from personalclaw.sandbox import _written_by_the_sandbox

    workspace = _in_home(str(resolve_workspace_root()))
    places = [
        workspace if _admitted(workspace) else "",
        _in_home(str(memory_root())),
        *_written_by_the_sandbox(),
        *SESSION_FOLDERS,
        f"{LOOPS_ROOT}/*/*",
    ]
    if _TOOL_SERVER.get():
        places += _tool_server_folders()
    places.append(_state_folder())
    return tuple(dict.fromkeys(p for p in places if p and not _never_written(p)))


def _top(place: str) -> str:
    """The first part of *place*, home-relative, folded as the home view folds names."""
    from personalclaw.path_form import folded

    return folded(place).split("/", 1)[0]


def _admitted(place: str) -> bool:
    """Whether *place*, home-relative, is or is in a name the home view shows a sandbox
    (``sandbox.home_view_admits``): never the sign-in key, the sessions file, a held name or an
    entry no sandbox reads."""
    from personalclaw.sandbox import home_view_admits

    top = _top(place)
    return bool(top) and any(top == _top(name) for name in home_view_admits())


def _never_written(place: str) -> bool:
    """Whether *place*, home-relative, is or is in an entry of the home no sandbox writes in: an
    owner-only one (``owner_only.OWNER_ONLY_DIRS``, ``OWNER_ONLY_FILES``), the apps folder
    (``apps.manager.apps_dir``, which no constant names), the governance ceiling's folder
    (``guardrails.ceiling.GOVERNANCE_DIRNAME``), or one shown to read alone, as the Linux home view
    lists them (``sandbox._named_for_the_sandbox`` and ``owner_only.INTERNAL_SECRET``)."""
    from personalclaw.apps.manager import apps_dir
    from personalclaw.guardrails.ceiling import GOVERNANCE_DIRNAME
    from personalclaw.owner_only import INTERNAL_SECRET, OWNER_ONLY_DIRS, OWNER_ONLY_FILES
    from personalclaw.sandbox import _named_for_the_sandbox

    apps = _top(_in_home(str(apps_dir())))
    read_alone = (*_named_for_the_sandbox(), INTERNAL_SECRET)
    names = (*OWNER_ONLY_DIRS, *OWNER_ONLY_FILES, GOVERNANCE_DIRNAME, *read_alone)
    top = _top(place)
    return (bool(apps) and top == apps) or any(top == _top(name) for name in names)


def _tool_server_folders() -> list[str]:
    """The folders an agent CLI's tool server writes in, home-relative, as
    ``mcp_core.make_its_folders`` makes them before the CLI starts: the skills, the locks, the
    artifacts and the workflows. Not the security log's spool, of which a launch writes its own
    folder alone. One kept outside the home needs no rule."""
    from personalclaw.artifacts.native import artifacts_root
    from personalclaw.concurrency import LOCKS_DIR_NAME
    from personalclaw.config.loader import config_dir
    from personalclaw.skills.loader import skills_dir
    from personalclaw.workflows.store import workflows_dir

    folders = (skills_dir(), config_dir() / LOCKS_DIR_NAME, artifacts_root(), workflows_dir())
    return [_in_home(str(folder)) for folder in folders]


def tool_server_lock_files() -> tuple[str, ...]:
    """The lock files the tool server opens, home-relative, in the locks folder it writes in
    (:func:`_tool_server_folders`), while the launches wrapped now start it
    (:func:`serving_tools`), for the home view to show in the home in use alone
    (``sandbox.home_view_files_in_use``): a lock is opened to read and to write
    (``durability.home_paths.open_lock``), so a lock in a folder the sandbox writes in and does
    not show is not taken. Today one: the skills library's (``skills.loader.hold_library``). The
    folder holds the other jobs' locks and the workflows' claims too (``workflows.leases``),
    which are not named here. ``()`` otherwise, and for a locks folder that is not one entry at
    the top of the home in use."""
    if not _TOOL_SERVER.get():
        return ()
    from personalclaw.concurrency import LOCKS_DIR_NAME, lock_name
    from personalclaw.config.loader import config_dir
    from personalclaw.skills.loader import _LIBRARY_LOCK

    if _in_home(str(config_dir() / LOCKS_DIR_NAME)) != LOCKS_DIR_NAME:
        return ()
    return (os.path.join(LOCKS_DIR_NAME, lock_name(_LIBRARY_LOCK)),)


def _locks_place() -> str:
    """The locks folder of the home in use, home-relative, as :func:`_tool_server_folders` names
    it; ``""`` when it is not inside the home. macOS writes none of it (:func:`seatbelt_rules`)
    but the data of each lock file :func:`lock_files_shown` gives."""
    from personalclaw.concurrency import LOCKS_DIR_NAME
    from personalclaw.config.loader import config_dir

    return _in_home(str(config_dir() / LOCKS_DIR_NAME))


def _in_locks(place: str, locks: str) -> bool:
    """Whether *place*, home-relative, is the locks folder *locks* or is in it, folded as the home
    view folds names. The locks folder is one of the tool server's (:func:`_tool_server_folders`),
    and of it macOS writes nothing but the data of the lock files (:func:`seatbelt_rules`)."""
    from personalclaw.path_form import folded

    if not locks:
        return False
    at, folder = folded(place), folded(locks)
    return at == folder or at.startswith(folder + "/")


#: How a lock file the home view shows alone is made before a launch, as the Linux launcher makes
#: it (``sandbox_launcher._show_files_alone``): new, never through a link at its name.
_MADE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC


def lock_files_shown() -> tuple[str, ...]:
    """macOS: the lock files the home in use alone shows a launch
    (``sandbox.home_view_files_in_use``), home-relative, each made before the launch when it is
    not there, as the Linux launcher makes it (``sandbox_launcher._show_files_alone``): in its
    folder, reached one name at a time through no link (:func:`_open_folder_no_links`), by that
    folder's descriptor, new (``O_CREAT | O_EXCL | O_NOFOLLOW``), 0600. Only one that is then a
    regular file with one name is given, to read (``sandbox._home_view_rules``) and to write its
    data (:func:`seatbelt_rules`); any other is given neither, so the tool server's take of it
    fails, closed. ``()`` outside :func:`serving_tools`, where none is shown and none is made.

    Not shared with the Linux launcher: its helpers are the text the launch runs
    (``sandbox_launcher._LAUNCHER_HELPERS``), not a module this process imports."""
    from personalclaw.sandbox import _owner_only_home, home_view_files_in_use

    home = _owner_only_home()[0]
    if not home:
        return ()
    shown: list[str] = []
    for file in home_view_files_in_use():
        top, _, name = file.partition(os.sep)
        if not top or not name or os.sep in name:
            continue
        held = _open_folder_no_links(os.path.join(home, top))
        if held is None:
            continue
        try:
            with contextlib.suppress(OSError):
                os.close(os.open(name, _MADE, 0o600, dir_fd=held))
            try:
                st = os.stat(name, dir_fd=held, follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
                shown.append(file)
        finally:
            os.close(held)
    return tuple(shown)


def _open_folder_no_links(path: str) -> int | None:
    """A descriptor on the folder at *path*, an absolute path, opened one name at a time from the
    root, each in the folder the one before it opened and none followed if it is a link, as the
    Linux launcher walks (``sandbox_launcher._open_no_links``). ``None``, and no descriptor left
    open, when a name is empty, ``.`` or ``..``, a link, not a folder or not there."""
    names = path.split(os.sep)[1:]
    if not os.path.isabs(path) or any(name in ("", ".", "..") for name in names):
        return None
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(os.sep, flags)
    except OSError:
        return None
    for name in names:
        try:
            opened = os.open(name, flags, dir_fd=fd)
        except OSError:
            return None
        finally:
            os.close(fd)
        fd = opened
    return fd


def _in_home(path: str) -> str:
    """*path* relative to the home in use, both real; ``""`` when it is not inside it."""
    from personalclaw.sandbox import _owner_only_home

    home = _owner_only_home()[0]
    real = os.path.realpath(path)
    if not home or not real.startswith(home + os.sep):
        return ""
    return os.path.relpath(real, home)


def _granted(home: str) -> list[str]:
    """The paths :func:`granting` names that are an app's data folder in *home* (real),
    home-relative."""
    from personalclaw.apps.manager import apps_dir

    apps = _in_home(str(apps_dir()))
    out: list[str] = []
    for path in _GRANTED.get():
        rel = os.path.relpath(os.path.realpath(path), home)
        parts = rel.split(os.sep)
        if apps and len(parts) == 3 and parts[0] == apps and parts[2] == APP_DATA:
            out.append(rel)
    return out


def _any_case(text: str) -> str:
    """*text* as a Seatbelt regex that matches it in any case of its letters."""
    from personalclaw.sandbox import _seatbelt_literal

    return "".join(
        f"[{c.lower()}{c.upper()}]" if c.isascii() and c.isalpha() else _seatbelt_literal(c)
        for c in text
    )


def _allow(home: str, place: str) -> str:
    """The rule that lets a sandboxed process write *place* (home-relative, each ``*`` any one
    name) in *home*, and all in it, spelled exactly."""
    from personalclaw.sandbox import _seatbelt_literal

    if "*" not in place:
        target = os.path.join(home, place).replace('"', '\\"')
        return f'(allow {WRITE_OPS} (subpath "{target}"))'
    parts = "/".join("[^/]+" if p == "*" else _seatbelt_literal(p) for p in place.split("/"))
    return f'(allow {WRITE_OPS} (regex #"^{_seatbelt_literal(home + os.sep)}{parts}(/.*)?$"))'


def seatbelt_rules(scratch: str, files: tuple[str, ...] | None = None) -> list[str]:
    """macOS: under each home the security log is fenced for, in both spellings of each and in
    any case of its letters, nothing is written, linked or cloned but in the home in use's
    :func:`home_writes`, the run's own temp folder *scratch* and an app data folder the launch is
    granted (:func:`granting`); and no app's key file (``apps.app_secret``) is read, nor, outside
    :func:`serving_tools`, the internal credential (``owner_only.INTERNAL_SECRET``). They follow
    the home view's rules and come before the ones that refuse a write in a place written here
    (the memory fence, a loop's records, the security log's), which still win: of two rules that
    match, the later one does. Of the locks folder (:func:`_locks_place`), which the tool server's
    start makes and the Linux launcher shows only the lock files of, nothing is written but the
    data of each lock file *files* names (:func:`lock_files_shown` when ``None``), in the home in
    use alone (:data:`LOCK_OPS`): a write place that is the locks folder, or is in it, gets no
    rule of its own (:func:`_in_locks`). The folder a launch keeps its CLI's
    state in (:func:`_state_folder`), which the home view leaves out, is read as well as written."""
    from personalclaw.apps.app_secret import APP_SECRET_FILENAME
    from personalclaw.apps.manager import apps_dir
    from personalclaw.owner_only import INTERNAL_SECRET, audit_homes
    from personalclaw.sandbox import _owner_only_home

    active = _owner_only_home()[0]
    apps = _in_home(str(apps_dir()))
    denies: list[str] = []
    allows: list[str] = []
    keys: list[str] = []
    shown = lock_files_shown() if files is None else files
    locks = _locks_place()
    for home in audit_homes():
        for spelling in dict.fromkeys((os.path.abspath(home), os.path.realpath(home))):
            denies.append(f'(deny {WRITE_OPS} (regex #"^{_any_case(spelling + os.sep)}"))')
            if apps:
                folder = _any_case(os.path.join(spelling, apps) + os.sep)
                key = f"^{folder}[^/]+/{_any_case(APP_SECRET_FILENAME)}$"
                keys.append(f'(deny file-read* file-link file-clone (regex #"{key}"))')
            if not _TOOL_SERVER.get():
                secret = f"^{_any_case(os.path.join(spelling, INTERNAL_SECRET))}$"
                keys.append(f'(deny file-read* file-link file-clone (regex #"{secret}"))')
            if active and os.path.realpath(home) == active:
                kept = (p for p in home_writes() if not _in_locks(p, locks))
                places = (*kept, *_granted(active))
                allows += [_allow(spelling, place) for place in places]
                if state := _state_folder():
                    target = os.path.join(spelling, state).replace('"', '\\"')
                    allows.append(f'(allow file-read* (subpath "{target}"))')
                for file in shown:
                    target = os.path.join(spelling, file).replace('"', '\\"')
                    allows.append(f'(allow {LOCK_OPS} (literal "{target}"))')
    for own in dict.fromkeys((scratch, os.path.realpath(scratch)) if scratch else ()):
        quoted = own.replace('"', '\\"')
        allows.append(f'(allow {WRITE_OPS} (subpath "{quoted}"))')
    return denies + allows + keys


def _names(folder: str) -> list[str]:
    """The names in *folder*, sorted; none when it cannot be listed."""
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def _there(home: str, place: str) -> list[str]:
    """The paths in *home* (real) that *place* names (each ``*`` any one name) that are there now,
    each reached through no link."""
    found = [home]
    for part in place.split("/"):
        found = [os.path.join(d, n) for d in found for n in (_names(d) if part == "*" else [part])]
        found = [p for p in found if os.path.lexists(p) and os.path.realpath(p) == p]
    return found


def _bound(place: str) -> str:
    """The folders the Linux launcher binds back writable for *place*: those whose entries it
    names when it ends in any one name, so an entry made there after the launch is written too,
    as macOS lets it be; else *place* itself."""
    return place[: -len("/*")] if place.endswith("/*") else place


def linux_launch() -> str:
    """What the Linux launcher holds of these, as the JSON of three lists of real paths: the folders
    in the home in use it binds back writable for each place of :func:`home_writes` and each
    granted app data folder (:func:`_bound`) that are there now, and the files it hides that are
    there now, in each home the security log is fenced for: each app's key file, and outside
    :func:`serving_tools` the internal credential (``owner_only.INTERNAL_SECRET``). The third is the
    folder a launch keeps its CLI's state in, shown to it alone (:func:`_state_folder`)."""
    from personalclaw.apps.app_secret import APP_SECRET_FILENAME
    from personalclaw.apps.manager import apps_dir
    from personalclaw.owner_only import INTERNAL_SECRET, audit_homes
    from personalclaw.sandbox import _owner_only_home

    home = _owner_only_home()[0]
    if not home:
        return json.dumps([[], [], []])
    places = (*home_writes(), *_granted(home))
    bound = (path for place in places for path in _there(home, _bound(place)))
    writes = dict.fromkeys(path for path in bound if os.path.isdir(path))
    apps = _in_home(str(apps_dir()))
    names = [f"{apps}/*/{APP_SECRET_FILENAME}"] if apps else []
    if not _TOOL_SERVER.get():
        names.append(INTERNAL_SECRET)
    homes = dict.fromkeys(os.path.realpath(each) for each in audit_homes())
    found = (path for each in homes for name in names for path in _there(each, name))
    hides = dict.fromkeys(path for path in found if os.path.isfile(path))
    state = _state_folder()
    return json.dumps([sorted(writes), list(hides), [os.path.join(home, state)] if state else []])
