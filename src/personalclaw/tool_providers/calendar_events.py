"""The ``calendar_events`` tool: what is on the user's calendars between two days.

A question about plans (what is on Saturday, when the dentist is, where the game is) needs the
events, each repeat at its own time and an all-day event's last day as the day it ends. Read as raw
``.ics`` text, a weekly event is one entry and a rule the model has to expand in its head, and an
all-day event's end is the day after its last, which a model takes for its last day. This tool
reads the calendars the user shares (:mod:`personalclaw.calendar_files`) and answers with the
events, in the user's time zone, so the model reads them rather than reconstructs them.

It reaches what the file tools reach and nothing more: the calendars in the folders the turn's
``[file places]`` note lists, found again at each call, or one ``.ics`` file it names that
``FileScope.resolve`` admits. It only reads, so it asks nobody.

It also reads the calendars apps supply (:mod:`personalclaw.calendar_providers`, #3860), each
switched on by the owner first. Each app's calendars are a part of the answer of their own, named
by the app as its manifest names it, and the shared files' events are one more. Every part is text
from outside (a shared calendar holds what its maker or an invite's sender wrote), so each reaches
the model through the one door for it (``outside_text.admit``), screened and fenced with where it
came from, every word an app wrote on one line and bounded. The answer names where each calendar
comes from and when it last synced, so a stale calendar is never read as current; one whose latest
sync failed is named with that failure. An app that fails, does not answer in time or answers
something that is not a calendar is listed as not read, and the files and every other app are
still read. Each event line ends with its occurrence's id (its uid and its start in UTC), so a
follow-up can point at one occurrence.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any

from personalclaw import calendar_files, calendar_providers
from personalclaw.file_scope import ALLOWED_SETTING
from personalclaw.tool_providers.base import RiskLevel, ToolDefinition, ToolProvider, ToolResult

TOOL = "calendar_events"
PROVIDER = "personalclaw-calendar-tools"

#: The longest stretch one call lists, and the most events it shows.
_MAX_DAYS = 366
_MAX_LISTED = 100
#: Days a call that names no end covers: the start and the six after it.
_DEFAULT_DAYS = 7
#: How much of an event's notes a line carries.
_NOTE_CHARS = 160
#: How long the tool waits on one app's calendars before listing them as not read.
_PROVIDER_TIMEOUT_SECS = 5.0
#: The most events one app's answer is read for, before they are sorted.
_MAX_APP_EVENTS = 1000
#: How much of a word an app wrote (a calendar's name, its source, a sync's error) the answer says.
_FIELD_CHARS = 200
#: How much of an app's name the answer's own lines say.
_LABEL_CHARS = 80
#: The shared files' part of an answer, as its lines name it.
_FILES = "the calendar files the user shares"

_NONE_SHARED = (
    "No calendar (.ics) file is in the folders the user shares with PersonalClaw, so there is no "
    f"calendar to read. To share one, the user adds the folder that holds it in {ALLOWED_SETTING}, "
    "or adds it in Knowledge › Sources as a folder source that takes .ics files in."
)


class CalendarToolProvider(ToolProvider):
    """Reads the calendar files in the folders the user shares."""

    @property
    def name(self) -> str:
        return PROVIDER

    @property
    def display_name(self) -> str:
        return "Calendar Tools"

    async def list_tools(self) -> list[ToolDefinition]:
        return [
            ToolDefinition(
                name=TOOL,
                provider=self.name,
                requires_approval=False,
                risk_level=RiskLevel.SAFE,
                description=(
                    "Read the user's calendars: the calendar (.ics) files in the folders they "
                    "share, which the turn's [file places] note names, and the calendars apps "
                    "add that the user switched on. Lists the events between "
                    "two days, each with its day, its start and end in the user's time zone, its "
                    "title and its place, repeating events expanded and an all-day event shown "
                    "through its last day. Use it for any question about plans or the schedule: "
                    "what is on a day, when or where something is. Args: optional start and end "
                    "(YYYY-MM-DD, both included; default today and the six days after), optional "
                    "query (words that must all appear in an event's title, place or notes), "
                    "optional calendar (one calendar's name, or the path of an .ics file the "
                    "file tools reach)."
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "start": {
                            "type": "string",
                            "description": "First day, YYYY-MM-DD, in the user's time zone.",
                        },
                        "end": {
                            "type": "string",
                            "description": "Last day, YYYY-MM-DD, included.",
                        },
                        "query": {
                            "type": "string",
                            "description": "Words an event's title, place or notes must hold.",
                        },
                        "calendar": {
                            "type": "string",
                            "description": "One calendar's name, or an .ics file's path.",
                        },
                    },
                },
            )
        ]

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        if tool_name != TOOL:
            return ToolResult(success=False, error=f"unknown tool: {tool_name}")
        from personalclaw.agents.native.builtin_tools import current_tool_roots
        from personalclaw.file_scope import FileScope, OutOfScope
        from personalclaw.schedule import get_local_tz

        # The zone the request's [CURRENT DATE] line is written in, so "tomorrow" is one day.
        zone_name, zone = get_local_tz()
        today = datetime.now(zone).date()
        try:
            first, last = _days(arguments, today)
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        query = str(arguments.get("query") or "").strip()
        named = str(arguments.get("calendar") or "").strip()
        apps = await _app_calendars(first, last, zone, named)
        # Where this turn's file tools reach, read now, in the call's own context.
        scope = FileScope(current_tool_roots())
        try:
            refs = [] if apps.chosen else _calendars(scope, named, apps.names)
        except OutOfScope as exc:
            return ToolResult(
                success=False, error=str(exc), recovery_hints=[exc.hint] if exc.hint else []
            )
        except ValueError as exc:
            return ToolResult(success=False, error=str(exc))
        if not refs and not apps.read and not apps.unread:
            return ToolResult(success=True, output=_NONE_SHARED)
        files = await asyncio.to_thread(_file_entries, refs, first, last, zone)
        return ToolResult(success=True, output=_answer(files, apps, first, last, query, zone_name))


def create_calendar_tools_provider(config: dict[str, Any] | None = None) -> CalendarToolProvider:
    """The bundled Calendar Tools app's provider."""
    return CalendarToolProvider()


