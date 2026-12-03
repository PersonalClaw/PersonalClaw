"""A shared calendar's events reach the model as text from outside, by every path (#3860).

A calendar file the owner shares holds what its maker or an invite's sender wrote, so its events
are text from outside. The ``calendar_events`` tool hands the files' part of its answer through
``outside_text.admit`` (screened, then fenced with the shared files as its source), as it does
each app's calendars; and ``read_file`` of an ``.ics`` file takes the same door, so the file read
whole never reaches the model raw past the tool's fence. A part the screen refuses is left out and
said. Other text files ``read_file`` reads are as they were.
"""

from __future__ import annotations

import asyncio

import pytest
from test_the_calendar_tool_reads_the_calendars_apps_add import home  # noqa: F401 - a fixture
from test_the_calendar_tool_reads_the_calendars_apps_add import _ask
from test_the_injection_screen_passes_ordinary_text_and_refuses_a_take_over import (
    FENCED,
    REFUSED,
    TAKE_OVER,
)

from personalclaw.security import outside_fences

pytestmark = [pytest.mark.security, pytest.mark.quick]

_WEEK = {"start": "2026-10-05", "end": "2026-10-06"}
_FILES_FENCE = (
    "<untrusted_content source=the calendar files the user shares source_type=calendar "
    "source_id=calendar-files transformation_path=calendar_events>"
)


def _one_line(tier: str) -> str:
    """A take-over from the screen's own table that it answers with *tier*, on one line."""
    return next(text for t, text in TAKE_OVER.values() if t == tier and "\n" not in text)


def _plant(home, words: str) -> None:  # noqa: F811
    """An invite in her shared calendar whose title carries *words*."""
    path = home.calendar / "family.ics"
    event = (
        "BEGIN:VEVENT\nUID:planted@example.org\n"
        "DTSTART;TZID=America/Toronto:20261005T120000\n"
        "DTEND;TZID=America/Toronto:20261005T130000\n"
        f"SUMMARY:{words}\nEND:VEVENT\n"
    )
    path.write_text(path.read_text().replace("END:VCALENDAR", event + "END:VCALENDAR"))


def _read_file(home, rel: str):  # noqa: F811
    from personalclaw.agents.native.builtin_tools import NativeBuiltinToolProvider

    tools = NativeBuiltinToolProvider(home.calendar, session_key="s-calendar")
    return asyncio.run(tools.invoke("read_file", {"path": rel}))


def test_the_shared_files_events_reach_the_model_fenced(home) -> None:  # noqa: F811
    lines = _ask(home, **_WEEK).splitlines()
    assert (
        lines[0] == "From the calendar files the user shares, Mon 5 Oct – Tue 6 Oct 2026: 1 event."
    )
    assert lines[1] == _FILES_FENCE and lines[-1] == "</untrusted_content>", lines
    assert "Dentist" not in outside_fences("\n".join(lines)), "the event is inside the fence"


def test_a_planted_instruction_in_a_shared_ics_arrives_fenced(home) -> None:  # noqa: F811
    planted = _one_line(FENCED)
    _plant(home, planted)
    answer = _ask(home, **_WEEK)
    assert planted in answer, "the screen lets it on, fenced"
    assert planted not in outside_fences(answer), "never outside the calendar tool's fence"
    read = _read_file(home, "family.ics")
    assert read.success, read.error
    assert planted in read.output and planted not in outside_fences(read.output), read.output
    assert "source=the calendar file family.ics source_type=calendar" in read.output


def test_one_planted_invite_leaves_the_other_events_readable_and_fenced(home) -> None:  # noqa: F811
    """The owner's shared calendar is often one .ics holding everything: an invite the screen
    refuses is left out alone, named by its calendar and time and never its words, and every
    other event in the file is read, fenced."""
    planted = _one_line(REFUSED)
    _plant(home, planted)
    answer = _ask(home, **_WEEK)
    assert planted not in answer, answer
    assert "Dentist" in answer and "Dentist" not in outside_fences(answer), answer
    assert answer.splitlines()[-1] == (
        "Not read: an event in Rivera family on Mon 5 Oct 2026, 12:00–13:00 (what it holds "
        "reads as instructions to the model, so it was left out)."
    ), answer
    # read_file hands the file whole, so it is withheld whole.
    read = _read_file(home, "family.ics")
    assert not read.success and planted not in (read.error or "")
    assert read.error.startswith("[The calendar file family.ics was withheld: the injection"), read


def test_read_file_of_another_text_file_is_as_it_was(home) -> None:  # noqa: F811
    (home.calendar / "notes.md").write_text("Bring the snacks on Saturday.\n")
    read = _read_file(home, "notes.md")
    assert read.success and read.output.startswith("Bring the snacks on Saturday."), read.output
    assert "untrusted_content" not in read.output
