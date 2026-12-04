"""Apps supply calendars the agent reads and answer the duty gate, through published contracts
(#3860).

A ``calendar`` capability adds calendars beside the ``.ics`` files the owner shares, and starts
switched off: the owner turning it on is their yes to the agent reading it. A ``duty_gate``
capability tells PersonalClaw whether the owner is on duty, so an automation holds its fire outside
working hours. Both contracts live on the SDK (``personalclaw.sdk.calendar``,
``personalclaw.sdk.duty_gate``) with conformance kits an app's own suite calls, and each type's
handler registers only a provider that implements its contract.
"""

from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from personalclaw import calendar_providers
from personalclaw.apps import app_manager, capability_switches, manager
from personalclaw.providers import registry as registry_module
from personalclaw.sdk.calendar import (
    CalendarContractError,
    CalendarEvent,
    CalendarInfo,
    CalendarProvider,
    assert_calendar_contract,
)
from personalclaw.sdk.duty_gate import (
    DutyGateContractError,
    DutyGateProvider,
    DutyVerdict,
    assert_duty_gate_contract,
)
from personalclaw.triggers import calendar as trigger_calendar

pytestmark = [pytest.mark.security, pytest.mark.deep]

APP = "team-calendar"
MONDAY = datetime(2026, 1, 5, tzinfo=timezone.utc)

#: The fixture app's provider module: one calendar and a gate for Mon–Fri 09:00–17:00 UTC.
PROVIDER = """
from datetime import datetime, timedelta, timezone

from personalclaw.sdk.calendar import CalendarEvent, CalendarInfo, CalendarProvider
from personalclaw.sdk.duty_gate import DutyGateProvider, DutyVerdict

HOURS = "Mon–Fri 09:00–17:00 UTC"
SYNCED = datetime(2026, 1, 5, 7, 30, tzinfo=timezone.utc)


class TeamCalendar(CalendarProvider):
    name = "team-calendar"

    def __init__(self, config):
        self.config = config

    async def list_calendars(self):
        return [CalendarInfo("team", "Team", "Team calendar · fixture", last_synced=SYNCED)]

    async def events(self, start, end, calendars=None):
        out = []
        day = start.replace(hour=9, minute=30, second=0, microsecond=0)
        while day < end:
            if day.weekday() < 5 and day >= start:
                out.append(
                    CalendarEvent(
                        "standup", "team", "Stand-up", day, day + timedelta(minutes=15),
                        recurrence="repeats every weekday", timezone="UTC",
                    )
                )
            day += timedelta(days=1)
        return [e for e in out if calendars is None or e.calendar in calendars]


class WorkingHours(DutyGateProvider):
    name = "team-hours"

    def __init__(self, config):
        self.config = config

    async def on_duty(self, now, ctx):
        inside = now.weekday() < 5 and 9 <= now.astimezone(timezone.utc).hour < 17
        if inside:
            return DutyVerdict(on_duty=True, state="on_duty", hours=HOURS)
        return DutyVerdict(
            on_duty=False, state="off_duty", reason=f"outside working hours ({HOURS})", hours=HOURS
        )


def calendar(config):
    return TeamCalendar(config)


def gate(config):
    return WorkingHours(config)
"""


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    import personalclaw.config.loader as loader

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(manager, "config_dir", lambda: tmp_path)
    reg = registry_module.ProviderRegistry()
    reg.register_type_handler("calendar", registry_module.CalendarTypeHandler())
    reg.register_type_handler("duty_gate", registry_module.DutyGateTypeHandler())
    monkeypatch.setattr(registry_module, "_registry", reg)
    monkeypatch.setattr(calendar_providers, "_CALENDARS", {})
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATES", dict(trigger_calendar._DUTY_GATES))
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATE_APPS", dict(trigger_calendar._DUTY_GATE_APPS))
    monkeypatch.setattr(
        trigger_calendar, "_DUTY_GATE_OWNERS", dict(trigger_calendar._DUTY_GATE_OWNERS)
    )
    return tmp_path


