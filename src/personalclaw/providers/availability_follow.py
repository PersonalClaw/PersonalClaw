"""The provider registry follows the availability board (#3843).

A capability the board measures ``unavailable`` on this machine cannot act, so it is not left
built and callable: the board's answer is the one place that decides it, and the registry follows
it. The board knows nothing of the registry; the gateway subscribes this follower to it at boot
(``dashboard.lifecycle_hooks``).

* **UNAVAILABLE** for a built capability tears it down at once, through the owner's own switch-off
  path (``ProviderRegistry.disable``: what needs it goes first, a connection nothing else needs
  stops, its instance's ``stop()`` runs), and its switch is kept. It reads ``unavailable`` with
  its repair (Check again), and a capability measured unavailable before it is built is not
  built (``ProviderRegistry._enable_one``).
* **AVAILABLE** builds again each capability of that provider that is switched on and waiting
  only on the board, once the board has read AVAILABLE for a settling interval
  (:data:`SETTLE_SECS`, doubled after each flip back to unavailable up to
  :data:`MAX_SETTLE_SECS`), so a check that flips does not tear down and rebuild over and over.
  An owner's "Check again" (:meth:`AvailabilityFollower.asked`) is not a flip: its answer builds
  at once.
* **UNKNOWN** (the check failed, timed out or said nothing) and **CHECKING** change nothing.

The teardowns and builds run off the loop, one app at a time, as the switch routes' do.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING, Any

from personalclaw.providers.availability import AVAILABLE, UNAVAILABLE, Availability

if TYPE_CHECKING:
    from personalclaw.providers.registry import RegisteredProvider

logger = logging.getLogger(__name__)

#: How long the board must read AVAILABLE before a capability torn down for UNAVAILABLE is built
#: again: one re-measure that comes back the other way inside it cancels the build.
SETTLE_SECS = 60.0
#: The longest a capability whose check keeps flipping waits for a build.
MAX_SETTLE_SECS = 30 * 60.0
#: A flip older than this no longer lengthens the wait.
FLIP_MEMORY_SECS = 60 * 60.0

_Key = tuple[str, "str | None"]  # (app name, provider implementation; None for the whole app)


class AvailabilityFollower:
    """Tears down what the board measures unavailable and builds it again once it settles."""

    def __init__(
        self, *, settle_secs: float = SETTLE_SECS, max_settle_secs: float = MAX_SETTLE_SECS
    ) -> None:
        self._settle = settle_secs
        self._max = max_settle_secs
        self._last: dict[_Key, str] = {}
        self._flips: dict[_Key, list[float]] = {}
        self._timers: dict[_Key, asyncio.TimerHandle] = {}
        self._asked: set[str] = set()
        self._chains: dict[str, asyncio.Task[None]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self.builds = 0  # how many capabilities it built again (the flapping row reads it)

    # ── what the board says ─────────────────────────────────────────────

    def on_answer(self, name: str, implementation: str | None, answer: Availability) -> None:
        """One measured answer about *name*'s provider *implementation* (``None``: the whole
        app). Called on the loop by the board as the answer is recorded."""
        key = (name, implementation)
        before = self._last.get(key)
        if answer.state == UNAVAILABLE:
            self._cancel(key)
            if before == AVAILABLE and name not in self._asked:
                self._flipped(key)
            self._last[key] = UNAVAILABLE
            self._asked.discard(name)
            self._run(name, self._tear_down, name, implementation)
        elif answer.state == AVAILABLE:
            self._last[key] = AVAILABLE
            if name in self._asked:
                self._asked.discard(name)
                self._cancel(key)
                self._run(name, self._build_waiting, name, implementation)
            elif key not in self._timers:
                self._arm(key)
        # UNKNOWN and CHECKING: the check failed or has not answered, which says nothing about
        # the machine, so whatever is built stays built and whatever waits keeps waiting.

    def asked(self, name: str) -> None:
        """The owner asked to measure *name* again ("Check again"): its next AVAILABLE builds
        at once, and an UNAVAILABLE is not counted as a flip."""
        self._asked.add(name)

    def settle_for(self, key: _Key) -> float:
        """How long *key* must read AVAILABLE before a build: doubled for each recent flip."""
        now = time.monotonic()
        recent = [t for t in self._flips.get(key, []) if now - t < FLIP_MEMORY_SECS]
        self._flips[key] = recent
        return min(self._settle * (2 ** len(recent)), self._max)

    async def idle(self) -> None:
        """Wait for every teardown and build started, one started while this waits included
        (tests; the gateway's stop): for the tasks, never for their set to empty, which spun on
        one that had just finished (``cancellation.settle``)."""
        from personalclaw.cancellation import settle

        await settle(self._tasks)

    def shutdown(self) -> None:
        for timer in self._timers.values():
            timer.cancel()
        self._timers.clear()

    # ── the timers ──────────────────────────────────────────────────────

    def _flipped(self, key: _Key) -> None:
        self._flips.setdefault(key, []).append(time.monotonic())

    def _cancel(self, key: _Key) -> None:
        timer = self._timers.pop(key, None)
        if timer is not None:
            timer.cancel()

    def _arm(self, key: _Key) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._timers[key] = loop.call_later(self.settle_for(key), self._settled, key)

    def _settled(self, key: _Key) -> None:
        self._timers.pop(key, None)
        if self._last.get(key) == AVAILABLE:
            self._run(key[0], self._build_waiting, *key)

    def _run(self, name: str, fn: Any, *args: Any) -> None:
        """Run *fn* off the loop after whatever this follower already started for *name*."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            fn(*args)
            return
        before = self._chains.get(name)

        async def step() -> None:
            if before is not None:
                with contextlib.suppress(Exception):
                    await before
            try:
                built = await asyncio.to_thread(fn, *args)
                if built:
                    from personalclaw.providers.routes import settle_provider_change

                    await settle_provider_change()
            except Exception:
                logger.exception("following the availability of %s failed", name)

        task = loop.create_task(step())
        self._chains[name] = task
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # ── the registry ────────────────────────────────────────────────────

    def _tear_down(self, name: str, implementation: str | None) -> bool:
        """Switch off, as the owner's switch-off does but keeping the switch, each built
        capability of *name* the answer is about."""
        from personalclaw.apps.manager import record_lock
        from personalclaw.providers.registry import get_provider_registry

        registry = get_provider_registry()
        changed = False
        with record_lock(name):
            for rec in _records(name, implementation):
                if rec.enabled and rec.capability:
                    registry.disable(name, rec.capability)
                    rec.error, rec.needs_setup = "", False
                    logger.info("Took %s down: the board measures it unavailable", rec.key)
                    changed = True
        return changed

    def _build_waiting(self, name: str, implementation: str | None) -> bool:
        """Build each capability of *name* the answer is about that is switched on and waits
        only on the board: not built, with no failure, need or setting of its own."""
        from personalclaw.apps import app_manager, capability_switches
        from personalclaw.apps.manager import _read_installed, record_lock
        from personalclaw.apps.provider_config import NO_SWITCH_TYPES
        from personalclaw.providers.registry import get_provider_registry

        registry = get_provider_registry()
        built = False
        with record_lock(name):
            meta = _read_installed(name)
            if meta is None or not meta.enabled or app_manager.enable_refusal(name):
                return False

            def switched_on(cid: str) -> bool:
                return capability_switches.is_on(meta, cid) and capability_switches.readable(
                    meta, cid
                )

            for rec in _records(name, implementation):
                if rec.enabled or not rec.capability or rec.error or rec.needs_setup:
                    continue
                if rec.provider_config.type in NO_SWITCH_TYPES:
                    # A connection has no switch: it comes back for what is switched on and waits
                    # on it, and the first of those built starts it (as `retry` does).
                    waiting = [
                        other.capability
                        for other in registry.list_for_app(name)
                        if rec.capability in other.provider_config.needs
                        and other.capability
                        and not other.enabled
                        and switched_on(other.capability)
                    ]
                    for cid in waiting:
                        if registry.enable(name, cid):
                            self.builds += 1
                            built = True
                    continue
                if rec.blocked or not switched_on(rec.capability):
                    continue  # a blocked one comes back with its need (`_start_waiting`)
                if registry.enable(name, rec.capability):
                    self.builds += 1
                    built = True
        return built


def _records(name: str, implementation: str | None) -> list[RegisteredProvider]:
    from personalclaw.providers.registry import get_provider_registry

    return [
        rec
        for rec in get_provider_registry().list_for_app(name)
        if implementation is None or rec.provider_config.implementation == implementation
    ]


_follower: AvailabilityFollower | None = None


def get_follower() -> AvailabilityFollower:
    global _follower  # noqa: PLW0603 — one follower for the process, as one board
    if _follower is None:
        _follower = AvailabilityFollower()
    return _follower


def reset_follower() -> None:
    """Forget the follower (tests)."""
    global _follower  # noqa: PLW0603
    if _follower is not None:
        _follower.shutdown()
    _follower = None
