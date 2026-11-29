"""Calendars an app supplies (#3860): the ``calendar`` provider type's contract and registry.

An app adds calendars the agent reads beside the ``.ics`` files the owner shares
(:mod:`personalclaw.calendar_files`). It implements :class:`CalendarProvider`, imported from
``personalclaw.sdk.calendar``; ``providers/registry.py::CalendarTypeHandler`` registers it here,
and the ``calendar_events`` tool reads every calendar registered. A calendar capability starts
switched off: the owner turning it on is their yes to the agent reading its events.

Each calendar says where it comes from and when it last synced (:class:`CalendarInfo`), so an
answer never passes a stale calendar off as current, and an event is identified as an ``.ics``
occurrence is: its ``uid`` and its start in UTC (:meth:`CalendarEvent.occurrence_id`).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime, timezone

Moment = date | datetime


@dataclass(frozen=True)
class CalendarInfo:
    """One calendar an app supplies.

    ``source`` says where its events come from as the owner reads it (``"Google Calendar ·
    work@example.com"``); ``last_synced`` is when its events were last read there successfully,
    time-zone aware, ``None`` before the first; ``last_error`` says why the latest sync failed,
    ``""`` when it did not."""

    id: str
    name: str
    source: str
    last_synced: datetime | None = None
    last_error: str = ""


@dataclass(frozen=True)
class CalendarEvent:
    """One occurrence of an event, its repeats already expanded.

    ``start`` and ``end`` are time-zone aware datetimes, or dates for an all-day event (the end
    the day after its last, as in iCalendar), both of one kind: an event is all-day exactly when
    they are dates, so nothing else says it. ``recurrence`` says how it repeats, in words
    (``"repeats weekly"``), ``""`` for a single one; ``timezone`` is the zone it is kept in."""

    uid: str
    calendar: str
    title: str
    start: Moment
    end: Moment
    location: str = ""
    notes: str = ""
    recurrence: str = ""
    timezone: str = ""

    @property
    def occurrence_id(self) -> str:
        """This occurrence's id, stable across calls: the event's ``uid`` and its start in UTC."""
        return occurrence_id(self.uid, self.start)


def occurrence_id(uid: str, start: Moment) -> str:
    """An occurrence's id: *uid* and *start* in UTC (a date as it is), for a calendar file's
    events and an app's alike."""
    if isinstance(start, datetime):
        when = start.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    else:
        when = start.strftime("%Y%m%d")
    return f"{uid}@{when}"


class CalendarProvider(ABC):
    """An app's calendars (``calendar`` provider type), read and never written.

    Its methods are awaited on PersonalClaw's event loop, so they never block it: network and file
    reads are awaited (or run in a thread), never made synchronously. The ``calendar_events`` tool
    waits on each call for a few seconds, then lists the app's calendars as not read."""

    @property
    @abstractmethod
    def name(self) -> str:
        """The provider's name, unique among the calendars registered."""

    @abstractmethod
    async def list_calendars(self) -> list[CalendarInfo]:
        """Every calendar this provider supplies, with its source and its last good sync."""

    @abstractmethod
    async def events(
        self, start: datetime, end: datetime, calendars: list[str] | None = None
    ) -> list[CalendarEvent]:
        """The occurrences from *start* to *end* (aware datetimes), in *calendars* (ids) or all."""


@dataclass(frozen=True)
class _Supplied:
    """A registered calendar provider, the app that supplied it as its manifest names it, and
    the key of the capability that registered it (``""`` for one core registers)."""

    provider: CalendarProvider
    app: str = ""
    owner: str = ""


#: The registry: a flat dict keyed by the name a provider is registered as. An app's provider is
#: registered as ``<app-id>/<its name>`` (``providers/registry.py::CalendarTypeHandler``), so its
#: name is its app's identity and never the app's own claim alone.
_CALENDARS: dict[str, _Supplied] = {}


class CalendarNameTaken(ValueError):
    """A calendar provider's name is registered already, by another app or capability."""


def register_calendar_provider(
    provider: CalendarProvider, *, name: str = "", app: str = "", owner: str = ""
) -> None:
    """Register *provider* as *name* (its own ``name`` when none is given), supplied by *app* (its
    display name) and registered by *owner* (the capability's key). A name another owner
    registered is refused with a plain reason, never replaced: one capability cannot take over
    another's calendars. The same owner registering again replaces its own."""
    key = name or provider.name
    held = _CALENDARS.get(key)
    if held is not None and held.owner != owner:
        raise CalendarNameTaken(
            f"a calendar provider named {key!r} is registered already"
            + (f", by {held.app}" if held.app else "")
        )
    _CALENDARS[key] = _Supplied(provider, app=app, owner=owner)


def unregister_calendar_provider(name: str, *, owner: str | None = None) -> None:
    """Remove the provider registered as *name*; with *owner*, only when that owner registered
    it, so an app leaving never removes another's calendars."""
    held = _CALENDARS.get(name)
    if held is not None and (owner is None or held.owner == owner):
        del _CALENDARS[name]


def calendar_providers() -> list[CalendarProvider]:
    """The calendar providers registered now, by the name each is registered as."""
    return [_CALENDARS[name].provider for name in sorted(_CALENDARS)]


def registered_calendars() -> list[tuple[str, CalendarProvider, str]]:
    """Each calendar provider registered now: the name it is registered as, the provider, and
    the display name of the app that supplied it (``""`` for one no app supplied), by name."""
    return [(name, _CALENDARS[name].provider, _CALENDARS[name].app) for name in sorted(_CALENDARS)]


def clear_calendar_providers() -> None:
    """Test hook. The registry is process-global, so a test that registers must restore."""
    _CALENDARS.clear()
