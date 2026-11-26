"""Which code in this process is an app's — and how to take all of it back out.

An installed app's Python runs inside the gateway: the loader imports its modules, and that code
registers things into core's process-wide registries — a model type, a catalog, a callback, a
sidecar runner. Unloading an app has to take every one of those back. Otherwise the version it
replaced keeps answering from a registry long after its files are gone, and the next import of
the new version is refused as a duplicate (a model type's ``register_type`` is strict, and every
shipped model app swallows that refusal).

Six calls:

* :func:`claim` — the loader names the directory an app's code runs from, before running any of
  it.
* :func:`keep` — a process-wide registry records how to take an entry back at the moment it
  stores one. The entry is the app's when the app's code made the call: walking out from the
  registry, the app's code is reached before any module body that is not the app's. So a core
  module that registers its own provider type while it is being imported stays core's, even when
  it was the app's import that pulled it in.
* :func:`building` — core builds one capability of an app (#3843): what the app's code registers
  while its factory runs is that capability's. A module body the build imports is still the
  app's, whichever capability's build ran it first, since the module is not imported again when
  the capability comes back.
* :func:`owned` — whose registration the current call is making, ``(app, capability)``, for a
  registry whose readers act on an entry only while its capability runs (the media scanners).
* :func:`held` — why such an entry does not act now, as the app platform answers it
  (:func:`set_refusal`): a model type, a catalog. With no answer set, every entry acts.
* :func:`release_capability` — every entry one capability's build registered is taken back
  (newest first), when it is switched off or its build fails; the app's own and its other
  capabilities' stay.
* :func:`release` — every entry the app's code registered is taken back (newest first), every
  module loaded from its directory leaves ``sys.modules``, and what Python cannot take back
  in-process is returned as the reasons a restart is needed.
* :func:`alone` — a block of one app's code runs with no other app's modules in
  ``sys.modules``, for a process that runs one app's code after another (``personalclaw setup``
  and ``doctor``).

And one question: :func:`loaded_app` — whose loaded code a file is, which is how the gateway's log
tells an app's records from a library's (:mod:`personalclaw.log_sinks`).

Every module of the process is read through :mod:`personalclaw.loaded_modules`, which runs none
of its code: a library's module may answer an attribute read with anything, or raise, and one such
module must not hold every app in the gateway.

Deliberately standard-library only: the registries that call :func:`keep` sit below the app
platform, and must be able to import this without importing it.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import importlib
import importlib.machinery
import logging
import os
import sys
import threading
import time
import types
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from personalclaw import loaded_modules

logger = logging.getLogger(__name__)

_lock = threading.RLock()
#: A directory an app's code is loaded from (with a trailing separator) → the app.
_roots: dict[str, str] = {}
#: The app → how to take back each registration its code made, oldest first, each with the
#: capability whose build made it (``""``: the app's own).
_undo: dict[str, list[tuple[str, Callable[[], None]]]] = {}
#: How the app platform says why a registration does not act now (:func:`held`), or ``None``
#: before it is loaded, when every registration acts as before the capability switches.
_refusal: Callable[..., str] | None = None
#: The capability core is building now (:func:`building`): the app, the capability, and the frame
#: of the ``with`` that builds it, which is where a walk out from a registration stops.
_building: contextvars.ContextVar[tuple[str, str, types.FrameType] | None] = contextvars.ContextVar(
    "app_code_building", default=None
)
#: The app → the modules its earlier :func:`alone` blocks loaded, set aside by name until its
#: next block.
_parked: dict[str, dict[str, Any]] = {}
#: The apps :func:`release` took out and no :func:`claim` has brought back.
_released: set[str] = set()
#: ``(directory with a trailing separator, app)`` for every app whose code is loaded now: what
#: :func:`loaded_app` reads. Replaced whole, never changed in place, so it is read without the
#: lock — by the log's filter, on every record, from whichever thread logged it.
_loaded: tuple[tuple[str, str], ...] = ()

#: How many times, and how far apart, a thread must be seen running an app's code before it
#: counts as left running. A thread passing through the app's code for a moment (the event
#: loop finishing a receiver's stop) is not one the owner has to restart the gateway for.
_THREAD_SAMPLES = 3
_THREAD_SAMPLE_GAP_SECS = 0.05


def claim(app: str, root: Path) -> None:
    """The code under *root* is *app*'s. Called by the loader before it runs any of it."""
    with _lock:
        for path in {str(root), str(root.resolve())}:
            _roots[os.path.join(path, "")] = app
        _released.discard(app)
        _refresh_loaded()


