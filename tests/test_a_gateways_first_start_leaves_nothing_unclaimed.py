"""A gateway's first start on an empty home writes nothing a snapshot does not account for.

Settings › Doctor turns Durability degraded when ``audit_home()`` finds a path at the home's root
that the state manifest neither claims nor ignores ("1 unclaimed path is in NO snapshot"). A file
the start writes is on every install, a new one included, so one left out of both lists turns the
strip coral for everyone before they have done anything: ``usage_stats.json`` did (#2906), and
``appearance_start.json``, the look a browser with none saved opens on, did again. These rows run
the real start (`run`) with its real dashboard on an empty home and audit what it left, so the next
root file that start writes reds here at once, by name. Its scheduled services (cron, heartbeat,
inbox, auto-nudge), MCP discovery and helper agents are stubbed, as the scheduler's start row stubs
them, so a file one of those writes at first start is outside these rows.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw.durability import inventory

pytestmark = pytest.mark.quick


@pytest.fixture
def home(tmp_path, monkeypatch, unset_env):
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    monkeypatch.setenv("PERSONALCLAW_AUTH_MODE", "none")
    unset_env("PERSONALCLAW_PORT")  # the boot publishes the port it bound
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("personalclaw.gateway.config_dir", lambda: tmp_path)
    return tmp_path


async def _first_start(home) -> list[str]:
    """The real start (`run`) and its stop on an empty *home*; what it left at the home's root."""
    from test_gateway import _make_orchestrator

    import personalclaw

    assert not any(home.iterdir()), "premise: an empty home"
    orch = _make_orchestrator(no_open=True)
    orch._port_override = "auto"

    def _services() -> None:
        orch.sessions = MagicMock(count=0)

    orch._init_services = MagicMock(side_effect=_services)
    for name in ("_init_cron", "_init_heartbeat", "_init_inbox", "_init_autonudge"):
        setattr(orch, name, AsyncMock())
    orch._init_mcp_discovery = MagicMock()
    orch._init_subagents = MagicMock()
    orch._check_for_updates = AsyncMock()
    personalclaw.shutdown_event.set()
    try:
        with (
            patch("personalclaw.session.cleanup_orphaned_sessions"),
            patch("personalclaw.run_bounds.start_scratch_sweep"),
            patch("personalclaw.dashboard.handlers._bg_mcp_probe", new_callable=AsyncMock),
            patch("os._exit"),
        ):
            await orch.run()
    finally:
        personalclaw.shutdown_event.clear()
        scheduler = getattr(orch, "scheduler", None)
        if scheduler is not None:
            await scheduler.stop()
    return sorted(child.name for child in home.iterdir())


@pytest.mark.asyncio
async def test_a_first_start_on_an_empty_home_leaves_no_path_in_no_snapshot(home):
    left = await _first_start(home)
    assert "appearance_start.json" in left, f"premise: the start settles its look; it left {left}"
    audit = inventory.audit_home(home)
    assert audit.unclaimed == [], (
        f"a first start left {audit.unclaimed} at the home's root, in no snapshot and not "
        "ignored: Settings › Doctor shows Durability degraded on every install. Claim each in "
        "durability/inventory.py, or ignore it in durability/ignored.py with its reason."
    )
    assert audit.undeclared_dbs == [], f"undeclared databases: {audit.undeclared_dbs}"


def test_the_start_look_is_claimed_so_a_restore_keeps_it():
    """Claimed, not ignored: a restore onto a new machine brings back "dark" for someone whose
    install ran a release from before Auto, so their look does not change under them. Ignored, the
    restored install would read as new (its update run state is ignored too) and open on Auto. A
    sync leaves each home's own answer as it is."""
    from personalclaw import appearance_start

    entry = inventory.claim_for(appearance_start.FILENAME)
    assert entry is not None and not inventory.is_ignored(appearance_start.FILENAME)
    assert entry.path == appearance_start.FILENAME
    assert entry.merge == inventory.MERGE_REPLACE_ONLY, "a sync leaves it as it is"
    assert entry in inventory.backup_entries(), "a snapshot carries it"