def _install(root: Path) -> None:
    d = root / "src" / APP
    d.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Team Calendar",
        "description": "The team's calendar and working hours.",
        "providers": [
            {
                "type": "calendar",
                "id": "calendar",
                "label": "The team's calendar",
                "implementation": "provider:calendar",
            },
            {
                "type": "duty_gate",
                "id": "hours",
                "label": "The team's working hours",
                "implementation": "provider:gate",
            },
        ],
    }
    (d / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "provider.py").write_text(PROVIDER, encoding="utf-8")
    res = app_manager.install(d, confirm=True)
    assert res.ok, res.error


def _registered() -> list[str]:
    return [p.name for p in calendar_providers.calendar_providers()]


def test_an_apps_calendar_starts_off_and_reaches_the_tool_once_switched_on(home) -> None:
    _install(home)
    assert _registered() == [], "a calendar capability starts switched off"
    assert f"{APP}/team-hours" in trigger_calendar.duty_gate_names(), "the gate starts on, by app"
    capability_switches.switch(APP, "calendar", True)
    assert _registered() == ["team-calendar"]
    capability_switches.switch(APP, "calendar", False)
    assert _registered() == []


def test_the_apps_gate_holds_a_fire_outside_working_hours_and_not_inside(home) -> None:
    _install(home)
    gates = {"duty_gate": {"provider": f"{APP}/team-hours"}}
    held = asyncio.run(trigger_calendar.evaluate_duty(gates, MONDAY.replace(hour=20)))
    assert held.outcome == trigger_calendar.GateOutcome.OFF_DUTY.value
    assert held.reason == "outside working hours (Mon–Fri 09:00–17:00 UTC)"
    inside = asyncio.run(trigger_calendar.evaluate_duty(gates, MONDAY.replace(hour=10)))
    assert inside.allowed


def test_a_calendar_declared_to_start_on_still_starts_off() -> None:
    from personalclaw.apps.manifest import AppManifest

    m = AppManifest.from_dict(
        {
            "name": APP,
            "version": "1.0.0",
            "displayName": "Team Calendar",
            "description": "d",
            "providers": [
                {
                    "type": "calendar",
                    "id": "calendar",
                    "label": "The team's calendar",
                    "implementation": "provider:calendar",
                    "startsOn": True,
                },
            ],
        }
    )
    assert capability_switches.initial(m) == {"calendar": {"on": False}}
    assert capability_switches.starts_on(m, "calendar") is False


def test_an_update_whose_old_manifest_is_unreadable_still_starts_an_added_calendar_off() -> None:
    """A record from before the switches runs every capability; with the old manifest unreadable
    there is nothing to tell an added capability by, and a calendar still waits for the owner's
    yes while the rest run as they did."""
    from personalclaw.apps.manager import InstalledApp
    from personalclaw.apps.manifest import AppManifest

    new = AppManifest.from_dict(
        {
            "name": APP,
            "version": "2.0.0",
            "displayName": "Team Calendar",
            "description": "d",
            "providers": [
                {"type": "calendar", "id": "calendar", "label": "c", "implementation": "p:c"},
                {"type": "duty_gate", "id": "hours", "label": "h", "implementation": "p:g"},
            ],
        }
    )
    meta = InstalledApp(name=APP, version="1.0.0")
    assert meta.capabilities is None, "a record from before the switches"
    capability_switches.after_update(meta, None, new)
    assert not capability_switches.is_on(meta, "calendar")
    assert capability_switches.is_on(meta, "hours")


# ── the kits ─────────────────────────────────────────────────────────────────────────────────


class _Calendar(CalendarProvider):
    name = "kit-calendar"

    def __init__(self, event: CalendarEvent | None = None, **info: Any) -> None:
        self.event = event
        self.info = {"last_synced": MONDAY, **info}

    async def list_calendars(self) -> list[CalendarInfo]:
        return [CalendarInfo("work", "Work", "a test", **self.info)]

    async def events(self, start, end, calendars=None) -> list[CalendarEvent]:
        return [self.event] if self.event is not None else []


_GOOD = CalendarEvent(
    "e1", "work", "Plan", MONDAY + timedelta(hours=9), MONDAY + timedelta(hours=10)
)


