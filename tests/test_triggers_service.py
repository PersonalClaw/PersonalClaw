"""`TriggerService`'s tick.

"One asyncio loop — the existing single re-armed `_arm_timer` task generalized … computes the
earliest `next_fire_at` … sleeps until it (capped at 30s for external-edit pickup via mtime
`_sync`),
coalescing same-second firings."

**Buildable because the store shipped first.** The store and the service looked like "one unbuilt
foundation"; that was half wrong — the service needs the store, not the reverse. Every
dependency was verified importable before this file existed.

**The boundary this file defends:** the scheduler never executes directly.
`tick()` returns
the fires that passed every gate; a WakeupDispatcher runs them. A service that both decided
and executed
would make crash-safety untestable, since the safety comes from the payload surviving in an
inbox.

Every test drives a REAL `TriggerStore` on `tmp_path`. The type-seam defect found here
(`next_fire_at` is `str` on the entity, `float` in `scheduling`) is invisible to a mocked store.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

import pytest

from personalclaw.triggers import service as SVC
from personalclaw.triggers.models import Outcome, Trigger
from personalclaw.triggers.store import TriggerStore

pytestmark = pytest.mark.deep


_ALL_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

NOW = 1_800_000_000.0


@pytest.fixture(autouse=True)
def _utc_host(monkeypatch):
    """Pin the HOST zone to UTC (#2520): the cron assertions here are UTC wall-clock arithmetic
    (`1_800_003_600.0` is 09:00Z; the grid-resume test reads `(hour, day) == (3, 16)`), and an
    absent `spec.timezone` now resolves the machine's zone rather than UTC. Pinning the host keeps
    these tests about RECOMPUTATION, not about resolution."""
    monkeypatch.setenv("TZ", "UTC")


@pytest.fixture
def store(tmp_path):
    return TriggerStore(base_dir=tmp_path)


def _trigger(tid="t1", *, next_at=0.0, interval=3600, enabled=True, **over):
    base = dict(
        id=tid,
        name=f"T-{tid}",
        kind="clock",
        enabled=enabled,
        spec={"kind": "interval", "interval_secs": interval},
        workflow={"provider": "run-prompt", "config": {"message": "go"}},
        capabilities={"providers": ["run-prompt"]},
        next_fire_at=SVC.to_iso(next_at) if next_at else "",
    )
    base.update(over)
    return Trigger(**base)


def _tick(store, **over):
    return asyncio.run(SVC.tick(store, now=over.pop("now", NOW), **over))


# ── the type seam ──


def test_an_iso_timestamp_converts_to_an_epoch():
    """🔴 THE defect found by driving a tick against a real store.

    `Trigger.next_fire_at` is declared `str` — the entity keeps every timestamp as ISO, which
    is right
    for a JSON row a human may edit. But `scheduling.is_due`/`boot_recovery`/`next_wake_delay`
    all take
    `float` epochs, and nothing converted. A round-tripped trigger came back with `'1234.5'`
    and every
    comparison against `now` raised `TypeError: '>' not supported between instances of 'str' and
    'float'`.
    """
    iso = datetime.fromtimestamp(NOW, tz=timezone.utc).isoformat()
    assert SVC.to_epoch(iso) == pytest.approx(NOW)


def test_a_stringified_epoch_also_converts():
    """`Trigger.to_dict()` round-trips a float assigned to the `str` field as `'1234.5'`, so
    the seam
    has to accept that shape too — it is what the store actually contained."""
    assert SVC.to_epoch("1234.5") == 1234.5


def test_a_numeric_passes_through():
    """A caller holding a fresh epoch should not have to stringify it first."""
    assert SVC.to_epoch(NOW) == NOW


@pytest.mark.parametrize("value", ["", None, "not-a-time", "2026-13-45T99:99:99"])
def test_an_unusable_timestamp_is_treated_as_unset(value):
    """0.0 rather than raising: an unparseable timestamp on ONE row must not stop the tick
    that serves
    every other trigger."""
    assert SVC.to_epoch(value) == 0.0


def test_the_round_trip_is_lossless_to_the_second():
    assert SVC.to_epoch(SVC.to_iso(NOW)) == pytest.approx(NOW)


def test_an_empty_epoch_yields_an_empty_string_not_epoch_zero():
    """`to_iso(0)` must be "" — writing `1970-01-01` into `next_fire_at` would make an unarmed
    trigger
    look permanently overdue."""
    assert SVC.to_iso(0) == ""
    assert SVC.to_iso(-5) == ""


# ── an empty / quiet store ──


def test_an_empty_store_ticks_harmlessly(store):
    result = _tick(store)
    assert result.fires == []
    assert result.ledger_rows == []
    assert result.next_sleep == SVC.MAX_SLEEP_SECS


def test_a_not_yet_due_trigger_does_not_fire(store):
    store.save_all([_trigger(next_at=NOW + 3600)])
    result = _tick(store)
    assert result.fires == []


def test_a_disabled_trigger_is_never_due(store):
    store.save_all([_trigger(next_at=NOW - 10, enabled=False)])
    assert _tick(store).fires == []


def test_an_unarmed_trigger_is_not_treated_as_due_now(store):
    """A trigger with no `next_fire_at` means boot has not planned it. Firing it immediately would
    ignore the stagger that exists to stop a restart stampede."""
    store.save_all([_trigger(next_at=0)])
    assert _tick(store).fires == []


# ── a due trigger ──


def test_a_due_trigger_fires_with_a_ran_row(store):
    store.save_all([_trigger(next_at=NOW - 10)])
    result = _tick(store)
    assert [f.trigger.id for f in result.fires] == ["t1"]
    assert result.ledger_rows[0]["outcome"] == Outcome.RAN.value


def test_the_fire_carries_the_claim_for_the_DISPATCHER_to_release(store):
    """The scheduler never executes. A tick that released the claim itself would let a second
    fire in while the first run is still going."""
    store.save_all([_trigger(next_at=NOW - 10)])
    assert _tick(store).fires[0].claim is not None


def test_the_row_records_the_slot_it_was_scheduled_for(store):
    """`scheduled_for` alongside the fire is what makes `ran_late` measurable rather than an
    impression."""
    store.save_all([_trigger(next_at=NOW - 40)])
    row = _tick(store).ledger_rows[0]
    assert row["scheduled_for"] == pytest.approx(NOW - 40, abs=1)


# ── Persist-before-execute ──


def test_the_next_fire_is_PERSISTED_before_the_fire_is_handed_out(store):
    """🔴 the rule. A crash between the tick and the dispatch loses ONE fire; a crash with the old
    `next_fire_at` still on disk fires TWICE, and a double-fire is the failure a user cannot undo.
    """
    store.save_all([_trigger(next_at=NOW - 10, interval=3600)])
    result = _tick(store)
    assert result.rescheduled == ["t1"]
    persisted = SVC.to_epoch(store.get("t1").trigger.next_fire_at)
    assert persisted > NOW  # advanced past now, not left in the past


def test_the_persisted_value_is_the_ISO_the_schema_declares(store):
    """Leaving a float in a `str` field would hand the next reader the same `TypeError` that was
    fixed here."""
    store.save_all([_trigger(next_at=NOW - 10)])
    _tick(store)
    raw = store.get("t1").trigger.next_fire_at
    assert isinstance(raw, str) and "T" in raw


def test_a_dry_run_changes_nothing_on_disk(store):
    """`persist=False` for `automation doctor` and tests. The fire path still runs, so a dry
    run reports
    exactly what a real one would do."""
    store.save_all([_trigger(next_at=NOW - 10)])
    before = store.get("t1").trigger.next_fire_at
    result = _tick(store, persist=False)
    assert len(result.fires) == 1
    assert store.get("t1").trigger.next_fire_at == before
    assert result.rescheduled == []


# ── Recompute from completion, anchored to creation ──


def test_the_next_fire_is_computed_from_COMPLETION(store):
    """Not from the missed slot: a run that overruns its interval would otherwise produce a catch-up
    storm."""
    trigger = _trigger(next_at=NOW - 10, interval=3600)
    assert SVC.next_after_completion(trigger, completed_at=NOW, now=NOW) == pytest.approx(
        NOW + 3600, abs=2
    )


def test_a_cron_recomputes_from_its_own_expression():
    """🔴 SUPERSEDED CONTRACT. This test previously asserted `== 0.0` on the premise that
    "`cron`/`at`/`sequence` recurrences belong to the recurrence engine" — but no recurrence engine
    ever existed, so the 0.0 meant a cron that fired kept its ELAPSED `next_fire_at` and every later
    tick re-fired the same past slot. `arm.next_fire` is now that engine, and it owns all four clock
    kinds, so there is exactly one answer to "when next" rather than two that can disagree.

    A cron recomputes from its EXPRESSION, never from completion — recomputing from completion would
    drift a 9am job later every day."""
    cron = Trigger(
        id="c",
        name="c",
        kind="clock",
        enabled=True,
        spec={"kind": "cron", "expr": "0 9 * * *"},
        workflow={"provider": "run-prompt", "config": {}},
    )
    # NOW is 08:00Z, so the next slot is today's 09:00Z regardless of when the run completed.
    assert SVC.next_after_completion(cron, completed_at=NOW, now=NOW) == 1_800_003_600.0
    late = SVC.next_after_completion(cron, completed_at=NOW + 1800, now=NOW + 1800)
    assert late == 1_800_003_600.0  # a 30-min-late completion does not push the 9am slot


def test_an_elapsed_one_shot_yields_no_recompute():
    """An `at` genuinely has no next fire. 0.0 is correct here — and the tick RETIRES the row rather
    than leaving it holding a past timestamp (which was the storm)."""
    once = Trigger(
        id="o",
        name="o",
        kind="clock",
        enabled=True,
        spec={"kind": "at", "at": NOW - 60},
        workflow={"provider": "run-prompt", "config": {}},
    )
    assert SVC.next_after_completion(once, completed_at=NOW, now=NOW) == 0.0


def test_a_zero_interval_does_not_schedule_an_immediate_refire():
    broken = _trigger(next_at=NOW - 10, interval=0)
    assert SVC.next_after_completion(broken, completed_at=NOW, now=NOW) == 0.0


# ── The sleep contract ──


def test_the_sleep_is_capped_for_external_edit_pickup(store):
    """The sleep caps at 30s for external-edit pickup via mtime `_sync` — the cap IS the propagation
    contract for a store another process can write, not a scheduling nicety."""
    store.save_all([_trigger(next_at=NOW + 86_400)])
    assert _tick(store).next_sleep == SVC.MAX_SLEEP_SECS


def test_the_sleep_is_floored_so_the_loop_cannot_spin(store):
    store.save_all([_trigger(next_at=NOW + 0.001)])
    assert _tick(store).next_sleep >= SVC.MIN_SLEEP_SECS


def test_the_sleep_targets_the_earliest_upcoming_fire(store):
    store.save_all([_trigger("a", next_at=NOW + 20), _trigger("b", next_at=NOW + 600)])
    assert _tick(store).next_sleep <= 20.0


def test_a_disabled_trigger_does_not_hold_the_loop_awake(store):
    store.save_all([_trigger("off", next_at=NOW + 5, enabled=False)])
    assert _tick(store).next_sleep == SVC.MAX_SLEEP_SECS


# ── Coalescing ──


def test_same_second_triggers_coalesce_into_one_wake(store):
    """Coalescing same-second firings, so N triggers replacing one 60s heartbeat don't wake the
    laptop N times. All five are still DUE — coalescing is about the wake, not about dropping
    fires.
    """
    store.save_all([_trigger(f"t{i}", next_at=NOW - 1) for i in range(5)])
    result = _tick(store)
    assert len(result.fires) == 5
    assert len(result.ledger_rows) == 5


# ── zero silent drops ──


def test_a_suppressed_trigger_still_produces_a_typed_row(store):
    """The tick owns "zero silent drops" — not the caller remembering to log."""
    store.save_all(
        [
            _trigger("ok", next_at=NOW - 1),
            _trigger(
                "quiet",
                next_at=NOW - 1,
                gates={"quiet_hours": [{"start": "00:00", "end": "23:59"}]},
            ),
        ]
    )
    result = _tick(store)
    outcomes = {row["trigger_id"]: row["outcome"] for row in result.ledger_rows}
    assert outcomes["ok"] == Outcome.RAN.value
    assert outcomes["quiet"] == Outcome.SKIPPED_GATE.value
    assert result.suppressed == 1
    assert [f.trigger.id for f in result.fires] == ["ok"]


def test_every_row_carries_a_reason_when_suppressed(store):
    store.save_all(
        [
            _trigger(
                "quiet",
                next_at=NOW - 1,
                gates={"quiet_hours": [{"start": "00:00", "end": "23:59"}]},
            )
        ]
    )
    assert _tick(store).ledger_rows[0]["reason"]


def test_a_broken_store_row_is_skipped_not_fired(store):
    """A row `parse_trigger` refused is `enabled=False` and must never reach the fire path."""
    import json

    store.save_all([_trigger(next_at=NOW - 10)])
    raw = json.loads(store.path.read_text())
    raw["triggers"].append({"id": "bad", "name": "b", "kind": "clok"})
    store.path.write_text(json.dumps(raw))
    result = _tick(store)
    assert [f.trigger.id for f in result.fires] == ["t1"]


# ── Boot ──


def test_boot_rearms_an_overdue_trigger(store):
    store.save_all([_trigger(next_at=NOW - 7200)])
    report = SVC.boot(store, now=NOW)
    assert report["total"] == 1
    assert report["rearmed"]
    assert SVC.to_epoch(store.get("t1").trigger.next_fire_at) > NOW


def test_boot_STAGGERS_so_a_restart_does_not_stampede(store):
    """The boot stagger. All three were overdue by the same amount; if they came back with one
    timestamp, a restart would fire every automation in the same second."""
    store.save_all([_trigger(f"t{i}", next_at=NOW - 7200) for i in range(6)])
    report = SVC.boot(store, now=NOW)
    stamps = {row["next_fire_at"] for row in report["rearmed"]}
    assert len(stamps) > 1


def test_boot_leaves_a_disabled_trigger_unarmed(store):
    """Arming one would resurrect it at the next tick."""
    store.save_all([_trigger(next_at=0, enabled=False)])
    report = SVC.boot(store, now=NOW)
    assert report["rearmed"] == []


def test_boot_returns_the_missed_REVIEW_rather_than_catching_up(store):
    """Missed fires are "review, don't lie and don't storm". A boot that silently caught up would
    BE the storm."""
    store.save_all([_trigger(next_at=NOW - 86_400)])
    report = SVC.boot(store, now=NOW)
    assert "review" in report


def test_boot_is_a_dry_run_when_asked(store):
    store.save_all([_trigger(next_at=NOW - 7200)])
    before = store.get("t1").trigger.next_fire_at
    SVC.boot(store, now=NOW, persist=False)
    assert store.get("t1").trigger.next_fire_at == before


# ── The spool is a separate wake source ──


def test_the_spool_drain_is_exposed_separately_from_the_tick():
    """Sync-context fires spool to disk, "drained on next tick". Exposed rather than
    buried inside
    the due-set walk because a tick with NO due clock trigger must still drain it — burying it would
    skip the spool exactly when the machine was otherwise idle."""
    envelopes, dropped = SVC.drain_spooled_fires(limit=10)
    assert isinstance(envelopes, list)
    assert isinstance(dropped, int)


# ── the store-changed signal ──


def test_the_tick_reports_when_another_process_wrote_the_store(tmp_path):
    """MCP gotcha: another process writes `triggers.json`. A tick acting on a stale view would
    fire a trigger the user just disabled."""
    mine = TriggerStore(base_dir=tmp_path)
    theirs = TriggerStore(base_dir=tmp_path)
    mine.save_all([_trigger(next_at=NOW + 600)])
    mine.load()
    time.sleep(0.01)
    theirs.upsert(_trigger("from-chat", next_at=NOW + 600))
    assert _tick(mine).store_changed is True


def test_the_result_serializes_for_a_surface(store):
    store.save_all([_trigger(next_at=NOW - 10)])
    payload = _tick(store).to_dict()
    assert payload["fires"][0]["trigger_id"] == "t1"
    assert payload["next_sleep"] > 0
    assert "suppressed" in payload


# ── The boot sweep, which had zero callers ──


def test_the_review_is_snapshot_BEFORE_re_arming(store):
    """🔴 THE ORDERING BUG, found by wiring the sweep. `plan_boot`'s recovery pushes an overdue
    `next_fire_at` forward IN PLACE on the same `Trigger` objects, and the missed anchor is derived
    from `next_fire_at`. With the review taken afterwards, a trigger overdue by an hour reported
    **0 review rows** — re-arming destroys the only evidence that anything was missed, so the
    evidence has to be read first."""
    store.save_all([_trigger("t1", next_at=NOW - 3600, interval=60)])
    report = SVC.boot(store, now=NOW)
    total = len(report["review"]["rows"]) + sum(s["count"] for s in report["review"]["summaries"])
    # 61, not 60: the anchor is the ARMED slot minus one interval, so the count spans the armed fire
    # itself through now. That is the honest reading — the armed fire is the first one missed.
    assert total == 61, total
    assert report["rearmed"], "and it still re-armed"


def test_a_SECOND_boot_does_not_re_enumerate_the_same_misses(store):
    """`next_fire_at` rolls forward as part of recovery, so re-opening the lid does not show the
    same missed slots twice."""
    store.save_all([_trigger("t1", next_at=NOW - 3600, interval=60)])
    SVC.boot(store, now=NOW)
    second = SVC.boot(store, now=NOW + 1)
    assert second["review"]["rows"] == []


def test_boot_reports_the_catch_up_plan_INCLUDING_the_refusals(store):
    """A `catch_up: true` trigger that did NOT catch up needs an explanation as much as one
    that did. A list of only the winners cannot answer "why not mine"."""
    store.save_all(
        [
            _trigger("yes", next_at=NOW - 3600, interval=60, catch_up=True),
            _trigger("no", next_at=NOW - 3600, interval=60, catch_up=False),
        ]
    )
    plan = {row["id"]: row for row in SVC.boot(store, now=NOW)["catch_up"]}
    assert plan["yes"]["catching_up"] is True
    assert plan["yes"]["fire_at"] > NOW, "not inline — the gateway is still starting"
    assert plan["no"]["catching_up"] is False
    assert "reviewed, not re-run" in plan["no"]["reason"]


def test_a_DROPPED_missed_slot_resumes_ON_ITS_OWN_GRID(store):
    """🔴 A `catch_up: false` 03:00 daily backup, overdue
    because the laptop was shut, was re-armed by `boot_recovery` to **09:02** — so the slot the
    function had just decided to DROP fired six hours late anyway, off-schedule, ignoring the
    trigger's own cron expression. `missed_dropped` means nothing fires now; the schedule resumes.
    """
    import datetime as dt

    now = dt.datetime(2023, 11, 15, 9, 0, tzinfo=dt.timezone.utc).timestamp()
    missed = dt.datetime(2023, 11, 15, 3, 0, tzinfo=dt.timezone.utc).timestamp()
    store.save_all([_trigger("backup", spec={"kind": "cron", "expr": "0 3 * * *"}, next_at=missed)])
    SVC.boot(store, now=now)
    landed = SVC.to_epoch(store.get("backup").trigger.next_fire_at)
    when = dt.datetime.fromtimestamp(landed, dt.timezone.utc)
    assert (when.hour, when.day) == (3, 16), when.isoformat()
    assert landed > now + 3600, "and nothing fires in the boot window"


def test_the_grid_resume_KEEPS_the_stagger(store):
    """Both halves are required: recovered on boot AND spread so a restart does not fire everything
    in one second. Driven — six co-phased hourly triggers all resume to exactly `now + 3600` without
    the jitter, so the stampede returns one interval later instead of being prevented."""
    store.save_all([_trigger(f"t{i}", next_at=NOW - 7200, interval=3600) for i in range(6)])
    report = SVC.boot(store, now=NOW)
    stamps = {row["next_fire_at"] for row in report["rearmed"]}
    assert len(stamps) == 6, stamps
    # …and still within the jitter window of the real grid slot, not re-phased to boot time.
    assert all(NOW + 3600 <= s < NOW + 3600 + 121 for s in stamps), stamps


def test_the_stagger_is_DETERMINISTIC_across_restarts(store):
    """A crash-loop must not reshuffle every schedule."""
    store.save_all([_trigger("t1", next_at=NOW - 7200, interval=3600)])
    first = SVC.boot(store, now=NOW, persist=False)["rearmed"][0]["next_fire_at"]
    second = SVC.boot(store, now=NOW, persist=False)["rearmed"][0]["next_fire_at"]
    assert first == second


def test_a_boot_sweep_leaves_NOTHING_immediately_due(store):
    """The restart stampede, stated as the property that matters. Measured before the sweep was
    wired: ten minutely triggers overdue by an hour were **10 of 10 due in the same instant**,
    because boot only ran `migrate_and_arm` (which arms rows with NO `next_fire_at`) and left an
    already-armed overdue row with its stale past fire."""
    store.save_all([_trigger(f"t{i}", next_at=NOW - 3600, interval=60) for i in range(10)])
    assert len(SVC.due_ids([r.trigger for r in store.load()], now=NOW)) == 10
    SVC.boot(store, now=NOW)
    assert SVC.due_ids([r.trigger for r in store.load()], now=NOW) == []


def test_drain_spooled_fires_returns_what_the_spool_holds(tmp_path, monkeypatch):
    """The service-level accessor the spool's crash-safety hangs off."""
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    from personalclaw.config import loader

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    from personalclaw.triggers.dispatch import Envelope, spool_fire

    spool_fire(Envelope(seq=0, source="event:e", kind="memory.memory_write", payload={"key": "k"}))
    envelopes, bad = SVC.drain_spooled_fires()
    assert [e.source for e in envelopes] == ["event:e"]
    assert bad == 0


# ── the spacing meter: last_fired_at ──


def test_a_granted_fire_writes_last_fired_at(store):
    """The meter the spacing gate reads. Written beside `run_count` at the single fire-grant point,
    for the same reason: this is the one place a fire is AUTHORISED."""
    store.save_all([_trigger("t1", next_at=NOW - 1, interval=60)])
    assert store.get("t1").trigger.last_fired_at == "", "nothing fired yet"
    result = _tick(store, now=NOW)
    assert [f.trigger.id for f in result.fires] == ["t1"]
    assert SVC.to_epoch(store.get("t1").trigger.last_fired_at) == pytest.approx(NOW)


def test_a_SUPPRESSED_fire_does_NOT_write_it(store):
    """🔴 The reason this is a third timestamp rather than reusing `last_success_at`. A fire blocked
    by quiet hours is neither a success nor a failure — and if a suppressed fire stamped the meter,
    a debounce would space the next REAL fire against a fire that never happened."""
    trigger = _trigger("t1", next_at=NOW - 1, interval=60)
    trigger.gates = {
        "quiet_hours": [{"days": list(_ALL_DAYS), "start": "00:00", "end": "23:59"}],
    }
    store.save_all([trigger])
    result = _tick(store, now=NOW)
    assert not result.fires, "quiet hours must suppress it"
    assert store.get("t1").trigger.last_fired_at == "", "a suppressed fire is not a fire"


def test_debounce_suppresses_the_next_tick_end_to_end(store):
    """The whole chain on a real store: fire → stamp → suppress → allow again past the window."""
    from personalclaw.triggers import claims as C

    trigger = _trigger("deb", next_at=NOW - 1, interval=60)
    trigger.gates = {"debounce_secs": 300}
    store.save_all([trigger])

    first = _tick(store, now=NOW)
    assert [f.trigger.id for f in first.fires] == ["deb"]

    # Release the claim so the OVERLAP gate cannot mask the spacing gate — the lesson: a second
    # gate refusing first makes the gate under test look like it works.
    C.release_claim("deb", base_dir=store.base_dir)
    live = store.get("deb").trigger
    live.next_fire_at = SVC.to_iso(NOW + 30)
    store.upsert(live)

    second = _tick(store, now=NOW + 60)
    assert not second.fires
    row = next(r for r in second.ledger_rows if r.get("trigger_id") == "deb")
    assert row["outcome"] == "skipped_gate"
    assert row["gate"] == "spacing"
    assert "debounce" in row["reason"]

    C.release_claim("deb", base_dir=store.base_dir)
    live = store.get("deb").trigger
    live.next_fire_at = SVC.to_iso(NOW + 350)
    store.upsert(live)
    third = _tick(store, now=NOW + 400)
    assert [f.trigger.id for f in third.fires] == ["deb"], "past the window it fires again"


def test_a_future_last_fired_at_clamps_rather_than_going_negative(store):
    """A clock that moved backwards, or a hand-edited row. Negative "seconds since" would compare as
    less than every window and suppress FOREVER — one skipped fire is recoverable, a permanently
    dead trigger is not."""
    trigger = _trigger("t1", next_at=NOW - 1, interval=60)
    trigger.gates = {"debounce_secs": 300}
    trigger.last_fired_at = SVC.to_iso(NOW + 10_000)
    store.save_all([trigger])
    result = _tick(store, now=NOW)
    assert not result.fires, "clamped to 0s ago, so the debounce still applies"
    row = next(r for r in result.ledger_rows if r.get("trigger_id") == "t1")
    assert row["gate"] == "spacing"


# ── 🔴 parking was a one-way door ──


def _parkable(store, tmp_path, tid="clock:sync"):
    store.upsert(
        Trigger(
            id=tid,
            name=tid,
            kind="clock",
            enabled=True,
            spec={"kind": "interval", "interval_secs": 60},
            next_fire_at=SVC.to_iso(NOW),
            capabilities={"providers": ["notify"]},
            workflow={"inline": {"provider": "notify", "config": {}}},
        )
    )
    return store.get(tid).trigger


def _park(store, *, retry_after, state=None, tid="clock:sync"):
    from personalclaw.triggers.models import TriggerState

    t = store.get(tid).trigger
    t.state = state or TriggerState.PARKED.value
    t.park_retry_after = retry_after
    t.next_fire_at = SVC.to_iso(NOW + 10_000)
    store.upsert(t)


def _slots(store, tmp_path, n, start, tid="clock:sync"):
    from personalclaw.triggers import claims

    fires, unparked = 0, []
    for i in range(n):
        r = asyncio.run(SVC.tick(store, now=start + i * 120, base_dir=tmp_path, persist=True))
        fires += len(r.fires)
        unparked += r.unparked
        claims.release_claim(tid, base_dir=tmp_path)
    return fires, unparked


def test_a_PARKED_trigger_comes_BACK_once_its_cooldown_elapses(store, tmp_path):
    """🔴 THE DEFECT. `autopause.unpark_due` implements the clock decision and had **no caller**, and
    `evaluate`'s `retry_after` was never persisted — so parking was a one-way door.

    Measured before the fix: a trigger fired 5 times over 5 slots while active, then ONE
    `transport_unavailable` parked it and it fired **0 times over the next 5 slots and stayed
    `parked` indefinitely**. `TriggerState.PARKED`'s own docstring says parking "is not a failure —
    it is 'the resource this needs is busy', which resolves on its own"; nothing made it resolve.
    """
    from personalclaw.triggers.models import TriggerState

    _parkable(store, tmp_path)
    _park(store, retry_after=NOW + 10_100)
    fires, unparked = _slots(store, tmp_path, 3, NOW + 10_200)
    assert unparked == ["clock:sync"], "the cooldown elapsed; it must come back"
    assert store.get("clock:sync").trigger.state == TriggerState.ACTIVE.value
    assert fires == 3, "…and it must fire in the SAME tick, not a cooldown later"


def test_a_PENDING_cooldown_keeps_it_parked(store, tmp_path):
    """The control case: unparking on a timer that has not elapsed would make the cooldown
    decorative, and a flapping resource would be hammered."""
    from personalclaw.triggers.models import TriggerState

    _parkable(store, tmp_path)
    _park(store, retry_after=NOW + 20_000)
    fires, unparked = _slots(store, tmp_path, 3, NOW + 10_000)
    assert fires == 0 and unparked == []
    assert store.get("clock:sync").trigger.state == TriggerState.PARKED.value


def test_a_LEGACY_park_with_no_cooldown_reads_as_DUE(store, tmp_path):
    """`unpark_due`'s documented contract: *"a missing/zero `retry_after` reads as due, so
    a park written before this field existed cannot strand a trigger forever."* Fail-OPEN:
    a missing cooldown must not become an infinite one, which is the state every row
    written before `retry_after` existed is in.
    """
    _parkable(store, tmp_path)
    _park(store, retry_after=0.0)
    fires, unparked = _slots(store, tmp_path, 3, NOW + 10_200)
    assert unparked == ["clock:sync"] and fires == 3


def test_AUTOPAUSED_and_QUARANTINED_are_NEVER_revived_on_a_timer(store, tmp_path):
    """Only PARKED is revived. `autopaused` is five true failures and wants a human;
       `quarantined` is an injection match `resume_state` refuses even from a button.
    Reviving either on a timer
       would override a judgement someone made — and for quarantine it would re-run the thing that
       looked like an attack."""
    from personalclaw.triggers.models import TriggerState

    for state in (TriggerState.AUTOPAUSED.value, TriggerState.QUARANTINED.value):
        _parkable(store, tmp_path, tid=f"clock:{state}")
        _park(store, retry_after=0.0, state=state, tid=f"clock:{state}")
        fires, unparked = _slots(store, tmp_path, 3, NOW + 10_200, tid=f"clock:{state}")
        assert unparked == [], f"{state} must not be revived by the clock"
        assert store.get(f"clock:{state}").trigger.state == state


def _ended(store, tmp_path, monkeypatch, *, at, exc=None, tid="clock:sync"):
    """A fire of *tid* that ended at *at*, through the recorder every fire's ending goes through
    (`run_record.record_run`), into a run history on *tmp_path*: raising *exc*, or succeeding.
    Returns the stored trigger after it."""
    from types import SimpleNamespace

    from personalclaw.action_providers.base import ActionResult
    from personalclaw.schedule_history import ScheduleRunStore
    from personalclaw.triggers import run_record, run_source

    monkeypatch.setattr(run_record, "time", SimpleNamespace(time=lambda: at))
    asyncio.run(
        run_record.record_run(
            store.get(tid).trigger,
            started_at=at,
            exc=exc,
            result=None if exc is not None else ActionResult(success=True),
            source=run_source.SCHEDULE,
            store=store,
            runs=ScheduleRunStore(tmp_path),
        )
    )
    return store.get(tid).trigger


def test_the_park_cooldown_is_PERSISTED_by_the_outcome_path(store, tmp_path, monkeypatch):
    """The other half of the wiring. `evaluate` has always returned `retry_after`; the outcome path
    dropped it, so even a caller that asked `unpark_due` had nothing to read.

    A fire that ends in a transport outage parks its trigger with the cooldown on the stored row,
    which the tick then keeps it parked for and brings it back after; a clean ending clears it."""
    from personalclaw.triggers.autopause import PARK_COOLDOWN_SECS
    from personalclaw.triggers.models import TriggerState

    _parkable(store, tmp_path)
    live = _ended(store, tmp_path, monkeypatch, at=NOW, exc=ConnectionError("host unreachable"))
    assert live.state == TriggerState.PARKED.value
    assert live.park_retry_after == NOW + PARK_COOLDOWN_SECS, "the cooldown is on the stored row"

    held = asyncio.run(SVC.tick(store, now=NOW + PARK_COOLDOWN_SECS - 1, persist=True))
    assert held.unparked == [], "a cooldown that has not elapsed keeps it parked"
    assert store.get("clock:sync").trigger.state == TriggerState.PARKED.value
    back = asyncio.run(SVC.tick(store, now=NOW + PARK_COOLDOWN_SECS, persist=True))
    assert back.unparked == ["clock:sync"], "the tick reads the cooldown the outcome path wrote"

    _ended(store, tmp_path, monkeypatch, at=NOW + 1_000, exc=ConnectionError("host unreachable"))
    live = _ended(store, tmp_path, monkeypatch, at=NOW + 1_100)
    assert live.state == TriggerState.ACTIVE.value
    assert live.park_retry_after == 0.0, "a clean ending carries no stale cooldown into the next"


def test_the_unpark_runs_BEFORE_the_due_set_is_computed(store, tmp_path):
    """Order is load-bearing: a parked trigger has `state != ACTIVE`, so `fires_automatically` is
    False and `due_ids` filters it out. Unparking after that walk would never bring anything back.

    One tick: a parked trigger whose cooldown has elapsed and whose slot is due comes back AND
    fires in that tick, not a slot later."""
    _parkable(store, tmp_path)
    _park(store, retry_after=NOW + 10_100)
    result = asyncio.run(SVC.tick(store, now=NOW + 10_200, base_dir=tmp_path, persist=True))
    assert result.unparked == ["clock:sync"]
    assert [f.trigger.id for f in result.fires] == ["clock:sync"], "it fires in the tick it is back"


def test_unparking_does_NOT_reset_the_failure_counter(store, tmp_path, monkeypatch, caplog):
    """Parking never spent the budget in the first place (a parking exit leaves
    `consecutive_failures` untouched, deliberately, so a flapping credential cannot clear a real
    streak). Clearing it on unpark would hand a genuinely failing trigger a fresh budget every time
    an unrelated outage parked it.

    The count is derived from the run history (`autopause.consecutive_failures_from`), so this
    drives it there: two failures of a budget of three, an outage that parks it, the tick that
    brings it back, and one more failure, which is the third and pauses it."""
    from personalclaw.triggers.autopause import PARK_COOLDOWN_SECS
    from personalclaw.triggers.models import TriggerState

    trigger = _parkable(store, tmp_path)
    trigger.failure_policy = {"autopause_after": 3}
    store.upsert(trigger)
    for i in (1, 2):
        live = _ended(store, tmp_path, monkeypatch, at=NOW + i, exc=RuntimeError("boom"))
    assert live.state == TriggerState.ACTIVE.value
    live = _ended(store, tmp_path, monkeypatch, at=NOW + 3, exc=ConnectionError("unreachable"))
    assert live.state == TriggerState.PARKED.value

    back_at = NOW + 3 + PARK_COOLDOWN_SECS
    assert asyncio.run(SVC.tick(store, now=back_at, persist=True)).unparked == ["clock:sync"]
    with caplog.at_level("WARNING", logger="personalclaw.triggers.run_record"):
        live = _ended(store, tmp_path, monkeypatch, at=back_at + 1, exc=RuntimeError("boom"))
    assert live.state == TriggerState.AUTOPAUSED.value, "the third failure in a row pauses it"
    assert live.enabled is False
    assert "autopaused: paused after 3 failed runs" in caplog.text


# ── 🔴 the TICK now records lateness ──


def test_the_TICK_records_a_catch_up_fire_as_ran_late(store, tmp_path):
    """🔴 Driven through the real tick, not the pure helper. A slot 40 minutes late is MISSED
    (`scheduling.slot_missed`), so the tick runs it only for a `catch_up` trigger: once, staggered,
    and recorded `ran_late` against the slot it stands in for — which the caller's `catching_up`
    map carries across ticks, because the staggered re-arm moved `next_fire_at` off the slot.
    `FireContext` carries no `scheduled_for`, which is why `firepath` cannot decide this and the
    tick, holding both stamps, does."""
    trigger = _parkable(store, tmp_path, tid="clock:late")
    trigger.spec = {"kind": "interval", "interval_secs": 3600}
    trigger.catch_up = True
    store.upsert(trigger)
    held: dict = {}
    woke = asyncio.run(
        SVC.tick(store, now=NOW + 2400, base_dir=tmp_path, persist=True, catching_up=held)
    )
    assert woke.fires == [], "staggered, not inline"
    fire_at = SVC.to_epoch(store.get("clock:late").trigger.next_fire_at)
    result = asyncio.run(
        SVC.tick(store, now=fire_at, base_dir=tmp_path, persist=True, catching_up=held)
    )
    row = next(r for r in result.ledger_rows if r["trigger_id"] == "clock:late")
    assert row["outcome"] == "ran_late"
    assert "after its scheduled slot" in row["reason"]
    assert row["scheduled_for"] == NOW, "the slot must be recorded beside it"


def test_the_TICK_does_not_run_a_MISSED_slot_that_does_not_catch_up(store, tmp_path):
    """The other half: the same slot, `catch_up` off, is not run late at all — it is reviewed."""
    from personalclaw.triggers import review

    _parkable(store, tmp_path, tid="clock:late")
    result = asyncio.run(SVC.tick(store, now=NOW + 2400, base_dir=tmp_path, persist=True))
    assert result.fires == []
    assert [c.trigger_id for c in review.pending(base_dir=tmp_path)] == ["clock:late"]


def test_the_TICK_leaves_an_ON_TIME_fire_alone(store, tmp_path):
    """The control case + compatibility guarantee: a punctual fire records exactly as before."""
    _parkable(store, tmp_path, tid="clock:ontime")
    result = asyncio.run(SVC.tick(store, now=NOW + 5, base_dir=tmp_path, persist=True))
    row = next(r for r in result.ledger_rows if r["trigger_id"] == "clock:ontime")
    assert row["outcome"] == "ran"
    assert row["reason"] == ""


# ── 🔴 the suppressed-fire row was built and never stored ──


def _quiet(store, tmp_path, tid="clock:q"):
    store.upsert(
        Trigger(
            id=tid,
            name=tid,
            kind="clock",
            enabled=True,
            spec={"kind": "interval", "interval_secs": 60},
            next_fire_at=SVC.to_iso(NOW),
            gates={"quiet_hours": [{"start": "00:00", "end": "23:59"}]},
            capabilities={"providers": ["notify"]},
            workflow={"inline": {"provider": "notify", "config": {}}},
        )
    )


def _stored(tmp_path, tid):
    from personalclaw.schedule_history import ScheduleRunStore

    async def _go():
        return await ScheduleRunStore(tmp_path).list_for_job(tid, 0, 50)

    return asyncio.run(_go())[1]


def test_a_SUPPRESSED_fire_is_PERSISTED_not_only_returned(store, tmp_path, monkeypatch):
    """🔴 THE DEFECT. Every suppressed fire must appear as a typed ledger row with a
    reason — zero silent drops — and `tick` builds exactly that row. It then RETURNS it, and nothing
    stored it: `TickResult.ledger_rows` has no consumer outside `service.py`.

    Six ticks of a quiet-hours trigger produced six `skipped_gate` rows in memory and ZERO
    rows in the store, so the history a user reads had no record any of it happened —
    indistinguishable from a scheduler that never woke."""
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    _quiet(store, tmp_path)
    for i in range(6):
        asyncio.run(SVC.tick(store, now=NOW + i * 120, base_dir=tmp_path, persist=True))
    assert _stored(tmp_path, "clock:q") == 6


def test_a_DRY_RUN_persists_nothing(store, tmp_path, monkeypatch):
    """`persist=False` is what `automation doctor` uses to report what a real tick WOULD do. Writing
    history from a dry run would make the diagnostic change the thing it diagnoses."""
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    _quiet(store, tmp_path, tid="clock:dry")
    for i in range(4):
        asyncio.run(SVC.tick(store, now=NOW + i * 120, base_dir=tmp_path, persist=False))
    assert _stored(tmp_path, "clock:dry") == 0


def test_a_GRANTED_fire_is_NOT_written_here(store, tmp_path, monkeypatch):
    """`run_record.record_run` owns the row for a fire that actually ran, once it settles.
    Writing one here too would double-count every success in `count_since` — the rate
    meter, which reads this very store."""
    from personalclaw.triggers import claims

    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    _parkable(store, tmp_path, tid="clock:ok")
    for i in range(3):
        asyncio.run(SVC.tick(store, now=NOW + i * 120, base_dir=tmp_path, persist=True))
        claims.release_claim("clock:ok", base_dir=tmp_path)
    assert _stored(tmp_path, "clock:ok") == 0


# ── 🔴 the ledger wrote to the AMBIENT home, not the TICK'S (a real-home write leak) ──
#
# Why the three tests above did not catch this: every one of them patches `config_dir()` to
# `tmp_path`, the SAME directory it passes as `base_dir`. Both roots agree, so the write lands in
# the right place whichever one the code picked, and the assertion cannot tell them apart. They
# test that a row is written; they cannot test WHERE. The fixture below splits the two roots so
# that question has an answer.


def _seed_ledger(root, tid, n, *, start=NOW):
    """`n` settled rows for `tid` in the ledger under `root`, through the real store."""
    from personalclaw.schedule_history import ScheduleRun, ScheduleRunStore

    async def _go():
        runs = ScheduleRunStore(root)
        for i in range(n):
            await runs.append(
                ScheduleRun(
                    run_id=f"seed-{tid}-{i}",
                    job_id=tid,
                    trigger="clock",
                    started_at=start + i,
                    finished_at=start + i,
                    status="succeeded",
                )
            )

    asyncio.run(_go())


@pytest.fixture
def homes(tmp_path, monkeypatch):
    """A tick home and a DECOY ambient home, with the REAL `config_dir()` resolving to the decoy.

    🔴 THE DECOY IS THE POINT. A rail that only asserted "the row is in the tmp home" would pass
    just as well against a writer that wrote nowhere at all, and one that patched `config_dir()`
    to the tick's own home could not distinguish the two roots — which is precisely how the leak
    survived three tests of this exact write path. With the ambient home pointed somewhere else
    entirely, "landed under `base_dir`" and "landed under `config_dir()`" become different
    observable outcomes, and a writer that skips the ledger fails the positive leg.

    `config_dir()` is moved by the ENV VAR, not by monkeypatching the function, so the resolution
    path under test is the one a real ad-hoc script takes. `PERSONALCLAW_WORKSPACE` is set for the
    same reason: an isolated home does not by itself confine the workspace, and nothing in this
    suite should be able to reach the operator's real one.
    """
    from personalclaw.config.loader import config_dir

    home = tmp_path / "home"
    decoy = tmp_path / "decoy"
    workspace = tmp_path / "ws"
    for d in (home, decoy, workspace):
        d.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(decoy))
    monkeypatch.setenv("PERSONALCLAW_WORKSPACE", str(workspace))
    # Vacuity guard: if the env var stopped steering `config_dir()`, the decoy would silently BE
    # the tick's home and every assertion below would hold for the wrong reason.
    assert config_dir().resolve() == decoy.resolve()
    return home, decoy