def _refresh_loaded() -> None:
    """Rebuild :data:`_loaded` from the claimed directories. Called with the lock held."""
    global _loaded  # noqa: PLW0603 — replaced whole, for readers that take no lock
    _loaded = tuple((prefix, app) for prefix, app in _roots.items() if app not in _released)


def loaded_app(path: str) -> str | None:
    """The app whose loaded code *path* is: a file under a directory a load claimed for it,
    and not released since. ``None`` for core's own files, a library's, and an unloaded app's."""
    for prefix, app in _loaded:
        if path.startswith(prefix):
            return app
    return None


def roots(app: str) -> tuple[str, ...]:
    """The directories claimed as *app*'s code, each ending in a separator."""
    with _lock:
        return tuple(prefix for prefix, owner_ in _roots.items() if owner_ == app)


def owner() -> str | None:
    """The app whose code made the current call, or ``None`` when core made it.

    Walks out from the caller: the first frame running an app's code names the app; the first
    module body that is not an app's (a core module registering its own entries at import)
    means core. Core's own functions on the way are passed through.
    """
    with _lock:
        roots = tuple(_roots.items())
    if not roots:
        return None
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None:
        code = frame.f_code
        for prefix, app in roots:
            if code.co_filename.startswith(prefix):
                return app
        if code.co_name == "<module>":
            return None
        frame = frame.f_back
    return None


def keep(undo: Callable[[], None]) -> None:
    """Record how to take back the registration the caller is making — if app code made it.

    A no-op for core's own registrations. *undo* must be safe to run once the registry holds
    something newer under the same key (take back only what it recorded).
    """
    held = owned()
    if held is None:
        return
    with _lock:
        _undo.setdefault(held[0], []).append((held[1], undo))


def set_refusal(refusal: Callable[..., str]) -> None:
    """The app platform's answer for :func:`held`: ``refusal(app, capability, kind=...,
    provider_type=...)`` is why a registration that app's code made does not act now, or ``""``."""
    global _refusal  # noqa: PLW0603 — one answer for the process
    _refusal = refusal


def held(owner: tuple[str, str] | None, *, kind: str = "", provider_type: str = "") -> str:
    """Why a registration *owner* made (:func:`owned`) does not act now, or ``""`` when it does.

    Core's own registrations always act. *kind* and *provider_type* say what the registration
    serves (``chat`` for a model type, ``image_gen`` for a media catalog, and the provider type it
    is), so the app platform can tell which capability it belongs to. An answer that cannot be
    read holds it, as switches that cannot be read run nothing."""
    if owner is None or _refusal is None:
        return ""
    try:
        return _refusal(owner[0], owner[1], kind=kind, provider_type=provider_type)
    except Exception:  # noqa: BLE001 — held, and said, rather than acting unasked
        logger.warning(
            "app %s: its capabilities' states could not be read", owner[0], exc_info=True
        )
        return f"{owner[0]}'s capabilities' states couldn't be read."


def owned() -> tuple[str, str] | None:
    """Whose registration the current call is making: ``(app, capability)``, with ``""`` for
    the app's own (made as its modules loaded, or outside a build), or ``None`` when core makes
    it. :func:`keep` records the same owner for the take-back."""
    app = owner()
    if app is None:
        return None
    return app, _built_by(app)


def _built_by(app: str) -> str:
    """The capability of *app* whose build is making the current call, or ``""`` for the app's
    own: no build of *app*'s is running, or the walk out from the call meets a module body before
    the build's frame (an import the build set off), or never meets that frame (a thread or task
    the build left behind)."""
    held = _building.get()
    if held is None or held[0] != app:
        return ""
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None:
        if frame is held[2]:
            return held[1]
        if frame.f_code.co_name == "<module>":
            return ""
        frame = frame.f_back
    return ""


class _Building:
    """The block that builds one capability (:func:`building`)."""

    def __init__(self, app: str, capability: str) -> None:
        self._held = (app, capability)
        self._token: contextvars.Token[tuple[str, str, types.FrameType] | None] | None = None

    def __enter__(self) -> None:
        if self._held[1]:
            self._token = _building.set((*self._held, sys._getframe(1)))

    def __exit__(self, *exc: object) -> None:
        if self._token is not None:
            _building.reset(self._token)
            self._token = None


