"""The calendar provider conformance kit (#3860).

``assert_calendar_contract`` is the ``calendar`` provider type's contract, executable: what
``calendar_events`` relies on when it reads an app's calendars beside the owner's ``.ics``
files. An app's own suite calls it from ``personalclaw.sdk.calendar``. It asserts:

1. **identity**: a non-empty ``name``.
2. **calendars**: ``list_calendars()`` returns :class:`CalendarInfo` rows with an id, a name and
   a source, distinct ids, and a ``last_synced`` that is a time-zone aware datetime (``None``
   only for a calendar never synced, which then says why in ``last_error``).
3. **events**: ``events(start, end)`` returns :class:`CalendarEvent` rows, each with a uid, a
   calendar it listed, a start and an END, aware datetimes (dates for an all-day event), the end
   not before the start, and inside the window asked for; asked for one calendar, it answers
   only that calendar's.
4. **free/busy**: ``free_busy(start, end)`` returns :class:`BusyBlock` rows of aware datetimes,
   each ending after it starts.

Each failure raises :class:`CalendarContractError` naming its clause. The kit is sync, so a
plain test can call it, and runs the provider's coroutines on a private loop.
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import date, datetime, timedelta, timezone
from typing import Any

from personalclaw.calendar_providers import (
    BusyBlock,
    CalendarEvent,
    CalendarInfo,
    CalendarProvider,
)

#: The window the kit asks for when the caller names none: a fixed week, so a run is repeatable.
_WINDOW_START = datetime(2026, 1, 5, tzinfo=timezone.utc)
_WINDOW_DAYS = 7


class CalendarContractError(AssertionError):
    """A calendar provider broke a named clause of the calendar contract."""


def _require(cond: Any, clause: str, detail: str) -> None:
    if not cond:
        raise CalendarContractError(f"[{clause}] {detail}")


def _run(value: Any) -> Any:
    if not inspect.isawaitable(value):
        return value
    return asyncio.run(_awaited(value))


async def _awaited(value: Any) -> Any:
    return await value


def _aware(moment: Any) -> bool:
    return isinstance(moment, datetime) and moment.utcoffset() is not None


def _check_moment(moment: Any, all_day: bool, clause: str, what: str) -> None:
    if all_day:
        _require(
            isinstance(moment, date) and not isinstance(moment, datetime),
            clause,
            f"{what} of an all-day event must be a date, got {moment!r}",
        )
    else:
        _require(
            _aware(moment),
            clause,
            f"{what} must be a time-zone aware datetime, got {moment!r} (a naive time is read in "
            "no zone, so the owner's 9:00 is nobody's)",
        )


def _as_utc(moment: date | datetime) -> datetime:
    if isinstance(moment, datetime):
        return moment.astimezone(timezone.utc)
    return datetime(moment.year, moment.month, moment.day, tzinfo=timezone.utc)


def assert_calendar_contract(
    provider: CalendarProvider,
    *,
    start: datetime | None = None,
    end: datetime | None = None,
) -> None:
    """Assert *provider* honours the calendar contract. Raises on the first violation.

    :param provider: a live provider, built however the app builds it.
    :param start: where the window the kit reads begins, an aware datetime (default a fixed
        week from 5 Jan 2026, UTC).
    :param end: where it ends (default seven days after *start*).
    """
    first = start or _WINDOW_START
    last = end or first + timedelta(days=_WINDOW_DAYS)
    _require(_aware(first) and _aware(last), "window", "start and end must be aware datetimes")

    # 1. identity
    name = getattr(provider, "name", "")
    _require(isinstance(name, str) and name.strip(), "identity", "name must be a non-empty str")

    # 2. calendars
    listed = _run(provider.list_calendars())
    _require(isinstance(listed, list), "calendars", f"list_calendars() returned {type(listed)}")
    ids: set[str] = set()
    for info in listed:
        _require(
            isinstance(info, CalendarInfo),
            "calendars",
            f"list_calendars() must return CalendarInfo rows, got {type(info).__name__}",
        )
        _require(info.id and info.name, "calendars", f"{info!r} needs an id and a name")
        _require(info.id not in ids, "calendars", f"calendar id {info.id!r} is listed twice")
        ids.add(info.id)
        _require(
            info.source.strip(),
            "calendars",
            f"calendar {info.id!r} must say its source, so the owner knows where it comes from",
        )
        if info.last_synced is None:
            _require(
                info.last_error.strip(),
                "calendars",
                f"calendar {info.id!r} has never synced and says no reason in last_error",
            )
        else:
            _require(
                _aware(info.last_synced),
                "calendars",
                f"the last_synced of calendar {info.id!r} must be a time-zone aware datetime, got "
                f"{info.last_synced!r}",
            )

    # 3. events
    found = _run(provider.events(first, last))
    _require(isinstance(found, list), "events", f"events() returned {type(found)}")
    for event in found:
        _check_event(event, ids, first, last)
    for calendar in sorted(ids)[:1]:
        only = _run(provider.events(first, last, [calendar]))
        _require(isinstance(only, list), "events", f"events(calendars=) returned {type(only)}")
        strays = sorted({e.calendar for e in only if isinstance(e, CalendarEvent)} - {calendar})
        _require(
            not strays,
            "events",
            f"asked for calendar {calendar!r} alone, events() also answered {strays}",
        )

    # 4. free/busy
    busy = _run(provider.free_busy(first, last))
    _require(isinstance(busy, list), "free_busy", f"free_busy() returned {type(busy)}")
    for block in busy:
        _require(
            isinstance(block, BusyBlock),
            "free_busy",
            f"free_busy() must return BusyBlock rows, got {type(block).__name__}",
        )
        _require(
            _aware(block.start) and _aware(block.end),
            "free_busy",
            f"{block!r} must hold time-zone aware datetimes",
        )
        _require(block.end > block.start, "free_busy", f"{block!r} ends before it starts")


def _check_event(event: Any, ids: set[str], first: datetime, last: datetime) -> None:
    _require(
        isinstance(event, CalendarEvent),
        "events",
        f"events() must return CalendarEvent rows, got {type(event).__name__}",
    )
    _require(event.uid, "events", f"{event!r} needs a uid, half of its occurrence id")
    _require(
        event.calendar in ids,
        "events",
        f"event {event.uid!r} names calendar {event.calendar!r}, which list_calendars() does not",
    )
    _require(event.end is not None, "events", f"event {event.uid!r} has no end")
    _check_moment(event.start, event.all_day, "events", f"the start of event {event.uid!r}")
    _check_moment(event.end, event.all_day, "events", f"the end of event {event.uid!r}")
    start, end = _as_utc(event.start), _as_utc(event.end)
    _require(end >= start, "events", f"event {event.uid!r} ends before it starts")
    _require(
        end >= first and start <= last,
        "events",
        f"event {event.uid!r} ({event.start} to {event.end}) is outside the window asked for",
    )