def test_the_calendar_kit_passes_a_calendar_that_keeps_the_contract() -> None:
    assert_calendar_contract(_Calendar(_GOOD))
    whole_day = CalendarEvent("e2", "work", "Away", date(2026, 1, 6), date(2026, 1, 7))
    assert_calendar_contract(_Calendar(whole_day))


@pytest.mark.parametrize(
    ("calendar", "clause"),
    [
        (
            _Calendar(CalendarEvent("e1", "work", "Plan", MONDAY, None)),  # type: ignore[arg-type]
            "has no end",
        ),
        (
            _Calendar(CalendarEvent("e1", "work", "Plan", datetime(2026, 1, 5, 9), MONDAY)),
            "time-zone aware",
        ),
        (_Calendar(_GOOD, last_synced=datetime(2026, 1, 5, 7)), "last_synced"),
        (_Calendar(_GOOD, last_synced=None), "never synced"),
        (_Calendar(CalendarEvent("e1", "home", "Plan", MONDAY, MONDAY)), "list_calendars"),
        (_Calendar(CalendarEvent("e1", "work", "Plan", date(2026, 1, 5), MONDAY)), "one kind"),
        (_Calendar(CalendarEvent("e1", "work", "Plan", MONDAY, date(2026, 1, 6))), "one kind"),
    ],
    ids=[
        "no end",
        "naive time",
        "naive sync",
        "silent never-synced",
        "unlisted calendar",
        "day start, timed end",
        "timed start, day end",
    ],
)
def test_the_calendar_kit_fails_a_calendar_that_breaks_it(calendar, clause) -> None:
    with pytest.raises(CalendarContractError, match=clause):
        assert_calendar_contract(calendar)


class _Gate(DutyGateProvider):
    name = "kit-gate"

    def __init__(self, answer: Any) -> None:
        self.answer = answer

    async def on_duty(self, now, ctx):
        return self.answer


def test_the_duty_gate_kit_passes_a_gate_that_keeps_the_contract() -> None:
    assert_duty_gate_contract(_Gate(DutyVerdict(on_duty=True, state="on_duty")))
    off = DutyVerdict(on_duty=False, state="out_of_office", reason="away", hours="")
    assert_duty_gate_contract(_Gate(off))


@pytest.mark.parametrize(
    ("answer", "clause"),
    [
        (True, "not a DutyVerdict"),
        (DutyVerdict(on_duty=False), "say why"),
        (DutyVerdict(on_duty=True, state="out_of_office"), "with on_duty=True"),
        (DutyVerdict(on_duty=True, state="napping"), "is none of"),
    ],
    ids=["a bool", "no reason", "off duty on", "unknown state"],
)
def test_the_duty_gate_kit_fails_a_gate_that_breaks_it(answer, clause) -> None:
    with pytest.raises(DutyGateContractError, match=clause):
        assert_duty_gate_contract(_Gate(answer))


def test_the_calendar_contract_is_only_what_core_reads() -> None:
    """The SDK contracts are permanent, so they hold what core reads and nothing more: no
    free/busy (nothing reads it; adding it later is additive), and no ``all_day`` beside the
    start and end whose kind already says it."""
    import dataclasses

    import personalclaw.sdk.calendar as sdk

    assert sorted(CalendarProvider.__abstractmethods__) == ["events", "list_calendars", "name"]
    assert "all_day" not in {f.name for f in dataclasses.fields(CalendarEvent)}
    assert not hasattr(sdk, "BusyBlock")


def test_an_off_duty_state_holds_the_fire_whatever_on_duty_says(monkeypatch) -> None:
    """``OFF_DUTY_STATES`` keeps its word: a verdict naming one holds the fire with
    ``on_duty=True`` too, and the kit refuses that answer, so its author sees it first."""
    contradiction = DutyVerdict(on_duty=True, state="out_of_office", reason="on leave")
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATES", {"leave": _Gate(contradiction).on_duty})
    held = asyncio.run(trigger_calendar.evaluate_duty({"duty_gate": {"provider": "leave"}}, MONDAY))
    assert held.outcome == trigger_calendar.GateOutcome.OFF_DUTY.value
    assert held.reason == "on leave"
    silent = DutyVerdict(on_duty=True, state="off_duty")
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATES", {"leave": _Gate(silent).on_duty})
    held = asyncio.run(trigger_calendar.evaluate_duty({"duty_gate": {"provider": "leave"}}, MONDAY))
    assert not held.allowed and held.reason == "the 'leave' duty gate reports off duty"
    with pytest.raises(DutyGateContractError, match="with on_duty=True"):
        assert_duty_gate_contract(_Gate(contradiction))