def _days(arguments: dict[str, Any], today: date) -> tuple[date, date]:
    """The call's first and last day: today and the six after it unless it names them."""

    def day(name: str, default: date) -> date:
        text = str(arguments.get(name) or "").strip()
        if not text:
            return default
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            raise ValueError(
                f"{name} {text!r} is not a day: write it as YYYY-MM-DD (today is {today})"
            ) from None

    first = day("start", today)
    last = day("end", first + timedelta(days=_DEFAULT_DAYS - 1))
    if last < first:
        raise ValueError(f"end ({last}) is before start ({first})")
    if (last - first).days >= _MAX_DAYS:
        raise ValueError(f"ask for at most {_MAX_DAYS} days at a time ({first} to {last} is more)")
    return first, last


def _calendars(
    scope: Any, named: str, app_names: tuple[str, ...] = ()
) -> list[calendar_files.CalendarRef]:
    """The calendars a call reads: every one the user shares, the one it names, or an ``.ics``
    file at the path it names, admitted as a file tool would admit it."""
    from personalclaw.home_paths import from_home

    shared = calendar_files.find(scope, fresh=True)
    if not named:
        return shared
    chosen = [ref for ref in shared if ref.name.casefold() == named.casefold()]
    if chosen:
        return chosen
    real = scope.resolve(named)
    match = [ref for ref in shared if ref.path == real]
    if match:
        return match
    name = calendar_files.calendar_name(real)
    if name is None:
        listed = ", ".join(repr(n) for n in (*(ref.name for ref in shared), *app_names)) or "none"
        raise ValueError(
            f"{named!r} is neither a calendar the user shares or an app adds (they are: "
            f"{listed}) nor an iCalendar file"
        )
    return [calendar_files.CalendarRef(real, from_home(real), name)]


# ── what a call reads, from files and from apps ──────────────────────────────────────────────


