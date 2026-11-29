"""``calendar_events`` reads the calendars apps add beside the files the owner shares (#3860).

An app's calendar, once its capability is switched on, answers "what's on this week" with the
owner's shared ``.ics`` calendars. The answer names where each app calendar comes from and when it
last synced, so a stale calendar is never read as current, and names a calendar whose latest sync
failed. An app whose calendars fail or do not answer in time is listed as not read, and the shared
files are still read. Each event line ends with its occurrence's id, its uid and its start in UTC.
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from personalclaw import calendar_providers
from personalclaw.sdk.calendar import BusyBlock, CalendarEvent, CalendarInfo, CalendarProvider
from personalclaw.tool_providers import calendar_events
from personalclaw.tool_providers.calendar_events import TOOL, CalendarToolProvider

_ZONE = "America/Toronto"
_SYNCED = datetime(2026, 10, 5, 11, 30, tzinfo=timezone.utc)  # 07:30 in Toronto

_FAMILY = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Calendar//EN
X-WR-CALNAME:Rivera family
BEGIN:VEVENT
UID:dentist-20261006@example.org
DTSTART;TZID=America/Toronto:20261006T150000
DTEND;TZID=America/Toronto:20261006T160000
SUMMARY:Dentist
END:VEVENT
END:VCALENDAR
"""


class _Team(CalendarProvider):
    """A team calendar an app adds: a stand-up each weekday at 09:30, Toronto time."""

    name = "team-calendar"

    def __init__(self, **info) -> None:
        self.info = {"last_synced": _SYNCED, **info}

    async def list_calendars(self):
        return [CalendarInfo("team", "Team", "Team calendar · work", **self.info)]

    async def events(self, start, end, calendars=None):
        out, day = [], start.replace(hour=9, minute=30)
        while day < end:
            if day.weekday() < 5:
                out.append(
                    CalendarEvent(
                        "standup",
                        "team",
                        "Stand-up",
                        day,
                        day + timedelta(minutes=15),
                        recurrence="repeats every weekday",
                    )
                )
            day += timedelta(days=1)
        return out

    async def free_busy(self, start, end):
        return [BusyBlock(e.start, e.end, "team") for e in await self.events(start, end)]


class _Broken(_Team):
    name = "broken-calendar"

    async def events(self, start, end, calendars=None):
        raise RuntimeError("the calendar server is down")


