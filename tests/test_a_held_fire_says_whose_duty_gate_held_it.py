"""A fire the duty gate held says whose gate held it, the working hours and the reason (#3860).

An automation gated on an app's duty gate held its fire outside working hours, and its run row
said only the reason: not whose gate, nor the hours it judged by. The row now keeps what the gate
said (``ScheduleRun.gate``): the gate's provider, the app that supplied it, the working hours, the
state it named and its reason. A fire that went ahead because the gate failed (it raised, timed out
or was not registered) is recorded too: its row keeps the same with ``failed_open``, and its line
says first "fired: the duty gate failed open (<reason>)".
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from personalclaw.action_providers.base import ActionResult
from personalclaw.schedule_history import ScheduleRunStore
from personalclaw.sdk.duty_gate import DutyGateProvider, DutyVerdict
from personalclaw.triggers import calendar as trigger_calendar
from personalclaw.triggers import run_record, run_source
from personalclaw.triggers import service as SVC
from personalclaw.triggers.models import Trigger
from personalclaw.triggers.store import TriggerStore
from personalclaw.triggers.wakeup import wakeup_for

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: Friday 15 Jan 2027, 08:00 UTC: before the gate's working hours.
NOW = 1_800_000_000.0
HOURS = "Mon–Fri 09:00–17:00 UTC"


class _Hours(DutyGateProvider):
    name = "team-hours"

    async def on_duty(self, now, ctx):
        inside = now.weekday() < 5 and 9 <= now.astimezone(timezone.utc).hour < 17
        if inside:
            return DutyVerdict(on_duty=True, state="on_duty", hours=HOURS)
        return DutyVerdict(
            on_duty=False, state="off_duty", reason=f"outside working hours ({HOURS})", hours=HOURS
        )


class _Raises(DutyGateProvider):
    name = "team-hours"

    async def on_duty(self, now, ctx):
        raise RuntimeError("the calendar app crashed")


@pytest.fixture(autouse=True)
def _utc_host(monkeypatch):
    monkeypatch.setenv("TZ", "UTC")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATES", dict(trigger_calendar._DUTY_GATES))
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATE_APPS", {})
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATE_OWNERS", {})
    return TriggerStore(base_dir=tmp_path)


def _gated(store, at: float = NOW) -> None:
    store.upsert(
        Trigger(
            id="clock:digest",
            name="Morning digest",
            kind="clock",
            enabled=True,
            spec={"kind": "interval", "interval_secs": 3600},
            next_fire_at=SVC.to_iso(at - 1),
            gates={"duty_gate": {"provider": "team-hours"}},
            capabilities={"providers": ["run-prompt"]},
            workflow={"provider": "run-prompt", "config": {"message": "go"}},
        )
    )


def _rows(tmp_path) -> list:
    """The trigger's run rows as the history API lists them."""

    async def _go():
        return await ScheduleRunStore(tmp_path).list_for_job("clock:digest", 0, 50)

    return asyncio.run(_go())[0]


def _register(gate: DutyGateProvider) -> None:
    trigger_calendar.register_duty_gate(gate.name, gate.on_duty, app="Team Calendar")


def test_a_held_fires_row_says_whose_gate_held_it_its_hours_and_its_reason(store, tmp_path):
    _register(_Hours())
    _gated(store)
    result = asyncio.run(SVC.tick(store, now=NOW))
    assert result.fires == [], "the gate holds the fire before working hours"
    (row,) = _rows(tmp_path)
    assert row["status"] == "skipped_gate"
    assert row["error"] == f"outside working hours ({HOURS})"
    assert row["gate"] == {
        "gate": "duty",
        "provider": "team-hours",
        "app": "Team Calendar",
        "hours": HOURS,
        "state": "off_duty",
        "reason": f"outside working hours ({HOURS})",
    }


def test_inside_working_hours_the_fire_goes_ahead_with_nothing_to_say(store):
    _register(_Hours())
    _gated(store, at=NOW + 2 * 3600)
    result = asyncio.run(SVC.tick(store, now=NOW + 2 * 3600))  # 10:00 UTC
    (fire,) = result.fires
    assert fire.gate == {}, "a gate that answered on duty has nothing for the run's record"


@pytest.mark.parametrize(
    ("gate", "said"),
    [
        (_Raises(), "duty gate 'team-hours' failed (RuntimeError); the fire proceeds"),
        (None, "duty gate 'team-hours' is not registered; the fire proceeds"),
    ],
    ids=["raises", "not registered"],
)
def test_a_fire_a_failed_gate_let_through_says_so_on_its_row(store, tmp_path, gate, said) -> None:
    if gate is not None:
        _register(gate)
    _gated(store)
    (fire,) = asyncio.run(SVC.tick(store, now=NOW)).fires
    assert fire.gate["failed_open"] is True and fire.gate["reason"].startswith(said[:30])
    payload = wakeup_for(fire, seq=1, now=NOW).payload
    assert payload["gate"] == fire.gate, "the gate's word rides the fire to its run's record"
    asyncio.run(
        run_record.record_run(
            store.get("clock:digest").trigger,
            started_at=NOW,
            result=ActionResult(success=True, summary="Sent the digest"),
            gate=payload["gate"],
            source=run_source.SCHEDULE,
            store=store,
            runs=ScheduleRunStore(tmp_path),
        )
    )
    (row,) = _rows(tmp_path)
    assert row["summary"].startswith("fired: the duty gate failed open ("), row["summary"]
    assert said[:30] in row["summary"] and row["summary"].endswith(" · Sent the digest"), row[
        "summary"
    ]
    assert row["gate"]["failed_open"] is True