@dataclass(frozen=True)
class _Entry:
    """One occurrence the answer lists, from a calendar file or an app's calendar."""

    start: calendar_files.Moment
    end: calendar_files.Moment
    title: str
    calendar: str
    occurrence: str
    location: str = ""
    notes: str = ""
    recurrence: str = ""
    caveats: tuple[str, ...] = ()


@dataclass
class _Read:
    """What the calendar files gave a call: its entries, the calendars it read (as the answer
    names them) and the ones it could not, each with why."""

    entries: list[_Entry]
    read: list[str]
    unread: list[str]


@dataclass
class _AppRead:
    """What one app's calendars gave a call: the app as its manifest names it, the calendars read
    (as the answer names them) and their entries."""

    app: str
    provider: str
    read: list[str]
    entries: list[_Entry]
    #: Said when the app answered more events than are read of one app.
    cut: str = ""
    #: How many events it answered that could not be read (not an event, or a start and an end
    #: that are not both days or both times with a zone), left out and said.
    skipped: int = 0


@dataclass
class _Apps:
    """What every app's calendars gave a call."""

    read: list[_AppRead]
    unread: list[str]
    #: The app calendars' names, for a call that names one that is not there.
    names: tuple[str, ...] = ()
    #: Whether the calendar the call names is an app's, so no file is read.
    chosen: bool = False


def _file_entries(
    refs: list[calendar_files.CalendarRef], first: date, last: date, zone: tzinfo
) -> _Read:
    out = _Read([], [], [])
    for ref in refs:
        calendar = calendar_files.load(ref, zone)
        if calendar.problem:
            out.unread.append(f"{ref.shown} ({calendar.problem})")
            continue
        try:
            found = calendar_files.occurrences(calendar, first, last, zone)
        except (ValueError, OverflowError) as exc:
            out.unread.append(f"{ref.shown} (its events could not be listed: {exc})")
            continue
        out.read.append(f"{ref.name} ({ref.shown})")
        for o in found:
            event = o.event
            caveats = []
            if event.unexpanded:
                caveats.append(f"{event.unexpanded}, so only its first time is listed")
            if event.zone_note:
                caveats.append(event.zone_note)
            out.entries.append(
                _Entry(
                    start=o.start,
                    end=o.end,
                    title=event.summary,
                    calendar=o.calendar,
                    occurrence=calendar_providers.occurrence_id(event.uid, o.start),
                    location=event.location,
                    notes=event.description,
                    recurrence=event.rule.describe() if event.rule is not None else "",
                    caveats=tuple(caveats),
                )
            )
    return out


async def _app_calendars(first: date, last: date, zone: tzinfo, named: str) -> _Apps:
    """The events on the calendars apps supply. Each provider is read inside its own guard and
    waited on for at most :data:`_PROVIDER_TIMEOUT_SECS`: one that fails, answers late or answers
    something that is not a calendar is listed as not read, and never hides the files or another
    app."""
    start = datetime(first.year, first.month, first.day, tzinfo=zone)
    after = last + timedelta(days=1)
    end = datetime(after.year, after.month, after.day, tzinfo=zone)
    out = _Apps([], [])
    names: list[str] = []
    for key, provider, app in calendar_providers.registered_calendars():
        label = _label(app or key)
        try:
            read = await _one_app(provider, key, label, start, end, zone, named, names)
        except asyncio.TimeoutError:
            out.unread.append(
                f"the calendars of {label} (no answer within {_PROVIDER_TIMEOUT_SECS:g}s)"
            )
            continue
        except Exception as exc:  # noqa: BLE001 - one app's calendar must not hide the others
            out.unread.append(f"the calendars of {label} (it failed: {type(exc).__name__})")
            continue
        if read is None:
            continue
        out.chosen = out.chosen or bool(named)
        out.read.append(read)
    out.names = tuple(names)
    return out


