"""SDK: the calendar contract — ``CalendarProvider``, what it answers, and its conformance kit.

A calendar app imports these from ``personalclaw.sdk.calendar`` (never from core directly) to
add calendars the agent reads beside the ``.ics`` files the owner shares. It registers through
the ``calendar`` provider type (``providers/registry.py::CalendarTypeHandler``), and its
capability starts switched off: the owner turning it on is their yes to the agent reading it.

Each :class:`CalendarInfo` says its source and its last good sync, so an answer never passes a
stale calendar off as current; an event's occurrence is its ``uid`` and its start in UTC.
``assert_calendar_contract`` is the contract, executable: call it from the app's own suite.
"""

from personalclaw.calendar_providers import (  # noqa: F401
    BusyBlock,
    CalendarEvent,
    CalendarInfo,
    CalendarProvider,
    occurrence_id,
)
from personalclaw.testing.calendar_conformance import (  # noqa: F401
    CalendarContractError,
    assert_calendar_contract,
)

__all__ = [
    "BusyBlock",
    "CalendarContractError",
    "CalendarEvent",
    "CalendarInfo",
    "CalendarProvider",
    "assert_calendar_contract",
    "occurrence_id",
]
