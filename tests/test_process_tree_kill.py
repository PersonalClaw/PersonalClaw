"""Tests for process tree killing in session.reset(), subagent_kill.sigkill_session() and the
cancel path's session_pid._sync_kill_provider().

Covers the killpg + escaped-child sweep that terminates the whole process group
so no orphaned personalclaw-cli sessions survive a reset.
"""

import os
import signal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw import process_facts, session_pid
from personalclaw.config import AppConfig
from personalclaw.session import SessionManager
from personalclaw.subagent import SubagentManager
from personalclaw.subagent_kill import sigkill_session

# ── Helpers ──

#: An agent's pid, higher than any a system gives, and when it started.
AGENT, STARTED = 2**30, 1_000
#: A server the agent started, in its group.
SERVER = AGENT + 1
#: When a process that has one of those pids now started: after the agent had exited.
LATER = STARTED + 1


@pytest.fixture
def host(monkeypatch):
    """A host of the test's own: ``table`` is ``{pid: (started, group)}``, and ``sent`` lists each
    signal, a group's as ``-pgid``. No signal leaves the test, and probes are not listed."""
    host = SimpleNamespace(table={}, sent=[], on_sigterm=None)

    def process(pid):
        if pid not in host.table:
            return None
        started, group = host.table[pid]
        return process_facts.Process(pid=pid, ppid=1, pgid=group, uid=os.getuid(), started=started)

    def getpgid(pid):
        if pid not in host.table:
            raise ProcessLookupError
        return host.table[pid][1]

    def kill(pid, sig):
        if sig == 0:
            getpgid(pid)
            return
        host.sent.append((pid, sig))
        if sig == signal.SIGTERM and host.on_sigterm is not None:
            host.table = host.on_sigterm

    monkeypatch.setattr(process_facts, "process", process)
    monkeypatch.setattr(process_facts, "processes", lambda: {p: process(p) for p in host.table})
    monkeypatch.setattr(os, "getpgid", getpgid)
    monkeypatch.setattr(os, "kill", kill)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: kill(-pgid, sig))
    monkeypatch.setattr("time.sleep", lambda _seconds: None)
    return host


#: Who can have an agent's pid now, when it is not shown to be the agent.
NOT_THE_AGENT = [
    pytest.param(STARTED, {AGENT: (LATER, AGENT)}, id="another program leads a group with it"),
    pytest.param(STARTED, {AGENT: (LATER, os.getpgrp())}, id="a process in the gateway's group"),
    pytest.param(None, {AGENT: (STARTED, AGENT)}, id="no start was recorded"),
    pytest.param(STARTED, {}, id="nobody"),
]


def _make_provider(
    pid: int, child_pids: dict[int, int | None] | None = None, start_time: int | None = 100
):
    """Create a mock provider with a _client that has _pid, _child_pids, _start_time."""
    provider = AsyncMock()
    provider.start = AsyncMock()
    provider.shutdown = AsyncMock()
    provider.context_usage_pct = MagicMock(return_value=0.0)
    client = MagicMock()
    client._pid = pid
    client._child_pids = child_pids or {}
    client._start_time = start_time
    provider._client = client
    return provider


def _provider_factory(provider: AsyncMock):
    def factory(session_key=None, agent=None, channel_id=None, **kwargs):
        return provider

    return factory


def _mock_sessions_with_provider(provider: AsyncMock) -> MagicMock:
    sessions = MagicMock()
    sessions.get_or_create = AsyncMock(return_value=(provider, True, False))
    sessions.release = MagicMock()
    sessions.reset = AsyncMock()
    sessions.record_success = MagicMock()
    sessions._sessions = {}
    return sessions


def _mock_ctx_builder() -> MagicMock:
    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("msg", None))
    ctx.hooks.on_tool_call = MagicMock()
    ctx.hooks.auto_approve_subagent_spawn = False
    return ctx


# ── session.reset() tests ──