async def _one_app(
    provider: calendar_providers.CalendarProvider,
    key: str,
    label: str,
    start: datetime,
    end: datetime,
    zone: tzinfo,
    named: str,
    names: list[str],
) -> _AppRead | None:
    """One app's calendars and events from *start* to *end*, every field it wrote checked and
    flattened; ``None`` when the call names a calendar this app does not have. Raises when the
    app fails or lists something that is not a calendar, so the caller lists it as not read; an
    event it cannot read is left out and counted, and the rest are read."""
    listed = await asyncio.wait_for(provider.list_calendars(), _PROVIDER_TIMEOUT_SECS)
    infos: dict[str, calendar_providers.CalendarInfo] = {}
    for info in list(listed)[:_MAX_APP_EVENTS]:
        if not isinstance(info, calendar_providers.CalendarInfo):
            raise TypeError(f"list_calendars() answered a {type(info).__name__}")
        infos[str(info.id)] = info
    names.extend(_flat(info.name) for info in infos.values())
    wanted = [i for i, info in infos.items() if _flat(info.name).casefold() == named.casefold()]
    if named and not wanted:
        return None
    events = await asyncio.wait_for(
        provider.events(start, end, wanted or None), _PROVIDER_TIMEOUT_SECS
    )
    cut = ""
    if len(events) > _MAX_APP_EVENTS:
        cut = f"it answered {len(events)} events; the first {_MAX_APP_EVENTS} were read"
        events = events[:_MAX_APP_EVENTS]
    entries, skipped = [], 0
    for event in events:
        if not isinstance(event, calendar_providers.CalendarEvent):
            skipped += 1
            continue
        owner = infos.get(str(event.calendar))
        if owner is None or (wanted and str(event.calendar) not in wanted):
            continue
        entry = _app_entry(event, owner, zone)
        if entry is None:
            skipped += 1
            continue
        entries.append(entry)
    shown = [_named(info, zone) for cid, info in infos.items() if not wanted or cid in wanted]
    return _AppRead(
        app=label, provider=_flat(key), read=shown, entries=entries, cut=cut, skipped=skipped
    )


def _named(info: calendar_providers.CalendarInfo, zone: tzinfo) -> str:
    """An app calendar as the answer names it: its source and its last good sync, or its sync's
    failure, every word the app wrote on one line and bounded."""
    if info.last_synced is not None:
        if not isinstance(info.last_synced, datetime):
            raise TypeError("last_synced is not a datetime")
        synced = f"last synced {_moment(info.last_synced.astimezone(zone))}"
    else:
        synced = "never synced"
    name, source = _flat(info.name), _flat(info.source)
    if info.last_error:
        failed = _flat(info.last_error)
        return f"{name} ({source}; its latest sync failed: {failed}; {synced})"
    return f"{name} ({source}, {synced})"


def _app_entry(
    event: calendar_providers.CalendarEvent, info: calendar_providers.CalendarInfo, zone: tzinfo
) -> _Entry | None:
    """An app's event as the answer lists it, or ``None`` when its start and end are not both
    days or both times with a zone: such an event cannot be placed, nor sorted beside others."""
    start, end = event.start, event.end
    timed = isinstance(start, datetime)
    if (
        not isinstance(start, date)
        or not isinstance(end, date)
        or isinstance(end, datetime) != timed
    ):
        return None
    if isinstance(start, datetime) and isinstance(end, datetime):
        if start.utcoffset() is None or end.utcoffset() is None:
            return None
        start, end = start.astimezone(zone), end.astimezone(zone)
    return _Entry(
        start=start,
        end=end,
        title=_flat(event.title),
        calendar=_flat(info.name),
        occurrence=calendar_providers.occurrence_id(_flat(event.uid), event.start),
        location=_flat(event.location),
        notes=event.notes,
        recurrence=_flat(event.recurrence),
    )