def test_a_failed_open_run_reads_back_failed_open_from_the_store(store, tmp_path) -> None:
    """What the store keeps of a failed-open fire is read back as failed-open, as the history
    API lists it and as a run record parses it (``ScheduleRun.from_dict``)."""
    from personalclaw.schedule_history import ScheduleRun

    _register(_Raises())
    _gated(store)
    (fire,) = asyncio.run(SVC.tick(store, now=NOW)).fires
    asyncio.run(
        run_record.record_run(
            store.get("clock:digest").trigger,
            started_at=NOW,
            result=ActionResult(success=True, summary="Sent the digest"),
            gate=wakeup_for(fire, seq=1, now=NOW).payload["gate"],
            source=run_source.SCHEDULE,
            store=store,
            runs=ScheduleRunStore(tmp_path),
        )
    )
    (row,) = _rows(tmp_path)
    assert row["gate"]["failed_open"] is True
    parsed = ScheduleRun.from_dict(row)
    assert parsed.gate["failed_open"] is True and parsed.gate["provider"] == "team-hours"
    assert ScheduleRun.from_dict(parsed.to_dict()).gate == parsed.gate


def test_a_gate_that_does_not_answer_in_time_is_recorded_as_failed_open(monkeypatch) -> None:
    class _Slow(DutyGateProvider):
        name = "slow"

        async def on_duty(self, now, ctx):
            await asyncio.sleep(5)
            return DutyVerdict(on_duty=False, reason="never read")

    monkeypatch.setattr(trigger_calendar, "_DUTY_GATES", {"slow": _Slow().on_duty})
    decision = asyncio.run(
        trigger_calendar.evaluate_duty(
            {"duty_gate": {"provider": "slow"}},
            datetime(2027, 1, 15, 8, tzinfo=timezone.utc),
            timeout=0.2,
        )
    )
    assert decision.allowed
    assert decision.detail["failed_open"] is True
    assert "did not answer within 0.2s" in decision.detail["reason"]


def test_a_gate_reason_holding_a_secret_is_redacted_on_the_way_to_disk(store, tmp_path) -> None:
    class _Leaky(DutyGateProvider):
        name = "team-hours"

        async def on_duty(self, now, ctx):
            return DutyVerdict(on_duty=False, reason="token ghp_" + "a" * 36 + " expired")

    _register(_Leaky())
    _gated(store)
    asyncio.run(SVC.tick(store, now=NOW))
    (row,) = _rows(tmp_path)
    assert "ghp_" + "a" * 36 not in row["gate"]["reason"], row["gate"]


def test_an_app_gate_is_registered_with_the_apps_name(monkeypatch) -> None:
    from personalclaw.providers.registry import DutyGateTypeHandler

    monkeypatch.setattr(trigger_calendar, "_DUTY_GATES", {})
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATE_APPS", {})
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATE_OWNERS", {})

    class _Record:
        name = "team-calendar"
        registry_name = "team-calendar"

        class manifest:  # noqa: N801
            displayName = "Team Calendar"

    DutyGateTypeHandler().register(_Record(), _Hours())
    assert trigger_calendar._DUTY_GATE_APPS == {"team-calendar/team-hours": "Team Calendar"}
    DutyGateTypeHandler().deregister(_Record(), _Hours())
    assert trigger_calendar._DUTY_GATE_APPS == {}
    assert "team-calendar/team-hours" not in trigger_calendar._DUTY_GATES


def test_an_automation_saved_before_0_5_0_keeps_holding_by_its_bare_gate_name(store, tmp_path):
    """0.4.0 kept an app's gate under its bare name, and this automation stores it: under the
    app's identity it still finds that gate, and its fire is still held."""
    gate = _Hours()
    trigger_calendar.register_duty_gate(
        "team-calendar/team-hours", gate.on_duty, app="Team Calendar", owner="team-calendar/hours"
    )
    _gated(store)  # stores gates.duty_gate.provider "team-hours"
    assert asyncio.run(SVC.tick(store, now=NOW)).fires == []
    (row,) = _rows(tmp_path)
    assert row["status"] == "skipped_gate" and row["gate"]["provider"] == "team-calendar/team-hours"


def test_a_saved_gate_name_two_apps_now_carry_holds_its_fire_and_names_both(store, tmp_path):
    for app in ("ops-app", "team-app"):
        trigger_calendar.register_duty_gate(
            f"{app}/team-hours", _Hours().on_duty, app=app, owner=f"{app}/hours"
        )
    _gated(store, at=NOW + 2 * 3600)  # inside working hours: only the ambiguity holds it
    assert asyncio.run(SVC.tick(store, now=NOW + 2 * 3600)).fires == []
    (row,) = _rows(tmp_path)
    assert row["status"] == "skipped_gate"
    assert row["error"] == (
        "'Morning digest' names the duty gate 'team-hours', which more than one app supplies "
        "(ops-app/team-hours, team-app/team-hours); its fires are held until you pick one in its "
        "editor"
    )


def test_the_gates_words_on_a_held_fires_row_are_capped(store, tmp_path) -> None:
    """The gate's hours, state and reason are an app's words: kept at the length a run's
    summary is."""

    class _Wordy(DutyGateProvider):
        name = "team-hours"

        async def on_duty(self, now, ctx):
            return DutyVerdict(on_duty=False, reason="r" * 5000, hours="h" * 5000)

    _register(_Wordy())
    _gated(store)
    asyncio.run(SVC.tick(store, now=NOW))
    (row,) = _rows(tmp_path)
    assert len(row["gate"]["reason"]) == 200 and len(row["gate"]["hours"]) == 200, row["gate"]
    assert len(row["error"]) <= 200, "the row's own line holds the reason, bounded too"