class TestResetProcessTreeKill:
    """Tests for session.reset() process tree cleanup."""

    @pytest.fixture
    def cfg(self):
        c = AppConfig()
        c.session.timeout_secs = 2
        return c

    async def _reset(self, cfg, start_time=STARTED, child_pids=None):
        """Reset a chat whose shutdown leaves the host as it is; what its sweep was given."""
        provider = _make_provider(pid=AGENT, child_pids=child_pids, start_time=start_time)
        mgr = SessionManager(cfg, provider_factory=_provider_factory(provider))
        await mgr.get_or_create("t1")
        with (
            patch("personalclaw.acp.client._get_child_pids", return_value=[SERVER]),
            patch("personalclaw.acp.client._get_start_time", return_value=STARTED),
            patch("personalclaw.acp.client._kill_escaped_children") as sweep,
        ):
            await mgr.reset("t1")
        provider.shutdown.assert_awaited_once()
        return sweep.call_args[0][0] if sweep.called else {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("group", "target"),
        [
            pytest.param(AGENT, -AGENT, id="with the group it leads"),
            pytest.param(os.getpgrp(), AGENT, id="alone in the gateway's group"),
        ],
    )
    async def test_reset_kills_an_agent_that_survived_its_shutdown(self, cfg, host, group, target):
        host.table = {AGENT: (STARTED, group)}
        await self._reset(cfg)
        assert host.sent == [(target, signal.SIGKILL)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("start_time", "now"), NOT_THE_AGENT)
    async def test_reset_signals_nobody_who_has_its_agents_pid_now(
        self, cfg, host, start_time, now
    ):
        """Nor does it sweep what runs below that pid or in its group: only what it recorded."""
        host.table = now | {SERVER: (LATER, AGENT)}
        swept = await self._reset(cfg, start_time, child_pids={12346: 100})
        assert host.sent == []
        assert swept == {12346: 100}

    @pytest.mark.asyncio
    async def test_reset_merges_fresh_child_scan(self, cfg, host):
        """reset() sweeps its stored _child_pids and what runs below the agent when it starts."""
        host.table = {AGENT: (STARTED, AGENT), SERVER: (LATER, AGENT)}
        swept = await self._reset(cfg, child_pids={12346: 100})
        assert swept == {12346: 100, SERVER: LATER}

    @pytest.mark.asyncio
    async def test_reset_skips_kill_for_non_int_pid(self, cfg):
        """reset() skips kill logic when _pid is not an int (mock objects)."""
        provider = AsyncMock()
        provider.start = AsyncMock()
        provider.shutdown = AsyncMock()
        provider.context_usage_pct = MagicMock(return_value=0.0)
        # _client._pid is an AsyncMock (not int) — should be skipped
        mgr = SessionManager(cfg, provider_factory=_provider_factory(provider))
        await mgr.get_or_create("t1")

        with patch("personalclaw.session.os.kill") as mock_kill:
            await mgr.reset("t1")

        mock_kill.assert_not_called()
        provider.shutdown.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_reset_skips_kill_for_zero_pid(self, cfg):
        """reset() skips kill logic when _pid is 0 (kernel scheduler)."""
        provider = _make_provider(pid=0)
        mgr = SessionManager(cfg, provider_factory=_provider_factory(provider))
        await mgr.get_or_create("t1")

        with patch("personalclaw.session.os.kill") as mock_kill:
            await mgr.reset("t1")

        mock_kill.assert_not_called()
        provider.shutdown.assert_awaited_once()


# ── subagent_kill.sigkill_session() tests ──


