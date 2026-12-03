"""An automation its duty gate's name holds asks the owner once, in the Inbox (#3860).

An automation saved before 0.5.0 names an app's duty gate by its bare name; when two apps' gates
now carry it, its fires are held until the owner picks one in its editor. Its first such hold files
one Inbox row naming the automation and every gate the name could mean, linked to its editor, with
no notification. The row stands until she saves the automation or its gate answers again; then the
next ambiguous hold files a fresh one. A row she dismissed without fixing stands too.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from test_a_held_fire_says_whose_duty_gate_held_it import NOW, _gated, _Hours, store  # noqa: F401

from personalclaw.inbox import InboxStore, ItemStatus, set_item_status
from personalclaw.triggers import calendar as trigger_calendar
from personalclaw.triggers import duty_inbox
from personalclaw.triggers import service as SVC

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: Inside working hours, so only the ambiguity holds a fire.
INSIDE = NOW + 2 * 3600


class _State:
    """The gateway's state as the Inbox writer reads it: what it broadcasts and notifies."""

    def __init__(self) -> None:
        self.frames: list[str] = []
        self.notes: list[dict] = []

    def broadcast_ws(self, frame, payload) -> None:
        self.frames.append(frame)

    def notify(self, *args, **kwargs) -> None:
        self.notes.append(kwargs)


@pytest.fixture
def inbox(tmp_path, monkeypatch) -> SimpleNamespace:
    rows = InboxStore(tmp_path / "inbox.json")
    state = _State()
    monkeypatch.setattr(duty_inbox, "_target", lambda s, st: (state, rows))
    return SimpleNamespace(rows=rows, state=state)


def _two_apps() -> None:
    for app in ("ops-app", "team-app"):
        trigger_calendar.register_duty_gate(
            f"{app}/team-hours", _Hours().on_duty, app=app, owner=f"{app}/hours"
        )


def _tick(store, at: float = INSIDE):  # noqa: F811
    return asyncio.run(SVC.tick(store, now=at))


def _rows(inbox) -> list:
    return [r for r in inbox.rows.items.values() if r.refs.get(duty_inbox.REF) == "clock:digest"]


def _again(store, at: float) -> None:  # noqa: F811
    """The automation due again at *at*."""
    record = store.get("clock:digest").trigger
    record.next_fire_at = SVC.to_iso(at - 1)
    store.upsert(record)


def test_two_holds_make_one_inbox_row_and_no_notification(store, inbox) -> None:  # noqa: F811
    _two_apps()
    _gated(store, at=INSIDE)
    assert _tick(store).fires == []
    _again(store, INSIDE + 3600)
    assert _tick(store, INSIDE + 3600).fires == []
    (row,) = _rows(inbox)
    assert row.message.startswith(
        "'Morning digest' is held: its duty gate 'team-hours' could be more than one app's"
    )
    assert "ops-app/team-hours, team-app/team-hours" in row.message
    assert row.refs["statusUrl"] == "#/triggers?open=clock:digest", "it links to its editor"
    assert row.refs["duty_gates"] == ["ops-app/team-hours", "team-app/team-hours"]
    assert inbox.state.notes == [], "no notification: the row and the run history only"
    assert inbox.state.frames == ["inbox_new_item"], "the row still reaches open surfaces"


def test_after_the_gate_answers_a_later_ambiguity_files_anew(store, inbox) -> None:  # noqa: F811
    _two_apps()
    _gated(store, at=INSIDE)
    _tick(store)
    trigger_calendar.unregister_duty_gate("ops-app/team-hours")  # one gate left: it resolves
    _again(store, INSIDE + 3600)
    assert len(_tick(store, INSIDE + 3600).fires) == 1, "its one gate answers on duty"
    (first,) = _rows(inbox)
    assert first.status == ItemStatus.HANDLED.value and first.refs[duty_inbox.SETTLED] is True
    _two_apps()  # ambiguous again
    _again(store, INSIDE + 7200)
    assert _tick(store, INSIDE + 7200).fires == []
    rows = sorted(_rows(inbox), key=lambda r: r.created_at)
    assert len(rows) == 2 and rows[1].status in ("pending", "seen"), rows


def test_a_gate_that_resolves_and_holds_settles_the_row_too(store, inbox) -> None:  # noqa: F811
    """The ambiguity is gone once one gate answers, on duty or off: an off-duty hold settles it."""
    _two_apps()
    _gated(store, at=INSIDE)
    _tick(store)
    trigger_calendar.unregister_duty_gate("ops-app/team-hours")
    _again(store, NOW)  # before working hours: the one gate left holds it, off duty
    assert _tick(store, NOW).fires == []
    (row,) = _rows(inbox)
    assert row.status == ItemStatus.HANDLED.value and row.refs[duty_inbox.SETTLED] is True


def test_a_row_dismissed_without_a_fix_stands_and_files_no_more(store, inbox) -> None:  # noqa: F811
    _two_apps()
    _gated(store, at=INSIDE)
    _tick(store)
    (row,) = _rows(inbox)
    set_item_status(None, inbox.rows, [row], ItemStatus.DISMISSED.value)
    _again(store, INSIDE + 3600)
    _tick(store, INSIDE + 3600)
    assert len(_rows(inbox)) == 1, "dismissed is not fixed: no row on every tick"


def test_saving_the_automation_settles_its_row(store, inbox) -> None:  # noqa: F811
    _two_apps()
    _gated(store, at=INSIDE)
    _tick(store)
    assert duty_inbox.settle("clock:digest") == 1
    (row,) = _rows(inbox)
    assert row.status == ItemStatus.HANDLED.value
    _again(store, INSIDE + 3600)
    _tick(store, INSIDE + 3600)
    assert len(_rows(inbox)) == 2, "still ambiguous after the save: a fresh row"


@pytest.mark.parametrize(("status", "settled"), [(200, ["clock:digest"]), (400, [])])
def test_the_editors_save_settles_the_row(monkeypatch, status, settled) -> None:
    """The editor's save is where the owner fixes it, so a save that lands settles the row; one
    refused settles nothing."""
    from aiohttp import web

    from personalclaw.dashboard.handlers import triggers as handler

    seen: list[str] = []
    monkeypatch.setattr(
        handler, "_update_schedule", lambda *a, **k: web.json_response({}, status=status)
    )
    monkeypatch.setattr(duty_inbox, "settle", lambda raw, **k: seen.append(raw) or 1)
    saved = handler._save_schedule(None, "clock:digest", {"name": "Morning digest"})
    assert saved.status == status and seen == settled