def building(app: str, capability: str) -> _Building:
    """A ``with`` block in which core builds *capability* of *app*: what the app's code registers
    in it, outside a module body, is the capability's (:func:`release_capability`). An empty
    *capability* (a record that names none) leaves every registration the app's."""
    return _Building(app, capability)


def release_capability(app: str, capability: str) -> int:
    """Take back every entry *capability*'s builds registered, newest first, and say how many.

    Its switch went off, or its build failed part way: what it registered must not stay
    resolving (an agent runtime's ``acp:<cli>`` entry, a catalog). The app's own registrations
    and its other capabilities' stay until :func:`release`."""
    if not capability:
        return 0
    with _lock:
        entries = _undo.get(app, [])
        mine = [undo for owner_, undo in entries if owner_ == capability]
        if mine:
            _undo[app] = [entry for entry in entries if entry[0] != capability]
    for take_back in reversed(mine):
        try:
            take_back()
        except Exception:  # noqa: BLE001 — one registry's failure must not strand the rest
            logger.warning(
                "app %s: taking back one of %s's registrations failed",
                app,
                capability,
                exc_info=True,
            )
    return len(mine)


@dataclass
class Released:
    """What :func:`release` took out of the process, and what it could not."""

    modules: list[str] = field(default_factory=list)
    #: Sentences, each one reason the app's previous code is still in the process.
    left_running: list[str] = field(default_factory=list)


def release(app: str) -> Released:
    """Take back everything *app*'s code registered and unload every module it loaded.

    What cannot be taken back is reported, not hidden: a compiled extension module (Python has
    no way to unload one), a thread still running the app's code, and a coroutine of its code
    that is still suspended (a task it started and never stopped).
    """
    with _lock:
        undo = _undo.pop(app, [])
        prefixes = tuple(p for p, a in _roots.items() if a == app)
        _parked.pop(app, None)
        _released.add(app)
        _refresh_loaded()
    for _capability, take_back in reversed(undo):
        try:
            take_back()
        except Exception:  # noqa: BLE001 — one registry's failure must not strand the rest
            logger.warning(
                "app %s: taking back one of its registrations failed", app, exc_info=True
            )
    out = Released()
    if not prefixes:
        return out
    compiled: list[str] = []
    for name, module in loaded_modules.snapshot():
        origin = _origin(module, prefixes)
        if origin is None:
            continue
        loaded_modules.forget(name, module)
        out.modules.append(name)
        _drop_bytecode(module)
        if origin.endswith(tuple(importlib.machinery.EXTENSION_SUFFIXES)):
            compiled.append(os.path.basename(origin))
    for key in sys.path_importer_cache.copy():  # one copy: another thread's import adds to it
        if type(key) is str and _under(os.path.join(key, ""), prefixes):
            sys.path_importer_cache.pop(key, None)
    importlib.invalidate_caches()
    if compiled:
        out.left_running.append(
            f"it loaded compiled Python code ({', '.join(sorted(compiled))}), which Python "
            "cannot unload"
        )
    threads = _threads_running(prefixes)
    if threads:
        out.left_running.append(
            "a thread its previous version started is still running "
            f"({', '.join(sorted(threads))})"
        )
    tasks = _coroutines_suspended_in(prefixes)
    if tasks:
        out.left_running.append(
            "a task its previous version started is still running " f"({', '.join(sorted(tasks))})"
        )
    return out


@contextlib.contextmanager
def alone(app: str) -> Iterator[None]:
    """Run a block of *app*'s code with no other app's modules in ``sys.modules``.

    An app's modules import each other by top-level name (``from provider import …``), and many
    apps ship a module of the same name: every provider app has a ``provider.py``. A process that
    runs one app's code after another — ``personalclaw setup`` and ``doctor`` run each app's step
    in turn — found the first app's module under that name when the second app imported it, and
    ran the second app's step with the first app's code. For the block, every module loaded from
    another app's directory is set aside, and the ones *app*'s own earlier blocks loaded are put
    back; after it, *app*'s are set aside in turn and the others put back as they were.

    Not for the gateway, where every app's code runs at once and a module set aside would be
    imported again, as a second copy, by the next app that asks for it.
    """
    with _lock:
        others = tuple(p for p, a in _roots.items() if a != app)
        mine = _parked.pop(app, {})
    hidden = {name: m for name, m in loaded_modules.snapshot() if _origin(m, others) is not None}
    for name, module in hidden.items():
        loaded_modules.forget(name, module)
    for name, module in mine.items():
        sys.modules.setdefault(name, module)
    try:
        yield
    finally:
        with _lock:
            own = tuple(p for p, a in _roots.items() if a == app)
            loaded = {n: m for n, m in loaded_modules.snapshot() if _origin(m, own) is not None}
            for name, module in loaded.items():
                loaded_modules.forget(name, module)
            _parked[app] = loaded
        for name, module in hidden.items():
            sys.modules.setdefault(name, module)