class TestSigkillSessionProcessTree:
    """Tests for subagent_kill.sigkill_session() process tree cleanup."""

    def _make_manager(
        self,
        pid: int,
        child_pids: dict[int, int | None] | None = None,
        start_time: int | None = 100,
    ):
        provider = _make_provider(pid, child_pids, start_time=start_time)
        sessions = _mock_sessions_with_provider(provider)
        # Put a session in the internal dict so sigkill_session can find it
        mock_session = MagicMock()
        mock_session.provider = provider
        sessions._sessions = {"subagent:test1": mock_session}
        mgr = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder(),
            on_done=AsyncMock(),
            on_event=AsyncMock(),
            is_yolo=lambda: True,
        )
        return mgr

    def test_sigkill_uses_killpg(self):
        """sigkill_session uses killpg to kill the process group."""
        mgr = self._make_manager(pid=54321, child_pids={54322: 100})

        with (
            patch("personalclaw.subagent.os.killpg") as mock_killpg,
            patch("personalclaw.subagent.os.getpgid", return_value=54321),
            patch("personalclaw.acp.client._get_child_pids", return_value=[]),
            patch("personalclaw.acp.client._kill_escaped_children") as mock_sweep,
            patch("personalclaw.acp.client._get_start_time", return_value=100),
            patch("personalclaw.acp.client._is_our_child", return_value=True),
        ):
            sigkill_session(mgr._sessions, "subagent:test1")

        mock_killpg.assert_called_once_with(54321, signal.SIGKILL)
        mock_sweep.assert_called_once()

    def test_sigkill_fallback_on_killpg_failure(self):
        """sigkill_session falls back to os.kill when killpg fails."""
        mgr = self._make_manager(pid=54321)

        with (
            patch("personalclaw.subagent.os.killpg", side_effect=ProcessLookupError),
            patch("personalclaw.subagent.os.kill") as mock_kill,
            patch("personalclaw.subagent.os.getpgid", return_value=54321),
            patch("personalclaw.acp.client._get_child_pids", return_value=[]),
            patch("personalclaw.acp.client._kill_escaped_children"),
            patch("personalclaw.acp.client._get_start_time", return_value=100),
            patch("personalclaw.acp.client._is_our_child", return_value=True),
        ):
            sigkill_session(mgr._sessions, "subagent:test1")

        mock_kill.assert_called_once_with(54321, signal.SIGKILL)

    def test_sigkill_merges_child_pids(self):
        """sigkill_session merges stored and fresh child PIDs."""
        mgr = self._make_manager(pid=54321, child_pids={54322: 100})

        with (
            patch("personalclaw.subagent.os.killpg"),
            patch("personalclaw.subagent.os.getpgid", return_value=54321),
            patch("personalclaw.acp.transport._tree_of", return_value={54323: 200}),
            patch("personalclaw.acp.client._is_our_child", return_value=True),
            patch("personalclaw.acp.client._kill_escaped_children") as mock_sweep,
        ):
            sigkill_session(mgr._sessions, "subagent:test1")

        # Sweep should receive merged dict: stored 54322 + fresh 54323
        swept = mock_sweep.call_args[0][0]
        assert 54322 in swept
        assert 54323 in swept

    def test_sigkill_skips_killpg_on_recycled_pid(self):
        """sigkill_session skips killpg but sweeps stored children when PID recycled."""
        mgr = self._make_manager(pid=54321, child_pids={54322: 100})

        with (
            patch("personalclaw.subagent.os.killpg") as mock_killpg,
            patch("personalclaw.acp.client._get_child_pids", return_value=[]),
            patch("personalclaw.acp.client._get_start_time", return_value=100),
            patch("personalclaw.acp.client._is_our_child", return_value=False),
            patch("personalclaw.acp.client._kill_escaped_children") as mock_sweep,
        ):
            sigkill_session(mgr._sessions, "subagent:test1")

        mock_killpg.assert_not_called()
        mock_sweep.assert_called_once()
        assert 54322 in mock_sweep.call_args[0][0]  # stored children swept

    def test_sigkill_sweeps_children_when_pid_already_dead(self):
        """sigkill_session skips killpg but sweeps children when PID is dead: the ones it
        recorded, and nothing that runs below the pid now, which may be another program's."""
        mgr = self._make_manager(pid=54321, child_pids={54322: 100}, start_time=None)

        with (
            patch("personalclaw.subagent.os.killpg") as mock_killpg,
            patch("personalclaw.acp.client._get_child_pids", return_value=[54323]),
            patch("personalclaw.acp.client._get_start_time", return_value=200),
            patch("personalclaw.acp.client._kill_escaped_children") as mock_sweep,
        ):
            sigkill_session(mgr._sessions, "subagent:test1")

        mock_killpg.assert_not_called()
        mock_sweep.assert_called_once()
        assert mock_sweep.call_args[0][0] == {54322: 100}

    def test_sigkill_noop_when_no_session(self):
        """sigkill_session returns early when session not found."""
        sessions = MagicMock()
        sessions._sessions = {}
        mgr = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder(),
            on_done=AsyncMock(),
            on_event=AsyncMock(),
            is_yolo=lambda: True,
        )

        with patch("personalclaw.subagent.os.killpg") as mock_killpg:
            sigkill_session(mgr._sessions, "subagent:nonexistent")

        mock_killpg.assert_not_called()

    def test_sigkill_noop_when_no_pid(self):
        """sigkill_session returns early when client has no PID."""
        provider = AsyncMock()
        provider._client = MagicMock()
        provider._client._pid = None
        sessions = MagicMock()
        mock_session = MagicMock()
        mock_session.provider = provider
        sessions._sessions = {"subagent:test1": mock_session}
        mgr = SubagentManager(
            sessions=sessions,
            ctx_builder=_mock_ctx_builder(),
            on_done=AsyncMock(),
            on_event=AsyncMock(),
            is_yolo=lambda: True,
        )

        with patch("personalclaw.subagent.os.killpg") as mock_killpg:
            sigkill_session(mgr._sessions, "subagent:test1")

        mock_killpg.assert_not_called()


# ── the cancel path's _sync_kill_provider() ──


class TestSyncKillProvider:
    """A cancelled start kills the group of the agent it started, and never another program's."""

    @staticmethod
    def _cancel(recorded_start=STARTED):
        client = SimpleNamespace(_pid=AGENT, _start_time=recorded_start)
        session_pid._sync_kill_provider(SimpleNamespace(_client=client))

    @pytest.mark.parametrize(
        ("recorded_start", "now"),
        [
            *NOT_THE_AGENT,
            pytest.param(
                STARTED, {AGENT: (STARTED, os.getpgrp())}, id="the agent, in the gateway's group"
            ),
        ],
    )
    def test_signals_no_group_not_shown_to_be_the_agents(self, host, recorded_start, now):
        host.table = now
        self._cancel(recorded_start)
        assert host.sent == []

    @pytest.mark.parametrize(
        ("after_sigterm", "killed"),
        [
            pytest.param({AGENT: (STARTED, AGENT)}, True, id="the agent ignores it"),
            pytest.param({SERVER: (STARTED, AGENT)}, True, id="a server it started stays"),
            pytest.param({AGENT: (LATER, AGENT)}, False, id="its number is another program's then"),
        ],
    )
    def test_kills_after_the_sigterm_only_what_is_still_the_agents(
        self, host, after_sigterm, killed
    ):
        host.table = {AGENT: (STARTED, AGENT), SERVER: (STARTED, AGENT)}
        host.on_sigterm = after_sigterm
        self._cancel()
        kill = [(-AGENT, signal.SIGKILL)] if killed else []
        assert host.sent == [(-AGENT, signal.SIGTERM), *kill]
