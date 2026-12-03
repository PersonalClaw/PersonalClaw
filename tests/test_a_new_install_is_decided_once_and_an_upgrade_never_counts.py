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

pytestmark = pytest.mark.quick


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


@pytest.mark.parametrize(
    "posture",
    [{"yolo": True}, {"trust": True}, {"loop_mode": True}, {}],
    ids=["YOLO", "Trust", "a loop's own Mode", "no grant"],
)
@pytest.mark.parametrize("name", [install_origin.FILE, install_origin.LOCK])
def test_an_agents_write_or_delete_of_the_record_is_refused_in_every_mode(home, posture, name):
    """The record is the owner's (``owner_only``): no switch lets an agent rewrite it or delete it,
    which would turn a new install into an existing one at its next start."""
    from types import SimpleNamespace

    from personalclaw import approval_decision as D
    from personalclaw.hooks import HooksConfig

    install_origin.decide()
    path = str(home / name)
    for title, args, risk in (
        ("bash", {"command": f"rm -f {path}"}, "destructive"),
        ("write_file", {"path": path, "content": '{"origin": "upgrade"}'}, "caution"),
    ):
        event = SimpleNamespace(title=title, tool_kind="", tool_input=args, risk_level=risk)
        call = D.Call(
            tool=title, input=args, risk=risk, session="dashboard:chat-1-record", event=event
        )
        ctx = D.Context(
            cwd=str(home), hooks_config=HooksConfig(), hooks=D.HOOKS_PASSED, asked_by={}, **posture
        )
        decision = D.decide(call, ctx)
        assert (decision.verdict, decision.decided_by) == (D.REFUSE, "owner_only"), (title, name)


def test_a_record_missing_after_the_stamp_said_one_is_a_problem_and_never_decided_again(
    home, monkeypatch
):
    """A home a start stamped as holding a decision, whose record then went missing, is not
    decided again (which would make a new install an existing one): it reads as an existing
    install's defaults, the problem is reported, and nothing is written."""
    from personalclaw import gateway_base
    from personalclaw.cli_doctor import _doctor_install_origin
    from personalclaw.config import new_install

    monkeypatch.setattr(gateway_base, "_held", {})
    gateway_base.claim_home()
    stamp = json.loads((home / gateway_base.VERSION_FILE).read_text(encoding="utf-8"))
    assert stamp.get(new_install.STAMP_KEY) == new_install.RECORDED
    (home / install_origin.FILE).unlink()
    install_origin.forget()
    assert install_origin.origin() == install_origin.UPGRADE
    assert install_origin.status()["problem"] == new_install.MISSING
    assert install_origin.decide() == install_origin.UPGRADE
    assert not (home / install_origin.FILE).exists(), "the missing record was decided again"
    assert _doctor_install_origin(), "doctor said nothing of the missing record"


@pytest.mark.parametrize(
    "restamp", ["a rolled-back start", "a service's rollback", "an upgrade with the record gone"]
)
def test_every_later_stamp_still_says_the_home_held_a_decision(home, monkeypatch, restamp):
    """Once a start stamped the home as holding its decision, every stamp after it says so:
    a start rolled back on purpose, a service restart's rollback, and an upgrade's stamp written
    after the record went missing. Else, from that stamp on, a deleted record would be decided
    again, as an existing install's."""
    import personalclaw
    from personalclaw import gateway_base
    from personalclaw.config import new_install

    def stamp() -> dict:
        return json.loads((home / gateway_base.VERSION_FILE).read_text(encoding="utf-8"))

    def start(version: str) -> None:
        monkeypatch.setattr(personalclaw, "__version__", version)
        monkeypatch.setattr(gateway_base, "_held", {})
        gateway_base.claim_home()
        for _claim, handle in gateway_base._held.values():
            handle.close()

    start("0.3.7")
    assert stamp().get(new_install.STAMP_KEY) == new_install.RECORDED
    if restamp == "a rolled-back start":
        monkeypatch.setenv(gateway_base.ROLL_BACK_ENV, "0.3.7")
        start("0.3.6")
    elif restamp == "a service's rollback":
        monkeypatch.setattr(personalclaw, "__version__", "0.3.6")
        assert gateway_base.roll_back_for_a_service("0.3.7") == "0.3.7"
    else:
        (home / install_origin.FILE).unlink()
        install_origin.forget()
        start("0.3.8")
    assert stamp()["newest"] != "0.3.7", "the stamp was not written again"
    assert stamp().get(new_install.STAMP_KEY) == new_install.RECORDED, stamp()
    (home / install_origin.FILE).unlink(missing_ok=True)
    install_origin.forget()
    assert install_origin.status()["problem"] == new_install.MISSING
    assert install_origin.decide() == install_origin.UPGRADE
    assert not (home / install_origin.FILE).exists(), "the missing record was decided again"


