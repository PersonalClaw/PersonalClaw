"""A home is a new install only when nothing has served it, decided once, and an upgrade never is.

A few defaults are a new install's only (``durability.install_origin.NEW_INSTALL_SETTINGS``), so
the decision is held exactly: the first start that
finds none decides from what the home holds before it writes, stores it create-exclusive, and
never decides again. An existing install, its owner's included, boots with its ``config.json``
byte for byte as it was, nothing seeded, and every control reading what it read before.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from personalclaw.durability import install_origin


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    """A home no start has served: its folder, and nothing in it."""
    where = tmp_path / "home"
    monkeypatch.setenv("PERSONALCLAW_HOME", str(where))
    install_origin.forget()
    yield where
    install_origin.forget()


def _config(home: Path) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8"))


def _stored(home: Path) -> str:
    return json.loads((home / install_origin.FILE).read_text(encoding="utf-8"))["origin"]


def test_an_empty_home_is_a_new_install_and_starts_with_its_defaults(home):
    assert install_origin.decide() == install_origin.NEW
    assert _stored(home) == install_origin.NEW
    config = _config(home)
    assert config["guardrails"]["budgets"]["max_dollars_per_day"] == (
        install_origin.NEW_INSTALL_DAILY_DOLLAR_CAP
    )
    assert config["agent"]["unattended_requires_verified_adapter"] is True
    assert (home / install_origin.FILE).stat().st_mode & 0o777 == 0o600


def test_a_home_holding_only_the_keys_a_setup_guide_places_is_a_new_install(home):
    home.mkdir()
    (home / ".env").write_text("ANTHROPIC_API_KEY=placeholder\n", encoding="utf-8")
    assert install_origin.decide() == install_origin.NEW


@pytest.mark.parametrize(
    "left",
    [
        "config.json",
        "gateway.version.json",
        "memory.db",
        "machine_id",
        "sessions.json",
        ".env.pre-keychain",
        "something-unknown",
    ],
)
def test_a_home_holding_anything_an_earlier_run_leaves_is_an_upgrade(home, left):
    home.mkdir()
    (home / left).write_text("{}" if left.endswith(".json") else "x", encoding="utf-8")
    before = {p.name: p.read_bytes() for p in home.iterdir()}
    assert install_origin.decide() == install_origin.UPGRADE
    assert _stored(home) == install_origin.UPGRADE
    ours = (install_origin.FILE, install_origin.LOCK)
    after = {p.name: p.read_bytes() for p in home.iterdir() if p.name not in ours}
    assert after == before, "an upgrade's home was written into"


def test_an_upgrade_that_later_loses_its_config_stays_an_upgrade(home):
    home.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    assert install_origin.decide() == install_origin.UPGRADE
    (home / "config.json").unlink()
    install_origin.forget()
    assert install_origin.decide() == install_origin.UPGRADE
    assert not (home / "config.json").exists(), "an upgrade was seeded"


def test_a_new_install_stays_new_and_is_seeded_once(home):
    """Decided once: a later start reads the decision, and what the owner changed since stands."""
    assert install_origin.decide() == install_origin.NEW
    config = _config(home)
    config["guardrails"]["budgets"]["max_dollars_per_day"] = 0.0  # the owner removes the cap
    (home / "config.json").write_text(json.dumps(config), encoding="utf-8")
    install_origin.forget()
    assert install_origin.decide() == install_origin.NEW
    assert _config(home)["guardrails"]["budgets"]["max_dollars_per_day"] == 0.0


def test_an_unreadable_decision_is_an_upgrade_and_is_said(home, capsys):
    home.mkdir()
    (home / install_origin.FILE).write_text("{not json", encoding="utf-8")
    assert install_origin.origin() == install_origin.UPGRADE
    assert install_origin.decide() == install_origin.UPGRADE
    assert install_origin.status()["problem"], "an unreadable decision was not reported"
    from personalclaw.cli_doctor import _doctor_install_origin

    issues = _doctor_install_origin()
    assert issues and "held to an existing install's defaults" in issues[0]


def test_of_two_deciders_the_first_decision_stands(home):
    """A first CLI start and a first gateway boot racing: one decision is stored, all read it."""
    results: list[str] = []
    barrier = threading.Barrier(4)

    def start() -> None:
        barrier.wait()
        results.append(install_origin.decide())

    threads = [threading.Thread(target=start) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(results)) == 1, results
    assert _stored(home) == results[0]
    assert not [p.name for p in home.iterdir() if p.name.endswith(".tmp")]


def test_a_second_decider_reads_the_first_ones_decision_not_what_it_sees(home):
    """What the first start wrote since makes the home look like an upgrade to a fresh reader; the
    second start reads the decision instead of deciding again."""
    assert install_origin.decide() == install_origin.NEW
    (home / "sessions.json").write_text("{}", encoding="utf-8")
    install_origin.forget()
    assert install_origin.held_before_the_first_start(home)
    assert install_origin.decide() == install_origin.NEW
    assert _stored(home) == install_origin.NEW


def test_a_gateway_claim_decides_before_it_stamps_the_home(home, monkeypatch):
    from personalclaw import gateway_base

    monkeypatch.setattr(gateway_base, "_held", {})
    gateway_base.claim_home()
    assert _stored(home) == install_origin.NEW
    assert (home / gateway_base.VERSION_FILE).exists()


def test_an_existing_install_boots_with_its_settings_as_they_were(home, monkeypatch):
    """The owner's rule: a populated home boots, and nothing it held changes."""
    from personalclaw import gateway_base
    from personalclaw.config.loader import AppConfig

    home.mkdir()
    config = {
        "agent": {"approval_mode": "trust_reads"},
        "guardrails": {"scan_mode": "redact"},
        "agents": {"default": {"provider_agent": "personalclaw"}},
    }
    (home / "config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")
    (home / "sessions.json").write_text("{}", encoding="utf-8")
    (home / "memory.db").write_bytes(b"")
    before = (home / "config.json").read_bytes()
    read_before = AppConfig.load().to_dict()
    monkeypatch.setattr(gateway_base, "_held", {})
    gateway_base.claim_home()
    assert (home / "config.json").read_bytes() == before, "an existing install's config changed"
    assert install_origin.origin() == install_origin.UPGRADE
    assert AppConfig.load().to_dict() == read_before
    loaded = AppConfig.load()
    assert loaded.guardrails.budgets.max_dollars_per_day == 0
    assert loaded.agent.unattended_requires_verified_adapter is False