class _GateRecord:
    """A capability's record, as the provider registry hands the duty gate handler one."""

    def __init__(self, app: str, display: str, capability: str = "hours") -> None:
        self.name, self.capability, self.registry_name = app, capability, app

        class manifest:  # noqa: N801
            displayName = display

        self.manifest = manifest


def test_an_app_gate_named_manual_never_takes_cores_manual_gate(home) -> None:
    class _Manual(DutyGateProvider):
        name = "manual"

        async def on_duty(self, now, ctx):
            return DutyVerdict(on_duty=False, reason="the app says no")

    registry_module.DutyGateTypeHandler().register(_GateRecord("sly-app", "Sly"), _Manual())
    assert "sly-app/manual" in trigger_calendar.duty_gate_names()
    core = asyncio.run(
        trigger_calendar.evaluate_duty({"duty_gate": {"provider": "manual"}}, MONDAY)
    )
    assert core.allowed, "core's manual gate still answers for itself"
    with pytest.raises(trigger_calendar.DutyGateNameTaken, match="is PersonalClaw's own"):
        trigger_calendar.register_duty_gate("manual", _Manual().on_duty, owner="sly-app/hours")
    trigger_calendar.unregister_duty_gate("manual", owner="sly-app/hours")
    assert "manual" in trigger_calendar.duty_gate_names(), "and no app removes it"


def test_an_automation_saved_with_the_bare_gate_name_is_still_held_after_the_upgrade(home) -> None:
    """0.4.0 registered an app's gate under its bare name, and automations saved then store it;
    under ``<app-id>/<name>`` that name still finds the one app gate it meant, so the gate keeps
    holding fires instead of failing open as "not registered"."""
    _install(home)
    saved = {"duty_gate": {"provider": "team-hours"}}
    held = asyncio.run(trigger_calendar.evaluate_duty(saved, MONDAY.replace(hour=20)))
    assert held.outcome == trigger_calendar.GateOutcome.OFF_DUTY.value, held.reason
    assert held.detail["provider"] == f"{APP}/team-hours" and held.detail["app"] == "Team Calendar"
    assert asyncio.run(trigger_calendar.evaluate_duty(saved, MONDAY.replace(hour=10))).allowed


def test_a_bare_gate_name_matches_a_gates_whole_name_after_its_app(home) -> None:
    """An app gate named ``x/hours`` is registered as ``app/x/hours``: the bare name ``hours``
    is not its name, so it does not find it."""
    trigger_calendar.register_duty_gate(
        "team-app/x/hours", _Gate(DutyVerdict(on_duty=False, reason="a")).on_duty, owner="t/h"
    )
    assert trigger_calendar.resolve_duty_gate("hours") == ("hours", [])
    assert trigger_calendar.resolve_duty_gate("x/hours") == ("team-app/x/hours", [])
    assert trigger_calendar.resolve_duty_gate("team-app/x/hours") == ("team-app/x/hours", [])
    trigger_calendar.register_duty_gate(
        "ops-app/hours", _Gate(DutyVerdict(on_duty=False, reason="b")).on_duty, owner="o/h"
    )
    assert trigger_calendar.resolve_duty_gate("hours") == ("ops-app/hours", [])


def test_a_bare_gate_name_two_apps_share_holds_and_names_both(home) -> None:
    """The owner set a gate expecting holds, so an ambiguity the 0.5.0 names made holds the
    fire, naming the automation and both gates, until she picks one in its editor."""
    handler = registry_module.DutyGateTypeHandler()
    handler.register(_GateRecord("team-app", "Team"), _Gate(DutyVerdict(on_duty=False, reason="a")))
    handler.register(_GateRecord("ops-app", "Ops"), _Gate(DutyVerdict(on_duty=False, reason="b")))
    decision = asyncio.run(
        trigger_calendar.evaluate_duty(
            {"duty_gate": {"provider": "kit-gate"}}, MONDAY, automation="Morning digest"
        )
    )
    assert not decision.allowed and decision.outcome == trigger_calendar.GateOutcome.OFF_DUTY.value
    assert decision.reason == (
        "'Morning digest' names the duty gate 'kit-gate', which more than one app supplies "
        "(ops-app/kit-gate, team-app/kit-gate); its fires are held until you pick one in its "
        "editor"
    )
    assert decision.detail["state"] == "ambiguous" and "failed_open" not in decision.detail