class _Silent(_Team):
    name = "silent-calendar"

    async def list_calendars(self):
        await asyncio.sleep(5)
        return []


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Her home: the family calendar in a shared folder, and no app calendar until one is added."""
    root = Path(os.path.realpath(tmp_path))
    pc_home = root / "pc-home"
    workspace = pc_home / "workspace"
    workspace.mkdir(parents=True)
    user = root / "user"
    calendar = user / "Documents" / "Calendar"
    calendar.mkdir(parents=True)
    (calendar / "family.ics").write_text(_FAMILY, encoding="utf-8")
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: pc_home)
    (pc_home / "config.json").write_text(
        json.dumps({"timezone": _ZONE, "agent": {"subagent_cwd_allowed_roots": ["~/Documents"]}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(calendar_providers, "_CALENDARS", {})
    return SimpleNamespace(pc=pc_home, ws=workspace, calendar=calendar)


def _ask(home, **arguments) -> str:
    from personalclaw.agents.native.builtin_tools import bind_tool_context, reset_tool_context

    async def _call():
        tokens = bind_tool_context(cwd=home.ws)
        try:
            return await CalendarToolProvider().invoke(TOOL, arguments)
        finally:
            reset_tool_context(tokens)

    result = asyncio.run(_call())
    assert result.success, result.error
    return result.output


_WEEK = {"start": "2026-10-05", "end": "2026-10-06"}
_FILE = "Rivera family (~/Documents/Calendar/family.ics)"
_TEAM = "Team (Team calendar · work, last synced Mon 5 Oct 2026, 07:30)"


def test_an_apps_calendar_answers_beside_the_shared_file_with_each_source_named(home) -> None:
    calendar_providers.register_calendar_provider(_Team())
    out = _ask(home, **_WEEK).splitlines()
    assert out[0] == (
        f"{_FILE}, {_TEAM}, Mon 5 Oct – Tue 6 Oct 2026, times in America/Toronto: 3 events."
    ), out
    assert out[1:] == [
        "- Mon 5 Oct 2026, 09:30–09:45: Stand-up · repeats every weekday · Team"
        " · id standup@20261005T133000Z",
        "- Tue 6 Oct 2026, 09:30–09:45: Stand-up · repeats every weekday · Team"
        " · id standup@20261006T133000Z",
        "- Tue 6 Oct 2026, 15:00–16:00: Dentist · Rivera family"
        " · id dentist-20261006@example.org@20261006T190000Z",
    ], out


def test_a_calendar_whose_latest_sync_failed_says_so(home) -> None:
    calendar_providers.register_calendar_provider(_Team(last_error="the server refused the token"))
    out = _ask(home, **_WEEK)
    assert (
        "Team (Team calendar · work; its latest sync failed: the server refused the token; "
        "last synced Mon 5 Oct 2026, 07:30)"
    ) in out.splitlines()[0], out


def test_an_app_calendar_that_raises_hides_nothing_of_the_shared_file(home) -> None:
    calendar_providers.register_calendar_provider(_Broken())
    out = _ask(home, **_WEEK).splitlines()
    assert out[0].startswith(f"{_FILE}, Mon 5 Oct – Tue 6 Oct 2026"), out
    assert "Dentist" in out[1], out
    assert out[-1] == "Not read: the calendars of broken-calendar (it failed: RuntimeError).", out


def test_an_app_calendar_that_does_not_answer_in_time_is_listed_as_not_read(
    home, monkeypatch
) -> None:
    monkeypatch.setattr(calendar_events, "_PROVIDER_TIMEOUT_SECS", 0.2)
    calendar_providers.register_calendar_provider(_Silent())
    out = _ask(home, **_WEEK).splitlines()
    assert "Dentist" in out[1], out
    assert out[-1] == "Not read: the calendars of silent-calendar (no answer within 0.2s).", out


def test_naming_an_apps_calendar_reads_it_alone(home) -> None:
    calendar_providers.register_calendar_provider(_Team())
    out = _ask(home, calendar="team", **_WEEK).splitlines()
    assert out[0] == f"{_TEAM}, Mon 5 Oct – Tue 6 Oct 2026, times in America/Toronto: 2 events."
    assert all("Dentist" not in line for line in out), out


def test_with_only_an_apps_calendar_it_reads_that(home) -> None:
    (home.calendar / "family.ics").unlink()
    calendar_providers.register_calendar_provider(_Team())
    out = _ask(home, **_WEEK).splitlines()
    assert out[0].startswith(f"{_TEAM}, Mon 5 Oct"), out


def test_the_fixture_apps_calendar_reaches_the_tool_once_switched_on(home, monkeypatch) -> None:
    """The done-when: an installed app's calendar answers beside the shared file once on."""
    from personalclaw.apps import app_manager, capability_switches, manager
    from personalclaw.providers import registry as registry_module

    monkeypatch.setattr(manager, "config_dir", lambda: home.pc)
    reg = registry_module.ProviderRegistry()
    reg.register_type_handler("calendar", registry_module.CalendarTypeHandler())
    monkeypatch.setattr(registry_module, "_registry", reg)
    src = home.pc / "src" / "team-calendar"
    src.mkdir(parents=True)
    (src / "app.json").write_text(
        json.dumps(
            {
                "name": "team-calendar",
                "version": "1.0.0",
                "displayName": "Team Calendar",
                "description": "The team's calendar.",
                "providers": [
                    {
                        "type": "calendar",
                        "id": "calendar",
                        "label": "The team's calendar",
                        "implementation": "provider:make",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    (src / "provider.py").write_text(_PROVIDER_MODULE, encoding="utf-8")
    assert app_manager.install(src, confirm=True).ok
    assert "Stand-up" not in _ask(home, **_WEEK), "a calendar capability starts off"
    capability_switches.switch("team-calendar", "calendar", True)
    out = _ask(home, **_WEEK)
    assert "Stand-up" in out and "Dentist" in out, out
    assert "Team calendar · app, last synced" in out.splitlines()[0], out


_PROVIDER_MODULE = """
from datetime import datetime, timedelta, timezone

from personalclaw.sdk.calendar import CalendarEvent, CalendarInfo, CalendarProvider


class Team(CalendarProvider):
    name = "team-calendar"

    async def list_calendars(self):
        synced = datetime(2026, 10, 5, 11, 30, tzinfo=timezone.utc)
        return [CalendarInfo("team", "Team", "Team calendar · app", last_synced=synced)]

    async def events(self, start, end, calendars=None):
        day = start.replace(hour=9, minute=30)
        return [CalendarEvent("standup", "team", "Stand-up", day, day + timedelta(minutes=15))]

    async def free_busy(self, start, end):
        return []


def make(config):
    return Team()
"""
