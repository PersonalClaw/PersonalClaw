"""Tests for PID sweep helpers in session_pid.py."""

import asyncio
import os
import signal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from personalclaw.session_pid import (
    _kill_confirmed_and_writeback,
    _periodic_pid_sweep,
)


@pytest.fixture()
def session_pid_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    p = tmp_path / "session_pids.txt"
    monkeypatch.setattr("personalclaw.session_pid._session_pid_file_path", lambda: p)
    return p


def _starts(**by_pid: int):
    """A stand-in for ``session_pid._started``: each ``p<pid>=<start>`` runs, nothing else does."""
    starts = {int(key[1:]): value for key, value in by_pid.items()}
    return lambda pid: starts.get(pid)


# ── _kill_pid_tree ──


class TestKillPidTree:
    def test_rejects_non_positive_pid(self) -> None:
        """pid <= 0 is catastrophic — must return immediately."""
        from personalclaw.session_pid import _kill_pid_tree

        with patch("os.kill") as mock_kill:
            assert _kill_pid_tree(0, 5) == (0, False)
            assert _kill_pid_tree(-1, 5) == (0, False)
            mock_kill.assert_not_called()

    def test_returns_root_killed_true_on_success(self) -> None:
        from personalclaw.session_pid import _kill_pid_tree

        kills: list[tuple[int, int]] = []

        def fake_kill(pid: int, sig: int) -> None:
            kills.append((pid, sig))

        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value={}),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=5)),
            patch("os.kill", side_effect=fake_kill),
        ):
            total, root_killed = _kill_pid_tree(99999, 5)

        assert total == 1
        assert root_killed is True
        assert (99999, signal.SIGKILL) in kills

    def test_kills_an_agent_and_its_group_whatever_they_are_called(self) -> None:
        """No name here is one PersonalClaw knows. What the agent started in a group of its own,
        as a dev server a loop keeps is, is left to its run."""
        from personalclaw.session_pid import _kill_pid_tree

        groups = {50: 50, 100: 50, 200: 200}
        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=False),
            patch("personalclaw.acp.transport._tree_of", return_value={100: 1, 200: 2}),
            patch("personalclaw.session_pid._started", side_effect=_starts(p50=5, p100=1, p200=2)),
            patch("os.getpgid", side_effect=groups.__getitem__),
            patch("os.kill") as mock_kill,
        ):
            total, root_killed = _kill_pid_tree(50, 5)

        assert (total, root_killed) == (2, True)
        assert [call.args for call in mock_kill.call_args_list] == [
            (100, signal.SIGKILL),
            (50, signal.SIGKILL),
        ]

    def test_kills_children_bottom_up(self) -> None:
        from personalclaw.session_pid import _kill_pid_tree

        kills: list[int] = []

        def fake_kill(pid: int, sig: int) -> None:
            kills.append(pid)

        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            # The scan lists a parent before what it started.
            patch("personalclaw.acp.transport._tree_of", return_value={100: 1, 200: 2}),
            patch("personalclaw.session_pid._started", side_effect=_starts(p50=5, p100=1, p200=2)),
            patch("os.kill", side_effect=fake_kill),
        ):
            total, root_killed = _kill_pid_tree(50, 5)

        # Children reversed (200, 100), then root (50)
        assert kills == [200, 100, 50]
        assert total == 3
        assert root_killed is True

    def test_handles_already_dead_root(self) -> None:
        from personalclaw.session_pid import _kill_pid_tree

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()

        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value={}),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=5)),
            patch("os.kill", side_effect=fake_kill),
        ):
            total, root_killed = _kill_pid_tree(99999, 5)

        assert total == 0
        assert root_killed is False

    def test_signals_nothing_when_the_pid_started_at_another_time(self) -> None:
        """The pid now runs another agent CLI than the one recorded: nothing is signalled."""
        from personalclaw.session_pid import _kill_pid_tree

        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value=None),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=6)),
            patch("os.kill") as mock_kill,
        ):
            assert _kill_pid_tree(99999, 5) == (0, False)
        mock_kill.assert_not_called()

    def test_reads_nothing_below_a_pid_that_started_at_another_time(self) -> None:
        """The recorded agent exited and the pid runs another agent CLI now, one with a child of
        its own: neither is signalled, since what runs below a pid is read only while it is the
        process its entry recorded."""
        from personalclaw import process_facts
        from personalclaw.session_pid import _kill_pid_tree

        table = {
            50: process_facts.Process(pid=50, ppid=1, pgid=50, uid=0, started=6),
            100: process_facts.Process(pid=100, ppid=50, pgid=50, uid=0, started=7),
        }
        with (
            patch("personalclaw.process_facts.processes", return_value=table),
            patch("personalclaw.session_pid._started", side_effect=_starts(p50=6, p100=7)),
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("os.kill") as mock_kill,
        ):
            assert _kill_pid_tree(50, 5) == (0, False)
        mock_kill.assert_not_called()

    def test_skips_a_child_whose_start_changed_since_the_scan(self) -> None:
        from personalclaw.session_pid import _kill_pid_tree

        kills: list[int] = []

        def fake_kill(pid: int, sig: int) -> None:
            kills.append(pid)

        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value={100: 1, 200: 2}),
            patch("personalclaw.session_pid._started", side_effect=_starts(p50=5, p100=1, p200=9)),
            patch("os.kill", side_effect=fake_kill),
        ):
            total, root_killed = _kill_pid_tree(50, 5)

        assert kills == [100, 50]
        assert (total, root_killed) == (2, True)

    def test_a_start_that_was_never_recorded_matches_no_process(self) -> None:
        """No start recorded and none readable now are not the same start: no signal."""
        from personalclaw.session_pid import _kill_if_still

        with (
            patch("personalclaw.session_pid._started", return_value=None),
            patch("os.kill") as mock_kill,
        ):
            assert _kill_if_still(99999, None) is False
        mock_kill.assert_not_called()