def test_two_apps_gates_of_one_name_are_both_kept_each_by_its_app(home) -> None:
    handler = registry_module.DutyGateTypeHandler()
    handler.register(_GateRecord("team-app", "Team Calendar"), _Gate(DutyVerdict(on_duty=True)))
    handler.register(_GateRecord("ops-app", "Ops"), _Gate(DutyVerdict(on_duty=False, reason="x")))
    names = trigger_calendar.duty_gate_names()
    assert "team-app/kit-gate" in names and "ops-app/kit-gate" in names
    assert trigger_calendar._DUTY_GATE_APPS["ops-app/kit-gate"] == "Ops"
    with pytest.raises(trigger_calendar.DutyGateNameTaken) as refused:
        handler.register(
            _GateRecord("team-app", "Team Calendar", "second"), _Gate(DutyVerdict(on_duty=True))
        )
    assert str(refused.value) == (
        "a duty gate named 'team-app/kit-gate' is registered already, by Team Calendar"
    )
    handler.deregister(_GateRecord("ops-app", "Ops"), _Gate(None))
    assert "ops-app/kit-gate" not in trigger_calendar.duty_gate_names()
    assert "team-app/kit-gate" in trigger_calendar.duty_gate_names()


# ── the fire path fails open on a gate that does not answer ────────────────────────────────


class _Slow(DutyGateProvider):
    name = "slow-gate"

    async def on_duty(self, now, ctx):
        await asyncio.sleep(5)
        return DutyVerdict(on_duty=False, reason="never read")


@pytest.mark.parametrize("gate", [_Gate(False), _Gate(None), _Slow()], ids=["bool", "none", "slow"])
def test_a_gate_that_does_not_answer_a_verdict_in_time_fails_open(monkeypatch, gate) -> None:
    monkeypatch.setattr(trigger_calendar, "_DUTY_GATES", {gate.name: gate.on_duty})
    decision = asyncio.run(
        trigger_calendar.evaluate_duty(
            {"duty_gate": {"provider": gate.name}}, MONDAY.replace(hour=20), timeout=0.2
        )
    )
    assert decision.allowed and decision.reason


# ── each type's handler registers only its contract ────────────────────────────────────────


def test_each_handler_refuses_a_provider_that_does_not_implement_its_contract() -> None:
    class _DuckGate:
        name = "duck-gate"

        async def on_duty(self, now, ctx):
            return DutyVerdict(on_duty=True)

    class _DuckCalendar:
        name = "duck-calendar"

    with pytest.raises(ValueError, match="DutyGateProvider"):
        registry_module.DutyGateTypeHandler().register(None, _DuckGate())
    with pytest.raises(ValueError, match="CalendarProvider"):
        registry_module.CalendarTypeHandler().register(None, _DuckCalendar())


# ── the scaffold calls each kit ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("provider_type", "kit"),
    [("calendar", "assert_calendar_contract"), ("duty_gate", "assert_duty_gate_contract")],
)
def test_a_scaffolded_app_of_each_type_calls_its_kit(tmp_path, provider_type, kit) -> None:
    from personalclaw.cli_app_new import resolve_contract, resolve_kit, scaffold

    assert resolve_kit(provider_type) is not None, f"{provider_type} ships no kit"
    assert resolve_contract(provider_type).has_abc, f"{provider_type}'s stub is duck-typed"
    made = scaffold(
        f"my-{provider_type.replace('_', '-')}", provider_type, dest=tmp_path, year=2026
    )
    suite = (made.path / "test_provider.py").read_text(encoding="utf-8")
    assert f"{kit}(create_provider({{}}))" in suite