def test_setup_decides_before_it_writes_the_first_settings(home, monkeypatch):
    """``personalclaw setup`` on a home nothing served: decided new before its first write, so its
    own default agent does not make the home look like an upgrade."""
    from personalclaw.cli_chat import _ensure_default_agent_in_config

    assert install_origin.decide() == install_origin.NEW
    assert _ensure_default_agent_in_config() is None
    install_origin.forget()
    assert install_origin.decide() == install_origin.NEW
    assert _config(home)["agents"]


def test_setup_shows_the_new_installs_cap_and_how_to_change_or_remove_it(home):
    from personalclaw.cli_setup import spend_cap_line

    install_origin.decide()
    line = spend_cap_line()
    assert f"${install_origin.NEW_INSTALL_DAILY_DOLLAR_CAP:.2f}" in line
    assert "set 0 to remove it" in line and "Settings" in line


def test_the_cap_refusal_names_the_cap_and_how_to_change_or_remove_it():
    from personalclaw.guardrails.failure import BudgetExceededError

    cap = install_origin.NEW_INSTALL_DAILY_DOLLAR_CAP
    refusal = BudgetExceededError("day", "dollars", cap, cap + 0.5)
    said = f"{refusal.reason()}: {refusal.fix()}"
    assert f"${cap:.2f}" in said and "0 removes the cap" in said


def test_the_decision_rides_a_snapshot_and_never_a_sync_or_a_merge():
    """A restored home keeps the decision of the home it was, and another machine's is never
    taken in: the decision is this home's account of how it began."""
    from personalclaw.durability.inventory import claim_for

    entry = claim_for(install_origin.FILE)
    assert entry is not None and entry.id == "install_origin"
    assert entry.machine_local and not entry.merged_in


def test_a_replace_restore_brings_a_snapshots_decision_and_leaves_this_homes_without_one(tmp_path):
    """A snapshot taken since the decision existed brings it back with the home it was, so a
    restored existing home reads as one. A snapshot from before it holds none: a replace restore
    moves aside and brings back only what the snapshot holds, so this home's own decision is left
    as it is, and a home decided new stays new."""
    from personalclaw import snapshot

    newer, older = tmp_path / "newer", tmp_path / "older"
    for snap in (newer, older):
        snap.mkdir()
        (snap / "config.json").write_text("{}", encoding="utf-8")
    (newer / install_origin.FILE).write_text('{"origin": "upgrade"}', encoding="utf-8")
    assert install_origin.FILE in snapshot._extra_restore_paths(newer)
    assert install_origin.FILE not in snapshot._extra_restore_paths(older)