def _answer(files: _Read, apps: _Apps, first: date, last: date, query: str, zone_name: str) -> str:
    """The events read from files and apps, *first* to *last*, as the lines the model reads.

    Every part is text from outside: the shared files' events, written by whoever made the
    calendar or sent the invite, and each app's calendars, the app's words. So each goes to the
    model through the one door for it (``outside_text.admit``): screened, then fenced with where
    it came from, after a line of PersonalClaw's own saying what it is. A part the screen refuses
    is read again event by event: the clean events are kept and each refused one is listed as not
    read by its calendar and time, so one invite never hides the rest."""
    from personalclaw.schedule import get_local_tz

    _, zone = get_local_tz()
    words = query.casefold().split()
    matching = f" matching {query!r}" if query else ""
    when = _stretch(first, last)
    unread = [*files.unread, *apps.unread]
    lines: list[str] = []
    # (source, source id, name in a line, entries, calendars read, notes) for each part.
    parts: list[tuple[str, str, str, list[_Entry], list[str], list[str]]] = []
    if files.read:
        parts.append((_FILES, "calendar-files", _FILES, files.entries, files.read, []))
    for app in apps.read:
        notes = [f"({app.cut}.)"] if app.cut else []
        if app.skipped:
            notes.append(f"({_skipped(app.skipped)})")
        source = f"the {app.app} app's calendars"
        named = f"the calendars of {app.app}, an app"
        parts.append((source, app.provider, named, app.entries, app.read, notes))
    for source, source_id, named, entries, read, notes in parts:
        said = _part(entries, read, words, zone, first, last, query, zone_name) + notes
        admitted = _admit_part("\n".join(said), source=source, source_id=source_id)
        if admitted is None:
            # One invite must not hide the rest: the part's events, screened one by one.
            entries, refused = _without_refused(entries, words, zone, source, source_id)
            if refused:
                said = _part(entries, read, words, zone, first, last, query, zone_name) + notes
                admitted = _admit_part("\n".join(said), source=source, source_id=source_id)
                unread += [_refused_event(entry) for entry in refused]
        if admitted is None:
            unread.append(
                f"{named.removesuffix(', an app')} (what they hold reads as instructions to the "
                "model, so it was left out)"
            )
            continue
        found = len(_matching(entries, words, zone))
        count = f"{found} event{'s' if found != 1 else ''}{matching}"
        lines.append(f"From {named}, {when}: {count}.")
        lines.append(admitted)
    if unread:
        lines.append("Not read: " + "; ".join(unread) + ".")
    return "\n".join(lines)


def _without_refused(
    entries: list[_Entry], words: list[str], zone: tzinfo, source: str, source_id: str
) -> tuple[list[_Entry], list[_Entry]]:
    """A part the screen refused, read again event by event: the events the answer lists, each
    through the door alone, by its own words (not its calendar's name, which the part's header
    holds: a refused header refuses the part). Answers the part's events less the refused ones,
    and the refused. Run only on a refused part, and over at most :data:`_MAX_LISTED` events, so
    its cost is bounded."""
    listed = _matching(entries, words, zone)[:_MAX_LISTED]
    refused = [
        entry
        for entry in listed
        if _admit_part(_line(entry, False), source=source, source_id=source_id) is None
    ]
    gone = {id(entry) for entry in refused}
    return [entry for entry in entries if id(entry) not in gone], refused


def _refused_event(entry: _Entry) -> str:
    """A refused event as the answer's own lines name it: its calendar and its time, never its
    words."""
    return (
        f"an event in {_label(entry.calendar)} on {_when(entry)} (what it holds reads as "
        "instructions to the model, so it was left out)"
    )


def _skipped(count: int) -> str:
    """The note for *count* events an app answered that could not be read."""
    left = "it was" if count == 1 else "they were"
    return (
        f"{count} of the events it answered could not be read, so {left} left out: an event "
        "needs a start and an end that are both days, or both times with a zone."
    )


def _admit_part(text: str, *, source: str, source_id: str) -> str | None:
    """*text*, one part of the answer (the shared files' events, or one app's calendars), through
    the door for text from outside, fenced with *source*; ``None`` when the screen refuses it."""
    from personalclaw.outside_text import admit

    admitted = admit(
        text,
        source=source,
        source_type="calendar",
        source_id=source_id,
        transformation_path="calendar_events",
    )
    return admitted.text if not admitted.refused else None


def _matching(entries: list[_Entry], words: list[str], zone: tzinfo) -> list[_Entry]:
    found = [
        e
        for e in entries
        if all(w in f"{e.title} {e.location} {e.notes}".casefold() for w in words)
    ]
    found.sort(key=lambda e: (calendar_files.sort_key(e.start, zone), e.title))
    return found