def test_a_SUPPRESSED_row_lands_in_the_TICKS_home_not_the_AMBIENT_one(homes):
    """🔴 THE DEFECT. `persist_suppression` built its `ScheduleRunStore` from `config_dir()` while
    the tick around it ran under `base_dir`, so a tick driven against an isolated home appended its
    suppression rows to whatever home the environment happened to name — in practice the operator's
    real `~/.personalclaw/cron-history/`. `tick`'s own docstring had already settled this for the
    sibling sidecar: "a claim describing one store must not live in another". The ledger is the same
    kind of sidecar and was never wired to the same rule.

    Both legs matter. The POSITIVE leg fails if the row goes missing (the silent drop
    this writer exists to prevent); the NEGATIVE leg fails if it goes to the ambient home instead.
    A fix that satisfies one by breaking the other is not a fix."""
    home, decoy = homes
    store = TriggerStore(base_dir=home)
    _quiet(store, home, tid="clock:leak")
    for i in range(3):
        asyncio.run(SVC.tick(store, now=NOW + i * 120, base_dir=home, persist=True))

    # POSITIVE: the rows are in the home the tick actually ran under.
    assert _stored(home, "clock:leak") == 3
    # NEGATIVE: and the ambient home was never touched — no per-job log, no index, no directory.
    assert not (decoy / "cron-history").exists()


def test_the_RATE_METER_reads_the_TICKS_ledger_not_the_AMBIENT_one(homes):
    """The read half of the same leak, and the worse half to reason about: `_fires_in_window` is the
    meter three rate caps enforce against, so counting the ambient home's rows let a cap be
    satisfied — or exhausted — by fires belonging to a different install entirely.

    The decoy is seeded MORE heavily than the tick's home so the two answers cannot coincide, and
    the decoy count is asserted directly as a positive control: without it, reading `2` could just
    as easily mean the seed silently failed as it could mean the right ledger was read."""
    from types import SimpleNamespace

    home, decoy = homes
    _seed_ledger(decoy, "clock:rate", 5)
    _seed_ledger(home, "clock:rate", 2)
    trigger = SimpleNamespace(id="clock:rate", gates={"max_runs_per_hour": 10})

    # Positive control: the decoy really does hold 5 readable rows for this job.
    assert asyncio.run(SVC._fires_in_window(trigger, now=NOW + 60, base_dir=decoy)) == 5
    # The meter under test reads the tick's ledger, so it must see 2 — never the decoy's 5.
    assert asyncio.run(SVC._fires_in_window(trigger, now=NOW + 60, base_dir=home)) == 2