def test_a_home_a_start_seeds_from_a_fixture_is_an_existing_install_with_the_fixtures_settings(
    home, monkeypatch
):
    """A start that seeds its home from a fixture (``gateway --seed``) claims it for the fixture's
    settings: decided an existing install at the claim, with nothing of a new install's written
    into it, and the seed, a replace included, leaves that decision where it is, as it leaves the
    claim's lock and stamp."""
    from personalclaw import gateway_base, seed
    from personalclaw.config import new_install

    monkeypatch.setattr(gateway_base, "_held", {})
    gateway_base.claim_home(from_a_fixture=True)
    for _claim, handle in gateway_base._held.values():
        handle.close()
    assert _stored(home) == install_origin.UPGRADE
    assert not (home / "config.json").exists(), "a new install's settings were written"
    seed.seed("empty")
    seed.seed("empty", replace=True)
    assert _stored(home) == install_origin.UPGRADE, "the seed took the decision away"
    record = json.loads((home / install_origin.FILE).read_text(encoding="utf-8"))
    assert new_install.UNTIL_SEEDED not in record, "the seed was done, but not its decision"
    install_origin.forget()
    assert install_origin.status()["problem"] == ""


@pytest.mark.parametrize("failure", ["a fixture that does not resolve", "a copy that fails"])
def test_a_seed_that_never_finished_leaves_a_new_install_new(home, monkeypatch, failure):
    """A start claimed an empty home for a fixture and its seed failed, as a mistyped
    ``--seed`` does: that start ends with the seed's error, and the next start, with no fixture,
    finds the home a new install and seeds its defaults, as if the failed start had not run."""
    import shutil

    from personalclaw import gateway_base, seed
    from personalclaw.config import new_install

    def claim(**how) -> None:
        monkeypatch.setattr(gateway_base, "_held", {})
        gateway_base.claim_home(**how)
        for _claim, handle in gateway_base._held.values():
            handle.close()

    claim(from_a_fixture=True)
    assert install_origin.origin() == install_origin.UPGRADE
    if failure == "a copy that fails":

        def refuse(*_a, **_k):
            raise OSError(28, "No space left on device")

        with monkeypatch.context() as patched:
            patched.setattr(shutil, "copytree", refuse)
            with pytest.raises(OSError):
                seed.seed("empty")
    else:
        with pytest.raises(seed.SeedError):
            seed.seed("no-such-fixture")
    install_origin.forget()
    claim()
    assert _stored(home) == install_origin.NEW
    record = json.loads((home / install_origin.FILE).read_text(encoding="utf-8"))
    assert new_install.UNTIL_SEEDED not in record
    assert _config(home)["guardrails"]["budgets"]["max_dollars_per_day"] == (
        install_origin.NEW_INSTALL_DAILY_DOLLAR_CAP
    )
    assert install_origin.status()["problem"] == ""


def test_a_home_with_no_stamp_note_is_decided_as_before(home):
    """Vacuity: a record missing from a home whose stamp says nothing of one (a home before this
    release) is decided as any home is."""
    home.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    assert install_origin.origin() == ""
    assert install_origin.decide() == install_origin.UPGRADE
    assert _stored(home) == install_origin.UPGRADE