def _under(path: str, prefixes: tuple[str, ...]) -> bool:
    return path.startswith(prefixes)


def _drop_bytecode(module: Any) -> None:
    """Delete the bytecode Python cached for *module*'s file.

    Python accepts cached bytecode when the source's size and mtime, to the second, match what
    the cache recorded. The next version's file sits at the same path, so one of the same size
    written within the same second would run the old bytecode — and with a bytecode prefix
    (``PYTHONPYCACHEPREFIX``, which the test suite sets) the cache lives outside the app's tree
    and outlasts the swap. Measured: v2's one-line ``version.py`` imported as v1's.
    """
    cached = loaded_modules.recorded(module, "__cached__")
    if cached:
        try:
            os.unlink(cached)
        except OSError:
            pass


def _origin(module: object, prefixes: tuple[str, ...]) -> str | None:
    """Where *module* was loaded from if that is under *prefixes*, else ``None``.

    A namespace package has no file; it is the app's when one of its search locations is.
    """
    for location in loaded_modules.locations(module):
        if _under(os.path.join(location, ""), prefixes):
            return location
    return None


def _threads_running(prefixes: tuple[str, ...]) -> set[str]:
    """Threads (by name) seen running code from under *prefixes* on every sample."""
    me = threading.get_ident()
    seen: set[int] | None = None
    for sample in range(_THREAD_SAMPLES):
        if sample:
            time.sleep(_THREAD_SAMPLE_GAP_SECS)
        now: set[int] = set()
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            walker: types.FrameType | None = frame
            while walker is not None:
                if _under(walker.f_code.co_filename, prefixes):
                    now.add(ident)
                    break
                walker = walker.f_back
        seen = now if seen is None else seen & now
        if not seen:
            return set()
    names: dict[int | None, str] = {}
    for thread in threading.enumerate():
        try:
            names[thread.ident] = str(thread.name)
        except Exception:  # noqa: BLE001 — a thread class of a library's that cannot say it
            continue
    return {names.get(ident, f"thread {ident}") for ident in seen or ()}


def _live_tasks() -> list[asyncio.Task[Any]]:
    """Every task of every event loop in the process that has not finished.

    asyncio registers each task it schedules, on whatever loop, in one weak set (and an eager
    task, while it runs eagerly, in another), and :func:`asyncio.all_tasks` reads them a loop at a
    time. Read whole, they are every task the process can still run, whichever thread's loop holds
    it: a few hundred objects, where a walk of the heap reads every one the process holds. The
    two sets are asyncio's own, read as they are on the Pythons ``requires-python`` allows; a
    Python without them fails ``tests/test_app_code.py`` rather than counting nothing. When
    ``requires-python`` takes in 3.14, check them again: 3.14 changed how asyncio tracks tasks.
    """
    registry = asyncio.tasks
    tasks = [*registry._scheduled_tasks, *registry._eager_tasks]  # type: ignore[attr-defined]
    return [task for task in tasks if not task.done()]


def _coroutines_suspended_in(prefixes: tuple[str, ...]) -> set[str]:
    """Coroutines of code from under *prefixes* that a live task is waiting in.

    A task an app started and never stopped holds one: it is the app's previous code, waiting
    to run again. So does a task of core's that awaits a coroutine of the app's. Each live task's
    chain of awaits is followed from its coroutine down, and each coroutine of the app's in it
    counts. A coroutine of the app's that no live task waits in will not run again, and a task
    that finished holds nothing, so neither is counted. Only the live tasks are read
    (:func:`_live_tasks`), never the whole heap: what a release costs is the app's, not the
    process's.
    """
    found: set[str] = set()
    for task in _live_tasks():
        awaited: object = task.get_coro()
        seen = 0
        # The exact type, not `isinstance`: that reads `__class__`, which a proxy answers with
        # code of its own. A chain is short; the bound keeps a cycle from holding the release.
        while type(awaited) is types.CoroutineType and seen < 1000:
            seen += 1
            if awaited.cr_frame is not None and _under(awaited.cr_code.co_filename, prefixes):
                found.add(awaited.cr_code.co_qualname)
            awaited = awaited.cr_await
    return found