def _part(
    entries: list[_Entry],
    read: list[str],
    words: list[str],
    zone: tzinfo,
    first: date,
    last: date,
    query: str,
    zone_name: str,
) -> list[str]:
    """One source's lines: the calendars it read and its events, at most :data:`_MAX_LISTED`."""
    events = _matching(entries, words, zone)
    names = ", ".join(read) or "no calendar"
    matching = f" matching {query!r}" if query else ""
    if not events:
        return [f"No events{matching} {_on(first, last)} in {names}."]
    count = f"{len(events)} event{'s' if len(events) != 1 else ''}{matching}"
    lines = [f"{names}, {_stretch(first, last)}, times in {zone_name}: {count}."]
    several = len(read) > 1
    lines += [_line(entry, several) for entry in events[:_MAX_LISTED]]
    if len(events) > _MAX_LISTED:
        lines.append(f"… and {len(events) - _MAX_LISTED} more. Ask for fewer days, or add a query.")
    return lines


def _line(entry: _Entry, several: bool) -> str:
    parts = [f"- {_when(entry)}: {_flat(entry.title)}"]
    if entry.location:
        parts.append(f"at {_flat(entry.location)}")
    if entry.recurrence:
        parts.append(entry.recurrence)
    if several:
        parts.append(entry.calendar)
    if entry.notes:
        note = _one_line(entry.notes)
        parts.append("notes: " + (note[:_NOTE_CHARS] + "…" if len(note) > _NOTE_CHARS else note))
    parts.extend(entry.caveats)
    parts.append(f"id {entry.occurrence}")
    return " · ".join(parts)


def _moment(moment: datetime) -> str:
    return f"{_day(moment.date())}, {moment:%H:%M}"


def _when(occurrence: _Entry) -> str:
    start, end = occurrence.start, occurrence.end
    if not isinstance(start, datetime) or not isinstance(end, datetime):
        through = end - timedelta(days=1) if end > start else start
        return f"{_stretch(start, through)}, all day"
    if end == start:
        return f"{_day(start.date())}, {start:%H:%M}"
    ends_at_midnight = end.date() == start.date() + timedelta(days=1) and end.time() == time(0)
    if end.date() == start.date() or ends_at_midnight:
        return f"{_day(start.date())}, {start:%H:%M}–{end:%H:%M}"
    return f"{_day(start.date())}, {start:%H:%M} – {_day(end.date())}, {end:%H:%M}"


def _day(day: date) -> str:
    return f"{day:%a} {day.day} {day:%b %Y}"


def _stretch(first: date, last: date) -> str:
    """Two days as one stretch: ``Sat 3 Oct 2026``, ``Thu 22 Oct – Sun 1 Nov 2026``."""
    if first == last:
        return _day(first)
    if first.year == last.year:
        return f"{first:%a} {first.day} {first:%b} – {_day(last)}"
    return f"{_day(first)} – {_day(last)}"


def _on(first: date, last: date) -> str:
    """The days a call covered, in a sentence: ``on Sat 3 Oct 2026``, ``from Sat 3 Oct to Fri 9
    Oct 2026``."""
    if first == last:
        return f"on {_day(first)}"
    if first.year == last.year:
        return f"from {first:%a} {first.day} {first:%b} to {_day(last)}"
    return f"from {_day(first)} to {_day(last)}"


def _one_line(text: str) -> str:
    return " ".join(str(text).split())


def _flat(text: Any, chars: int = _FIELD_CHARS) -> str:
    """A word an app wrote, on one line and at most *chars* long."""
    line = _one_line(text)
    return line if len(line) <= chars else line[:chars] + "…"


def _label(text: Any) -> str:
    """An app's name as the answer's own lines say it, outside the fence its calendars are in: on
    one line, short, with no tag or chat-template token left whole, so it can neither close the
    fence nor open a turn."""
    from personalclaw.security import strip_role_tokens

    return (
        _flat(strip_role_tokens(_one_line(text)), _LABEL_CHARS).replace("<", "‹").replace(">", "›")
    )
