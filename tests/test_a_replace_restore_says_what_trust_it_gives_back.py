"""A replace restore says what trust it gives back, and keeps another home's to this home's.

A replace restore holds back the owner's grants until she gives a fresh yes here. Three stores
grant the same kind of authority and travelled back as the snapshot had them, reported only as
"stores": each project folder's Trust decision, each chat channel's allowed senders, tracked
groups, paired owner and policies, and each autonomy rung granted by hand. So an older snapshot
undid a revocation made since, and another home's snapshot brought that home's trust with it.

The rule now (``durability.restore_trust``), driven through the real snapshot and restore commands:

* this home's own snapshot (it names this home and carries this home's audit key) gives its trust
  back and names each grant it gives back;
* another home's snapshot, or one without this home's audit key, is narrowed to what this home
  already grants, and each grant left out is named with how to give it again; the lifecycle hooks
  and settings it brings back as that home had them are named too;
* a dry run names the same and writes nothing.

Differential rows: the same snapshot restored into its own home, and into another.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from personalclaw import snapshot
from personalclaw.config import loader as config_loader

pytestmark = [pytest.mark.security, pytest.mark.quick]

FOLDER = "/srv/projects/garden"


def _use_home(monkeypatch, home: Path) -> Path:
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    pc = Path(config_loader.config_dir())
    if not (pc / "sel_hmac.key").exists():
        (pc / "sel_hmac.key").write_bytes(os.urandom(32))  # each home's own audit key
    return pc


def _write_rungs(home: Path, rungs: dict[str, str]) -> None:
    (home / "autonomy_rungs.json").write_text(
        json.dumps(
            {k: {"rung": r, "granted_at": "2026-11-01T00:00:00Z"} for k, r in rungs.items()}
        ),
        encoding="utf-8",
    )


def _rungs(home: Path) -> dict[str, str]:
    path = home / "autonomy_rungs.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return {k: v.get("rung") for k, v in data.items()}


def _write_trust(home: Path, *, trusted: bool, senders: dict, dm: str = "pairing", owner=None):
    (home / "project_trust.json").write_text(
        json.dumps({FOLDER: {"trusted": trusted, "at": "2026-11-01T00:00:00Z"}}), encoding="utf-8"
    )
    (home / "entity_settings").mkdir(exist_ok=True)
    record = {"allowed_senders": senders, "tracked_channels": {}, "policies": {"dm": dm}}
    if owner:
        record["owner"] = {"id": owner, "how": "paired", "at": "2026-11-01T00:00:00Z"}
    (home / "entity_settings" / "channel_trust.json").write_text(
        json.dumps({"telegram": record}), encoding="utf-8"
    )


def _trust(home: Path) -> tuple[bool, set[str], str, str]:
    projects = json.loads((home / "project_trust.json").read_text(encoding="utf-8"))
    channel = json.loads((home / "entity_settings" / "channel_trust.json").read_text("utf-8"))
    rec = channel.get("telegram", {})
    owner = rec.get("owner") or {}
    return (
        projects.get(FOLDER, {}).get("trusted") is True,
        set(rec.get("allowed_senders") or {}),
        str((rec.get("policies") or {}).get("dm") or ""),
        str(owner.get("id") or "") if owner.get("how") == "paired" else "",
    )


def _snapshot_of(home: Path, tmp_path: Path) -> Path:
    out = tmp_path / f"snaps-{home.parent.name}"
    assert snapshot.snapshot_main([str(out)]) == 0
    return next(out.glob("personalclaw-snapshot-*.tar.gz"))


GRANTED = dict(trusted=True, senders={"U1": {"name": "Sam"}}, dm="open", owner="U1")
REVOKED = dict(trusted=False, senders={}, dm="pairing")


def test_this_homes_snapshot_gives_its_trust_back_and_names_it(monkeypatch, tmp_path, capsys):
    home = _use_home(monkeypatch, tmp_path / "alice" / "pc")
    _write_trust(home, **GRANTED)
    archive = _snapshot_of(home, tmp_path)
    _write_trust(home, **REVOKED)  # revoked since the snapshot
    capsys.readouterr()

    assert snapshot.restore_main([str(archive), "--mode", "replace"]) == 0

    said = capsys.readouterr().out
    assert _trust(home) == (True, {"U1"}, "open", "U1")
    for words in (f"Trust for the project folder {FOLDER}", "lets Sam (U1)", "makes U1 its owner"):
        assert "Gave back: " in said and words in said, said


def test_another_homes_snapshot_is_kept_to_this_homes_trust(monkeypatch, tmp_path, capsys):
    other = _use_home(monkeypatch, tmp_path / "bob" / "pc")
    _write_trust(other, **GRANTED)
    archive = _snapshot_of(other, tmp_path)
    home = _use_home(monkeypatch, tmp_path / "alice" / "pc")
    _write_trust(home, **REVOKED)
    capsys.readouterr()

    assert snapshot.restore_main([str(archive), "--mode", "replace"]) == 0

    said = capsys.readouterr().out
    assert _trust(home) == (False, set(), "pairing", "")
    assert "Left out, from another home" in said and "Configure page" in said, said


def test_another_homes_snapshot_keeps_what_this_home_already_grants(monkeypatch, tmp_path):
    other = _use_home(monkeypatch, tmp_path / "bob" / "pc")
    _write_trust(other, **GRANTED)
    archive = _snapshot_of(other, tmp_path)
    home = _use_home(monkeypatch, tmp_path / "alice" / "pc")
    _write_trust(home, trusted=True, senders={"U1": {"name": "Sam"}}, dm="open", owner="U1")

    assert snapshot.restore_main([str(archive), "--mode", "replace"]) == 0
    assert _trust(home) == (True, {"U1"}, "open", "U1")


def test_a_dry_run_names_the_trust_and_writes_nothing(monkeypatch, tmp_path, capsys):
    other = _use_home(monkeypatch, tmp_path / "bob" / "pc")
    _write_trust(other, **GRANTED)
    archive = _snapshot_of(other, tmp_path)
    home = _use_home(monkeypatch, tmp_path / "alice" / "pc")
    _write_trust(home, **REVOKED)
    capsys.readouterr()

    assert snapshot.restore_main([str(archive), "--mode", "replace", "--dry-run"]) == 0

    said = capsys.readouterr().out
    assert "Would leave out, from another home" in said and FOLDER in said, said
    assert _trust(home) == (False, set(), "pairing", "")


def test_a_snapshot_without_this_homes_audit_key_is_kept_to_this_homes_trust(
    monkeypatch, tmp_path, capsys
):
    home = _use_home(monkeypatch, tmp_path / "alice" / "pc")
    _write_trust(home, **GRANTED)
    archive = _snapshot_of(home, tmp_path)
    _write_trust(home, **REVOKED)
    (home / "sel_hmac.key").write_bytes(os.urandom(32))  # the home's key is not the snapshot's
    capsys.readouterr()

    assert snapshot.restore_main([str(archive), "--mode", "replace"]) == 0

    assert _trust(home) == (False, set(), "pairing", "")
    assert "Left out, from another home" in capsys.readouterr().out


def test_this_homes_snapshot_gives_its_autonomy_rungs_back_and_names_them(
    monkeypatch, tmp_path, capsys
):
    home = _use_home(monkeypatch, tmp_path / "alice" / "pc")
    _write_rungs(home, {"email.send": "autonomous"})
    archive = _snapshot_of(home, tmp_path)
    _write_rungs(home, {"email.send": "draft_only"})  # demoted since the snapshot
    capsys.readouterr()

    assert snapshot.restore_main([str(archive), "--mode", "replace"]) == 0

    assert _rungs(home) == {"email.send": "autonomous"}
    assert "Gave back: Autonomy for email.send: autonomous" in capsys.readouterr().out


@pytest.mark.parametrize("components", [[], ["--components", "config"]], ids=["all", "config"])
def test_another_homes_autonomy_rungs_are_kept_to_this_homes(
    monkeypatch, tmp_path, capsys, components
):
    other = _use_home(monkeypatch, tmp_path / "bob" / "pc")
    _write_rungs(other, {"email.send": "autonomous", "files.tidy": "one_tap"})
    archive = _snapshot_of(other, tmp_path)
    home = _use_home(monkeypatch, tmp_path / "alice" / "pc")
    _write_rungs(home, {"files.tidy": "auto_with_undo"})
    capsys.readouterr()

    assert snapshot.restore_main([str(archive), "--mode", "replace", *components]) == 0

    assert _rungs(home) == {"files.tidy": "one_tap"}
    said = capsys.readouterr().out
    assert "Autonomy for email.send: autonomous" in said, said
    assert "Settings › Security › Guardrails" in said, said


def test_another_homes_hooks_and_settings_are_named_as_they_come_back(
    monkeypatch, tmp_path, capsys
):
    other = _use_home(monkeypatch, tmp_path / "bob" / "pc")
    (other / "hooks.json").write_text(
        json.dumps({"hooks": [{"id": "h1", "event": "pre_tool", "enabled": True}]}),
        encoding="utf-8",
    )
    (other / "config.json").write_text(json.dumps({"agent": {}}), encoding="utf-8")
    archive = _snapshot_of(other, tmp_path)
    _use_home(monkeypatch, tmp_path / "alice" / "pc")
    capsys.readouterr()

    assert snapshot.restore_main([str(archive), "--mode", "replace"]) == 0

    said = capsys.readouterr().out
    assert "Back as it was, from another home: 1 lifecycle hook" in said, said
    assert "Back as it was, from another home: Settings as that home had them" in said, said