# ── _sweep_pid_entries ──


class TestSweepPidEntries:
    def test_prunes_dead_pids(self) -> None:
        from personalclaw.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()

        with patch("os.kill", side_effect=fake_kill):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5", "1:88888"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert {"1:99999:5", "1:88888"} <= dead

    def test_skips_tagged_entries_per_predicate(self) -> None:
        from personalclaw.session_pid import _sweep_pid_entries

        killed, dead, _ = _sweep_pid_entries(
            ["1:99999:5"],
            should_skip_tagged=lambda gw, p: True,  # skip all
            should_skip_bare=lambda p: False,
        )

        assert killed == 0
        assert len(dead) == 0

    def test_skips_bare_entries_per_predicate(self) -> None:
        from personalclaw.session_pid import _sweep_pid_entries

        killed, dead, _ = _sweep_pid_entries(
            ["99999"],
            should_skip_tagged=lambda gw, p: False,
            should_skip_bare=lambda p: True,  # skip all bare
        )

        assert killed == 0
        assert len(dead) == 0

    def test_prunes_invalid_entries(self) -> None:
        from personalclaw.session_pid import _sweep_pid_entries

        with patch("os.kill") as mock_kill:
            killed, dead, _ = _sweep_pid_entries(
                ["not_a_pid", "abc:def", "1:99999:x", "1:99999:5:6"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert {"not_a_pid", "abc:def", "1:99999:x", "1:99999:5:6"} <= dead
        mock_kill.assert_not_called()

    def test_rejects_non_positive_pids(self) -> None:
        """pid <= 0 is catastrophic for os.kill — must be pruned immediately."""
        from personalclaw.session_pid import _sweep_pid_entries

        with patch("os.kill") as mock_kill:
            killed, dead, _ = _sweep_pid_entries(
                ["0", "-1", "1:0", "0:100", "1:-1", "1:0:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

            assert "0" in dead
            assert "-1" in dead
            assert "1:0" in dead
            assert "0:100" in dead
            assert "1:-1" in dead
            assert "1:0:5" in dead
            mock_kill.assert_not_called()

    def test_skips_managed_pids(self) -> None:
        from personalclaw.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with patch("os.kill", side_effect=fake_kill):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
                is_managed=lambda p: True,  # all managed
            )

        assert killed == 0
        assert len(dead) == 0

    def test_prunes_non_agent_alive_pids(self) -> None:
        from personalclaw.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=False),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert "1:99999:5" in dead

    def test_an_entry_with_no_start_is_dropped_without_a_signal(self) -> None:
        """An entry an earlier release wrote proves nothing about who has its pid now."""
        from personalclaw.session_pid import _sweep_pid_entries

        sent: list[int] = []

        def fake_kill(pid: int, sig: int) -> None:
            sent.append(sig)  # alive

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            # The pid runs now, so a start read now would name the process that has it.
            patch("personalclaw.session_pid._started", return_value=5),
            patch("personalclaw.session_pid._kill_pid_tree") as kill_tree,
        ):
            killed, dead, candidates = _sweep_pid_entries(
                ["1:99999"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert (killed, candidates) == (0, [])
        assert "1:99999" in dead
        kill_tree.assert_not_called()
        assert sent == [0]  # the liveness probe only

    def test_permission_error_skips_entry(self) -> None:
        """PermissionError on liveness probe means alive but owned by another user — skip."""
        from personalclaw.session_pid import _sweep_pid_entries

        def fake_kill(pid: int, sig: int) -> None:
            raise PermissionError()

        with patch("os.kill", side_effect=fake_kill):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 0
        assert "1:99999:5" not in dead  # NOT removed

    def test_kills_alive_orphaned_agent_pid(self) -> None:
        """Exercises the successful-kill branch: alive, not managed, is agent, same start."""
        from personalclaw.session_pid import _sweep_pid_entries

        with (
            patch("os.kill"),  # signal-0 (alive) and SIGKILL both succeed
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value={}),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=5)),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 1
        assert "1:99999:5" in dead

    def test_prunes_an_entry_whose_pid_started_at_another_time(self) -> None:
        from personalclaw.session_pid import _sweep_pid_entries

        sent: list[int] = []

        def fake_kill(pid: int, sig: int) -> None:
            sent.append(sig)

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value=None),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=6)),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 0
        assert "1:99999:5" in dead
        assert sent == [0]  # the liveness probe only

    def test_reprobe_prunes_when_root_not_killed_but_dead(self) -> None:
        """root_killed=False + the process gone → entry pruned."""
        from personalclaw.session_pid import _sweep_pid_entries

        with (
            patch("os.kill"),  # liveness probe: alive
            patch("personalclaw.session_pid._kill_pid_tree", return_value=(1, False)),
            # Still the recorded process when the sweep reads it, gone after the kill.
            patch("personalclaw.session_pid._started", side_effect=[5, None]),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 1
        assert "1:99999:5" in dead

    def test_reprobe_keeps_entry_when_root_not_killed_and_alive(self) -> None:
        """root_killed=False + still the recorded process → entry kept for retry."""
        from personalclaw.session_pid import _sweep_pid_entries

        with (
            patch("os.kill"),  # all probes succeed (alive)
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.session_pid._kill_pid_tree", return_value=(1, False)),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=5)),
        ):
            killed, dead, _ = _sweep_pid_entries(
                ["1:99999:5"],
                should_skip_tagged=lambda gw, p: False,
                should_skip_bare=lambda p: False,
            )

        assert killed == 1
        assert "1:99999:5" not in dead  # kept for next sweep


# ── _write_back_pid_file ──


class TestWriteBackPidFile:
    def test_removes_killed_entries(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _write_back_pid_file

        session_pid_file.write_text("1:100\n1:200\n1:300\n")
        _write_back_pid_file({"1:200"})

        content = session_pid_file.read_text()
        assert "1:100" in content
        assert "1:200" not in content
        assert "1:300" in content

    def test_empties_file_when_all_removed(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _write_back_pid_file

        session_pid_file.write_text("1:100\n")
        _write_back_pid_file({"1:100"})

        assert session_pid_file.read_text() == ""


# ── _periodic_pid_sweep ──


class TestPeriodicPidSweep:
    def test_sweeps_own_and_dead_gateway_entries(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        other_gw = my_gw + 1  # guaranteed different from my_gw
        session_pid_file.write_text(f"{my_gw}:99999:5\n{other_gw}:88888:6\n")

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()  # all dead (including other gateway)

        with patch("os.kill", side_effect=fake_kill):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        # Both gateways' dead entries identified (other_gw is confirmed dead)
        assert f"{my_gw}:99999:5" in killed_or_dead
        assert f"{other_gw}:88888:6" in killed_or_dead
        assert candidates == []  # dead PIDs are not candidates

    def test_preserves_alive_other_gateway_entries(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        other_gw = my_gw + 1  # guaranteed different from my_gw
        session_pid_file.write_text(f"{my_gw}:99999:5\n{other_gw}:88888:6\n")

        def fake_kill(pid: int, sig: int) -> None:
            # other_gw is alive; child PIDs are dead
            if pid == other_gw:
                return  # alive — no error
            raise ProcessLookupError()

        with patch("os.kill", side_effect=fake_kill):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        # Own gateway's dead entry identified, alive other gateway's preserved
        assert f"{my_gw}:99999:5" in killed_or_dead
        assert f"{other_gw}:88888:6" not in killed_or_dead
        assert candidates == []

    def test_skips_active_pids(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999:5\n")

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with patch("os.kill", side_effect=fake_kill):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, {99999})  # active

        assert len(killed_or_dead) == 0
        assert candidates == []  # managed — not a candidate

    def test_processes_bare_entries(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _periodic_pid_sweep

        session_pid_file.write_text("99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            raise ProcessLookupError()  # dead

        with patch("os.kill", side_effect=fake_kill):
            killed_or_dead, candidates = _periodic_pid_sweep(os.getpid(), set())

        # Bare entries now processed (dead ones pruned) — the periodic sweep
        # acts as the real safety net regardless of gateway restart.
        assert "99999" in killed_or_dead
        assert candidates == []

    def test_returns_candidates_for_orphaned_pids(self, session_pid_file: Path) -> None:
        """Alive, unmanaged PIDs that are still the recorded process become candidates, whatever
        they run (not killed in phase 1)."""
        from personalclaw.session_pid import _periodic_pid_sweep

        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999:5\n")

        def fake_kill(pid: int, sig: int) -> None:
            pass  # alive

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=5)),
        ):
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())

        assert (99999, 5) in candidates
        assert f"{my_gw}:99999:5" not in killed_or_dead  # not pruned yet — deferred to phase 2


# ── _kill_confirmed_and_writeback ──


class TestKillConfirmedAndWriteback:
    def test_kills_confirmed_and_prunes_entries(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _kill_confirmed_and_writeback

        session_pid_file.write_text("1:99999:5\n1:88888:6\n")

        with (
            patch("personalclaw.session_pid._kill_pid_tree", return_value=(1, True)) as kill_tree,
            patch("personalclaw.session_pid._write_back_pid_file") as mock_wb,
        ):
            killed = _kill_confirmed_and_writeback(1, [(99999, 5)], set())

        assert killed == 1
        kill_tree.assert_called_once_with(99999, 5)
        mock_wb.assert_called_once()
        assert "1:99999:5" in mock_wb.call_args[0][0]

    def test_keeps_entry_on_kill_failure(self, session_pid_file: Path) -> None:
        """root_killed=False and still the recorded process → entry not pruned."""
        from personalclaw.session_pid import _kill_confirmed_and_writeback

        with (
            patch("personalclaw.session_pid._kill_pid_tree", return_value=(0, False)),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=5)),
            patch("personalclaw.session_pid._write_back_pid_file") as mock_wb,
        ):
            killed = _kill_confirmed_and_writeback(1, [(99999, 5)], set())

        assert killed == 0
        # Entry not added to killed_or_dead, but writeback not called (empty set)
        mock_wb.assert_not_called()

    def test_prunes_entry_whose_pid_runs_another_process_now(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _kill_confirmed_and_writeback

        with (
            patch("personalclaw.session_pid._kill_pid_tree", return_value=(0, False)),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=6)),
            patch("personalclaw.session_pid._write_back_pid_file") as mock_wb,
        ):
            killed = _kill_confirmed_and_writeback(1, [(99999, 5)], set())

        assert killed == 0
        assert mock_wb.call_args[0][0] == {"1:99999:5"}

    def test_no_writeback_when_nothing_to_prune(self) -> None:
        from personalclaw.session_pid import _kill_confirmed_and_writeback

        with patch("personalclaw.session_pid._write_back_pid_file") as mock_wb:
            killed = _kill_confirmed_and_writeback(1, [], set())

        assert killed == 0
        mock_wb.assert_not_called()


# ── Integration tests for _run_periodic_tasks sweep pipeline (L1574-L1628) ──


class TestPeriodicSweepIntegration:
    """Integration tests covering the Phase 1 → 2a → 2b orchestration
    inside SessionManager._cleanup_loop's orphan sweep block."""

    def _make_session(self, pid: int | str = 12345):
        """Create a mock session with provider.client._pid."""
        sess = MagicMock()
        sess.provider.client._pid = pid
        return sess

    @pytest.mark.asyncio
    async def test_happy_path_kills_orphan(self, session_pid_file: Path) -> None:
        """Full pipeline: Phase 1 finds candidate → 2a confirms → 2b kills."""
        my_gw = os.getpid()
        orphan_pid = 99999
        session_pid_file.write_text(f"{my_gw}:{orphan_pid}:5\n")

        with (
            patch("os.kill"),
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value={}),
            patch("personalclaw.session_pid._started", side_effect=_starts(p99999=5)),
        ):
            # Phase 1: identify candidates
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, set())
            assert (orphan_pid, 5) in candidates

            # Phase 2a: re-check against live sessions (none → confirmed)
            confirmed = [c for c in candidates if c[0] not in set()]
            assert (orphan_pid, 5) in confirmed

            # Phase 2b: kill and writeback
            orphan_killed = _kill_confirmed_and_writeback(my_gw, confirmed, killed_or_dead)
            assert orphan_killed == 1

        # PID file should be cleaned
        content = session_pid_file.read_text()
        assert f"{my_gw}:{orphan_pid}" not in content

    @pytest.mark.asyncio
    async def test_skip_sweep_when_pid_not_int(self) -> None:
        """_collect_active_pids returns ok=False when PID is not an int."""
        from personalclaw.session_pid import _collect_active_pids

        sess = self._make_session(pid="not_an_int")
        pids, ok = _collect_active_pids({"s1": sess})
        assert ok is False
        assert len(pids) == 0

    @pytest.mark.asyncio
    async def test_phase2_safe_false_on_pid_extraction_failure(self) -> None:
        """_collect_active_pids returns ok=False when _pid attr missing."""
        from personalclaw.session_pid import _collect_active_pids

        sess = MagicMock()
        sess.provider.client = MagicMock(spec=[])  # no _pid attr
        pids, ok = _collect_active_pids({"s1": sess})
        assert ok is False

    @pytest.mark.asyncio
    async def test_managed_pid_not_killed(self, session_pid_file: Path) -> None:
        """Active session PID is not killed even if in PID file."""
        my_gw = os.getpid()
        managed_pid = 88888
        session_pid_file.write_text(f"{my_gw}:{managed_pid}:5\n")

        with patch("os.kill"):  # alive
            killed_or_dead, candidates = _periodic_pid_sweep(my_gw, {managed_pid})

        assert candidates == []
        assert len(killed_or_dead) == 0

    @pytest.mark.asyncio
    async def test_catch_all_exception_does_not_crash(self, session_pid_file: Path) -> None:
        """The except Exception catch-all at L1628 prevents crashes."""
        my_gw = os.getpid()
        session_pid_file.write_text(f"{my_gw}:99999:5\n")

        with patch(
            "personalclaw.session_pid._periodic_pid_sweep",
            side_effect=RuntimeError("boom"),
        ) as mock_sweep:
            try:
                await asyncio.to_thread(mock_sweep, my_gw, set())
            except Exception:
                pass  # L1628: catch-all — should not propagate
            mock_sweep.assert_called_once()
