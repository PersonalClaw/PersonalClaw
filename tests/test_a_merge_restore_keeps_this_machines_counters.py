"""A merge restore, and an import, keep this machine's own counters, and never add another's.

🔴 A merge restore took in every day of spend this home had none for (``_merge_json_map`` over
``spend.json``), and the generic pass copied the archive's file into a home without one: another
machine's dollars counted against this machine's budget caps. The tool and context-savings
counters were merged the same way, and another machine's scheduler marks
(``durability_state.json``), copied into a home without its own, read as backups this machine had
just taken, so its first snapshot waited out their interval. An import did the same.

Each of these is one machine's account of itself, and not ``merged_in`` now: a merge restore and an
import leave this machine's as it is, or absent, and the merge plan says so. A replace restore
still brings the whole home back.
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from personalclaw.durability import inventory as inv

pytestmark = pytest.mark.quick


#: Each counter, as this machine holds it and as another machine's archive does.
COUNTERS: dict[str, tuple[dict, dict]] = {
    "spend": ({"2026-09-28": 1.5}, {"2026-09-01": 40.0, "2026-09-28": 99.0}),
    "tool_usage": ({"read_file": {"count": 3}}, {"shell": {"count": 90}}),
    "tokenjuice_savings": (
        {"schema": 1, "rows": {"2026-09|m|log": {"count": 3}}},
        {"schema": 1, "rows": {"2026-08|m|log": {"count": 70}}},
    ),
    "durability_state": ({"last_snapshot": 1000.0}, {"last_snapshot": 9_999_999_999.0}),
    "task_due_notices": ({"notified": {"task-1": "2026-09-28"}}, {"notified": {"t-9": "x"}}),
    # Which Morning triage digest each chat channel's DM last received: this machine's runs.
    "digest_channels": (
        {"version": 1, "channels": {"telegram": {"channel": "4401", "run_id": "run-here"}}},
        {"version": 1, "channels": {"telegram": {"channel": "9900", "run_id": "run-there"}}},
    ),
}


#: Left out of a merge for another reason: a registered integration client is a credential, and one
#: an archive brings is a credential nobody registered here (its lifetimes go with it). Driven by
#: ``test_an_archive_brings_no_integration_client_in``.
CREDENTIALS = frozenset({"inbound_clients", "inbound_tokens"})

#: Left out of a merge for a third: the newest PersonalClaw that has served this home
#: (``gateway.version.json``) says which version wrote this home's files, and an archive's says
#: which version wrote its own. Driven by
#: ``test_a_merge_and_an_import_leave_the_version_stamp_out``.
VERSION_STAMP = frozenset({"gateway_version"})

#: And for a fourth: the record of how this home began (``install-origin.json``) is this home's
#: own decision, made once by its first start; an archive's says how another home began. Driven
#: by ``test_a_merge_and_an_import_leave_the_record_of_how_the_home_began_out``.
HOME_ORIGIN = frozenset({"install_origin"})


def test_every_counter_is_left_out_of_a_merge():
    left_out = {e.id for e in inv.INVENTORY if not e.merged_in and e.kind == inv.KIND_JSON_FILE}
    assert left_out == set(COUNTERS) | CREDENTIALS | VERSION_STAMP | HOME_ORIGIN


def _archive_and_home(tmp_path: Path, *, here: bool) -> tuple[Path, Path]:
    snap, home = tmp_path / "snap", tmp_path / "home"
    snap.mkdir()
    home.mkdir()
    (snap / "config.json").write_text("{}", encoding="utf-8")
    (home / "config.json").write_text("{}", encoding="utf-8")
    for entry_id, (mine, theirs) in COUNTERS.items():
        path = inv.by_id(entry_id).path
        (snap / path).write_text(json.dumps(theirs), encoding="utf-8")
        if here:
            (home / path).write_text(json.dumps(mine), encoding="utf-8")
    return snap, home


@pytest.mark.parametrize("here", [True, False], ids=["this machine has its own", "it has none"])
def test_a_merge_restore_leaves_this_machines_counters_as_they_are(tmp_path, here):
    from personalclaw.snapshot import _do_merge

    snap, home = _archive_and_home(tmp_path, here=here)
    before = {e: (home / inv.by_id(e).path).read_bytes() if here else None for e in COUNTERS}
    _do_merge(snap, home, None)
    for entry_id in COUNTERS:
        path = home / inv.by_id(entry_id).path
        if here:
            assert path.read_bytes() == before[entry_id], f"{entry_id} took the archive's in"
        else:
            assert not path.exists(), f"{entry_id} was copied in from the archive"


def test_the_merge_plan_says_it_leaves_them_out(tmp_path):
    from personalclaw.snapshot import merge_plan

    snap, home = _archive_and_home(tmp_path, here=True)
    rows = {r["path"]: r for r in merge_plan(snap, home, None)}
    for entry_id in COUNTERS:
        row = rows[inv.by_id(entry_id).path]
        assert row["action"] == "skip", entry_id
        assert row["detail"] == "this machine's own: the archive's is left out"


def test_an_import_leaves_them_as_they_are(tmp_path, monkeypatch):
    from personalclaw.portability import apply_import_zip

    snap, home = _archive_and_home(tmp_path, here=True)
    before = {e: (home / inv.by_id(e).path).read_bytes() for e in COUNTERS}
    archive = tmp_path / "export.zip"
    root = "personalclaw-export-20260901T000000Z"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"{root}/MANIFEST.json", json.dumps({"version": 2, "contents": {}}))
        for entry_id in COUNTERS:
            path = inv.by_id(entry_id).path
            zf.writestr(f"{root}/{path}", (snap / path).read_bytes())
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr("personalclaw.portability.config_dir", lambda: home)
    apply_import_zip(archive, mode="merge")
    for entry_id in COUNTERS:
        assert (home / inv.by_id(entry_id).path).read_bytes() == before[entry_id], entry_id


@pytest.mark.parametrize("here", [True, False], ids=["this home has its own", "it has none"])
def test_a_merge_and_an_import_leave_the_version_stamp_out(tmp_path, monkeypatch, here):
    """An archive a newer PersonalClaw stamped would refuse this install a home whose own files that
    version never wrote, so neither a merge restore nor an import takes its stamp in."""
    from personalclaw.portability import apply_import_zip
    from personalclaw.snapshot import _do_merge

    stamp = inv.by_id("gateway_version").path
    snap, home = _archive_and_home(tmp_path, here=here)
    theirs = json.dumps({"newest": "9.9.9", "at": 1})
    (snap / stamp).write_text(theirs, encoding="utf-8")
    mine = json.dumps({"newest": "0.3.7", "at": 1})
    if here:
        (home / stamp).write_text(mine, encoding="utf-8")

    def left_as_it_was(how: str) -> None:
        if here:
            assert (home / stamp).read_text(
                encoding="utf-8"
            ) == mine, f"{how} took the archive's in"
        else:
            assert not (home / stamp).exists(), f"{how} copied the archive's in"

    _do_merge(snap, home, None)
    left_as_it_was("a merge restore")
    archive = tmp_path / "export.zip"
    root = "personalclaw-export-20260901T000000Z"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"{root}/MANIFEST.json", json.dumps({"version": 2, "contents": {}}))
        zf.writestr(f"{root}/{stamp}", theirs)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr("personalclaw.portability.config_dir", lambda: home)
    apply_import_zip(archive, mode="merge")
    left_as_it_was("an import")


@pytest.mark.parametrize("here", [True, False], ids=["this home has its own", "it has none"])
def test_a_merge_and_an_import_leave_the_record_of_how_the_home_began_out(
    tmp_path, monkeypatch, here
):
    """An archive from a home that began as a new install would make this one read as new, and
    hand it a new install's defaults on its next start, so neither a merge restore nor an import
    takes its record in."""
    from personalclaw.portability import apply_import_zip
    from personalclaw.snapshot import _do_merge

    record = inv.by_id("install_origin").path
    snap, home = _archive_and_home(tmp_path, here=here)
    theirs = json.dumps({"origin": "new", "decided_at": 1})
    (snap / record).write_text(theirs, encoding="utf-8")
    mine = json.dumps({"origin": "upgrade", "decided_at": 1})
    if here:
        (home / record).write_text(mine, encoding="utf-8")

    def left_as_it_was(how: str) -> None:
        if here:
            assert (home / record).read_text(
                encoding="utf-8"
            ) == mine, f"{how} took the archive's in"
        else:
            assert not (home / record).exists(), f"{how} copied the archive's in"

    _do_merge(snap, home, None)
    left_as_it_was("a merge restore")
    archive = tmp_path / "export.zip"
    root = "personalclaw-export-20260901T000000Z"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"{root}/MANIFEST.json", json.dumps({"version": 2, "contents": {}}))
        zf.writestr(f"{root}/{record}", theirs)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr("personalclaw.portability.config_dir", lambda: home)
    apply_import_zip(archive, mode="merge")
    left_as_it_was("an import")


def test_another_machines_spend_never_counts_against_the_caps_here(tmp_path, monkeypatch):
    """What the counter is for: today's spend, which the day's budget cap is checked against.
    Another machine spent today; this one has spent nothing yet."""
    from personalclaw.guardrails.budgets import SpendMeter
    from personalclaw.snapshot import _do_merge
    from personalclaw.spend_day import today

    snap, home = tmp_path / "snap", tmp_path / "home"
    snap.mkdir()
    home.mkdir()
    (snap / "config.json").write_text("{}", encoding="utf-8")
    (home / "config.json").write_text("{}", encoding="utf-8")
    (snap / "spend.json").write_text(
        json.dumps({today(): {"tokens": 90_000, "dollars": 99.0, "unpriced": 0}})
    )
    (home / "spend.json").write_text(json.dumps({"2026-01-01": {"tokens": 1, "dollars": 0.01}}))
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    _do_merge(snap, home, None)
    assert SpendMeter(config_dir=home).day_totals().dollars == 0.0


def test_a_legacy_automation_file_still_comes_in(tmp_path):
    """The control: `autonudge.json` is a legacy automation store, not a counter. Each loop the
    home lacks still comes in, and the boot's legacy import brings it in switched off."""
    from personalclaw.snapshot import _do_merge

    snap, home = _archive_and_home(tmp_path, here=True)
    (snap / "autonudge.json").write_text(json.dumps({"version": 1, "loops": {"snap": {}}}))
    (home / "autonudge.json").write_text(json.dumps({"version": 1, "loops": {"live": {}}}))
    _do_merge(snap, home, None)
    assert set(json.loads((home / "autonudge.json").read_text())["loops"]) == {"live", "snap"}
