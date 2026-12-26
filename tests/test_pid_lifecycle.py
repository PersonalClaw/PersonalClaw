"""Tests for PID tracking and orphan cleanup in session_pid.py."""

import os
import shutil
import signal
import time
from collections import deque
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from table_rows import row


@pytest.fixture()
def pid_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect _pid_file_path to a temp file."""
    p = tmp_path / "agent_pids.txt"
    monkeypatch.setattr("personalclaw.session_pid._pid_file_path", lambda: p)
    return p


@pytest.fixture()
def session_pid_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect _session_pid_file_path to a temp file."""
    p = tmp_path / "session_pids.txt"
    monkeypatch.setattr("personalclaw.session_pid._session_pid_file_path", lambda: p)
    return p


class TestTrackUntrack:
    def test_track_pid_creates_file(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _track_pid

        _track_pid(12345)
        assert "12345" in pid_file.read_text()

    def test_track_multiple(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _track_pid

        _track_pid(111)
        _track_pid(222)
        lines = pid_file.read_text().strip().splitlines()
        assert lines == ["111", "222"]

    def test_untrack_pid(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _track_pid, _untrack_pid

        _track_pid(111)
        _track_pid(222)
        _untrack_pid(111)
        lines = pid_file.read_text().strip().splitlines()
        assert lines == ["222"]

    def test_untrack_nonexistent(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _track_pid, _untrack_pid

        _track_pid(111)
        _untrack_pid(999)  # should not crash
        assert "111" in pid_file.read_text()

    def test_untrack_session_pid(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _track_session_pid, _untrack_session_pid

        with patch("personalclaw.session_pid._started", side_effect=lambda p: p * 10):
            _track_session_pid(111)
            _track_session_pid(222)
        _untrack_session_pid(111)
        gw = os.getpid()
        lines = session_pid_file.read_text().strip().splitlines()
        assert lines == [f"{gw}:222:2220"]

    def test_track_session_pid_without_a_readable_start(self, session_pid_file: Path) -> None:
        """A start that cannot be read leaves the entry no sweep ever signals."""
        from personalclaw.session_pid import _track_session_pid, _untrack_session_pid

        with patch("personalclaw.session_pid._started", return_value=None):
            _track_session_pid(111)
        gw = os.getpid()
        assert session_pid_file.read_text().strip().splitlines() == [f"{gw}:111"]
        _untrack_session_pid(111)
        assert session_pid_file.read_text() == ""

    def test_untrack_session_pid_missing_file(self, session_pid_file: Path) -> None:
        from personalclaw.session_pid import _untrack_session_pid

        _untrack_session_pid(999)  # should not crash on missing file
        assert not session_pid_file.exists()

    def test_untrack_session_pid_other_gateway_untouched(self, session_pid_file: Path) -> None:
        """Untracking our PID must NOT remove other gateways' entries for same child PID."""
        from personalclaw.session_pid import _track_session_pid, _untrack_session_pid

        with patch("personalclaw.session_pid._started", return_value=1110):
            _track_session_pid(111)
        # Simulate another gateway's entries for the same child PID, and this one's for another
        with open(session_pid_file, "a", encoding="utf-8") as f:
            f.write(f"99999:111\n99999:111:1110\n{os.getpid()}:1111:5\n")
        _untrack_session_pid(111)
        lines = session_pid_file.read_text().strip().splitlines()
        assert lines == ["99999:111", "99999:111:1110", f"{os.getpid()}:1111:5"]

    def test_track_child_pids_with_parent(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _track_child_pids

        _track_child_pids({100: None, 200: None, 300: None}, parent_pid=999)
        lines = pid_file.read_text().strip().splitlines()
        assert set(lines) == {"100:999", "200:999", "300:999"}

    def test_track_child_pids_records_each_start(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _track_child_pids, _untrack_child_pids

        _track_child_pids({100: 1000, 200: None}, parent_pid=999)
        lines = pid_file.read_text().strip().splitlines()
        assert set(lines) == {"100:999:1000", "200:999"}
        _untrack_child_pids({100: 1000})
        assert pid_file.read_text().strip().splitlines() == ["200:999"]

    def test_track_child_pids_dedup(self, pid_file: Path) -> None:
        """Duplicate child:parent entries should not be written."""
        from personalclaw.session_pid import _track_child_pids

        _track_child_pids({100: None, 200: None}, parent_pid=999)
        _track_child_pids({100: None, 300: None}, parent_pid=999)
        lines = pid_file.read_text().strip().splitlines()
        assert sorted(lines) == ["100:999", "200:999", "300:999"]

    def test_untrack_child_pids(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _track_child_pids, _untrack_child_pids

        _track_child_pids({100: None, 200: None, 300: None}, parent_pid=999)
        _untrack_child_pids({100: None, 300: None})
        lines = pid_file.read_text().strip().splitlines()
        assert lines == ["200:999"]

    def test_untrack_child_pids_preserves_bare_pid(self, pid_file: Path) -> None:
        """Untracking child PIDs must not remove bare PID lines (personalclaw-cli parents)."""
        from personalclaw.session_pid import _track_child_pids, _track_pid, _untrack_child_pids

        _track_pid(100)  # bare parent line
        _track_child_pids({100: None}, parent_pid=999)  # child line with same PID
        _untrack_child_pids({100: None})
        lines = pid_file.read_text().strip().splitlines()
        assert "100" in lines  # bare line preserved


class TestCleanupOrphanedMcpServers:
    def test_dead_child_pruned(self, pid_file: Path) -> None:
        """Dead child PIDs should be removed from the file silently."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("99999:1\n")  # child=99999, parent=1
        _cleanup_orphaned_mcp_servers()
        assert "99999" not in pid_file.read_text()

    def test_alive_child_with_alive_parent_survives(self, pid_file: Path) -> None:
        """Child whose parent session is still alive should NOT be killed."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        my_pid = os.getpid()
        child_pid = 77777
        pid_file.write_text(f"{child_pid}:{my_pid}\n")

        def fake_kill(pid: int, sig: int) -> None:
            if pid == child_pid and sig == 0:
                return  # child alive
            if pid == my_pid and sig == 0:
                return  # parent alive
            raise ProcessLookupError

        with patch("os.kill", side_effect=fake_kill):
            killed = _cleanup_orphaned_mcp_servers()

        assert killed == 0
        assert str(child_pid) in pid_file.read_text()

    def test_alive_child_with_dead_parent_killed(self, pid_file: Path) -> None:
        """Child whose parent session died should be killed (PPid=1 confirms orphan)."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("77777:99999:5\n")  # parent 99999 is dead

        def fake_kill(pid: int, sig: int) -> None:
            if pid == 77777 and sig == 0:
                return  # child alive
            if pid == 99999 and sig == 0:
                raise ProcessLookupError  # parent dead
            # SIGKILL on child — allow

        orig_read = Path.read_text

        def patched_read(self_path: Path, *a: object, **kw: object) -> str:
            if "proc" in str(self_path) and "status" in str(self_path):
                return "Name:\tpersonalclaw-cli\nPPid:\t1\n"
            return orig_read(self_path, *a, **kw)  # type: ignore[arg-type]

        with (
            patch("os.kill", side_effect=fake_kill),
            patch.object(Path, "read_text", patched_read),
            patch("personalclaw.session_pid.sys") as mock_sys,
            patch("personalclaw.session_pid._started", return_value=5),
        ):
            mock_sys.platform = "linux"
            killed = _cleanup_orphaned_mcp_servers()

        assert killed == 1

    def test_alive_child_with_dead_parent_killed_macos(self, pid_file: Path) -> None:
        """macOS: orphan detected via libproc ppid lookup."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("77777:99999:5\n")

        def fake_kill(pid: int, sig: int) -> None:
            if pid == 77777 and sig == 0:
                return  # child alive
            if pid == 99999 and sig == 0:
                raise ProcessLookupError  # parent dead

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid.sys") as mock_sys,
            patch("personalclaw.session_pid._get_ppid_libproc", return_value=1),
            patch("personalclaw.session_pid._started", return_value=5),
        ):
            mock_sys.platform = "darwin"
            killed = _cleanup_orphaned_mcp_servers()

        assert killed == 1

    def test_orphan_not_shown_to_be_the_recorded_child_is_dropped_unsignalled(
        self, pid_file: Path, subtests
    ) -> None:
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        cases = (
            ("an entry with no start, from an earlier release", "77777:99999", 5),
            ("a child pid that started at another time", "77777:99999:5", 6),
            ("a child whose start cannot be read", "77777:99999:5", None),
        )
        for case, entry, now_started in cases:
            with row(subtests, case=case):
                pid_file.write_text(f"{entry}\n")
                sent: list[tuple[int, int]] = []

                def fake_kill(pid: int, sig: int) -> None:
                    if pid == 99999 and sig == 0:
                        raise ProcessLookupError  # parent dead
                    sent.append((pid, sig))

                with (
                    patch("os.kill", side_effect=fake_kill),
                    patch("personalclaw.session_pid.sys") as mock_sys,
                    patch("personalclaw.session_pid._get_ppid_libproc", return_value=1),
                    patch("personalclaw.session_pid._started", return_value=now_started),
                ):
                    mock_sys.platform = "darwin"
                    killed = _cleanup_orphaned_mcp_servers()

                assert killed == 0
                assert sent == [(77777, 0)]  # the liveness probe only
                assert pid_file.read_text() == ""

    def test_alive_child_with_dead_parent_pid_reused(self, pid_file: Path) -> None:
        """Child PID reused by unrelated process should NOT be killed."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("77777:99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            if pid == 77777 and sig == 0:
                return  # child alive (reused PID)
            if pid == 99999 and sig == 0:
                raise ProcessLookupError  # parent dead

        orig_read = Path.read_text

        def patched_read(self_path: Path, *a: object, **kw: object) -> str:
            if "proc" in str(self_path) and "status" in str(self_path):
                return "Name:\tvim\nPPid:\t5555\n"
            return orig_read(self_path, *a, **kw)  # type: ignore[arg-type]

        with (
            patch("os.kill", side_effect=fake_kill),
            patch.object(Path, "read_text", patched_read),
            patch("personalclaw.session_pid.sys") as mock_sys,
        ):
            mock_sys.platform = "linux"
            killed = _cleanup_orphaned_mcp_servers()

        assert killed == 0
        assert "77777" not in pid_file.read_text()  # stale entry pruned

    def test_alive_child_with_dead_parent_pid_reused_macos(self, pid_file: Path) -> None:
        """macOS: reused PID detected via libproc returning unrelated PPid."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("77777:99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            if pid == 77777 and sig == 0:
                return
            if pid == 99999 and sig == 0:
                raise ProcessLookupError

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid.sys") as mock_sys,
            patch("personalclaw.session_pid._get_ppid_libproc", return_value=5555),
        ):
            mock_sys.platform = "darwin"
            killed = _cleanup_orphaned_mcp_servers()

        assert killed == 0
        assert "77777" not in pid_file.read_text()

    def test_bare_pid_dead_pruned(self, pid_file: Path) -> None:
        """Dead bare PIDs should be pruned from the file."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            if pid == 99999 and sig == 0:
                raise ProcessLookupError
            raise ProcessLookupError

        with patch("os.kill", side_effect=fake_kill):
            killed = _cleanup_orphaned_mcp_servers()
        assert killed == 0
        assert "99999" not in pid_file.read_text()

    def test_bare_pid_alive_kept(self, pid_file: Path) -> None:
        """Alive bare PIDs should be kept in the file."""
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("88888\n")

        def fake_kill(pid: int, sig: int) -> None:
            if pid == 88888 and sig == 0:
                return  # alive

        with patch("os.kill", side_effect=fake_kill):
            killed = _cleanup_orphaned_mcp_servers()
        assert killed == 0
        assert "88888" in pid_file.read_text()

    def test_empty_file(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        pid_file.write_text("")
        assert _cleanup_orphaned_mcp_servers() == 0

    def test_no_file(self, pid_file: Path) -> None:
        from personalclaw.session_pid import _cleanup_orphaned_mcp_servers

        assert _cleanup_orphaned_mcp_servers() == 0


class TestCleanupOrphanedSessions:
    def test_preserves_non_agent_pids(self, session_pid_file: Path) -> None:
        """Bug fix: non-agent PIDs (MCP servers) must survive — not killed."""
        from personalclaw.session_pid import cleanup_orphaned_sessions

        session_pid_file.write_text("99998\n99999\n")

        def fake_kill(pid: int, sig: int) -> None:
            if sig == 0:
                return  # pretend both are alive

        with (
            patch(
                "personalclaw.session_pid._is_managed_agent_process",
                side_effect=lambda p: p == 99998,
            ),
            patch("personalclaw.session_pid._cleanup_orphaned_mcp_servers", return_value=0),
            patch("os.kill", side_effect=fake_kill),
        ):
            cleanup_orphaned_sessions()

        # File is truncated after startup cleanup
        content = session_pid_file.read_text()
        assert content == ""

    def test_agent_pids_killed(self, session_pid_file: Path) -> None:
        """ACP agent PIDs should be SIGKILL'd."""
        from personalclaw.session_pid import cleanup_orphaned_sessions

        gone_gateway = 7_000_001  # above any system's largest pid
        session_pid_file.write_text(f"{gone_gateway}:99998:5\n")

        kills: list[tuple[int, int]] = []

        def fake_kill(pid: int, sig: int) -> None:
            if pid == gone_gateway:
                raise ProcessLookupError
            kills.append((pid, sig))

        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("personalclaw.acp.transport._tree_of", return_value={}),
            patch("personalclaw.session_pid._started", return_value=5),
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid._cleanup_orphaned_mcp_servers", return_value=0),
        ):
            cleanup_orphaned_sessions()

        assert (99998, signal.SIGKILL) in kills
        assert session_pid_file.read_text() == ""

    def test_entries_without_a_start_are_dropped_not_signalled(
        self, session_pid_file: Path
    ) -> None:
        """Entries an earlier release wrote name no start, so nothing shows who has the pid now."""
        from personalclaw.session_pid import cleanup_orphaned_sessions

        gone_gateway = 7_000_001  # above any system's largest pid
        session_pid_file.write_text(f"99998\n{gone_gateway}:99997\n")

        kills: list[tuple[int, int]] = []

        def fake_kill(pid: int, sig: int) -> None:
            if pid == gone_gateway:
                raise ProcessLookupError
            kills.append((pid, sig))

        with (
            patch("personalclaw.session_pid._is_managed_agent_process", return_value=True),
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.session_pid._cleanup_orphaned_mcp_servers", return_value=0),
            # Both pids run now, so a start read now would name the processes that have them.
            patch("personalclaw.session_pid._started", return_value=5),
            patch("personalclaw.acp.transport._tree_of", return_value={}),
        ):
            cleanup_orphaned_sessions()

        assert [k for k in kills if k[0] in (99998, 99997)] == [(99998, 0), (99997, 0)]
        assert all(sig == 0 for _, sig in kills)  # liveness probes only
        assert session_pid_file.read_text() == ""

    def test_malformed_pid_files_deleted(
        self, tmp_path: Path, session_pid_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Malformed session_pid_*.txt files (e.g. MagicMock leak) should be deleted."""
        from personalclaw.session_pid import cleanup_orphaned_sessions

        monkeypatch.setattr("personalclaw.session_pid.config_dir", lambda: tmp_path)
        session_pid_file.write_text("")  # no agent PIDs to kill

        # Create one valid (dead process) and one malformed pid file
        (tmp_path / "session_pid_99999.txt").write_text("sess-dead")
        (tmp_path / "session_pid_mock.get_pid().txt").write_text("sess-mock")

        with (
            patch("personalclaw.session_pid._cleanup_orphaned_mcp_servers", return_value=0),
            patch("os.kill", side_effect=ProcessLookupError),
        ):
            cleanup_orphaned_sessions()

        # Both should be cleaned up
        assert not (tmp_path / "session_pid_99999.txt").exists()
        assert not (tmp_path / "session_pid_mock.get_pid().txt").exists()

    def test_malformed_pid_file_unlink_oserror_continues(
        self, tmp_path: Path, session_pid_file: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """OSError on malformed pid file unlink should not abort the cleanup loop."""
        from personalclaw.session_pid import cleanup_orphaned_sessions

        monkeypatch.setattr("personalclaw.session_pid.config_dir", lambda: tmp_path)
        session_pid_file.write_text("")

        # Create malformed + valid pid files
        (tmp_path / "session_pid_bad!name.txt").write_text("sess-bad")
        (tmp_path / "session_pid_99999.txt").write_text("sess-dead")

        original_unlink = Path.unlink

        def unlink_that_fails_on_bad(path_self, *a, **kw):
            if "bad!name" in path_self.name:
                raise OSError("permission denied")
            return original_unlink(path_self, *a, **kw)

        monkeypatch.setattr(Path, "unlink", unlink_that_fails_on_bad)

        with (
            patch("personalclaw.session_pid._cleanup_orphaned_mcp_servers", return_value=0),
            patch("os.kill", side_effect=ProcessLookupError),
        ):
            cleanup_orphaned_sessions()  # should not raise

        # bad!name still exists (unlink failed gracefully), valid one cleaned up
        assert (tmp_path / "session_pid_bad!name.txt").exists()
        assert not (tmp_path / "session_pid_99999.txt").exists()


class TestStaleSessionWorkspacesAreReaped:
    """#2994: the age budget needs an enforcer, and emptiness is not it.

    ``cleanup_stale_sessions()`` shipped with ``SESSION_MAX_AGE_SECS`` and zero
    production callers, so the 7-day budget had never run on a real home. The pass
    that WAS wired only collected *empty* dirs, so a workspace holding anything at
    all — a ``history.jsonl``, a ``tool_results/`` dir — was immortal.
    """

    @pytest.fixture()
    def sessions(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
        """Point BOTH reapers at a temp home — never the real one."""
        monkeypatch.setattr("personalclaw.session_pid.config_dir", lambda: tmp_path)
        monkeypatch.setattr("personalclaw.context_management.config_dir", lambda: tmp_path)
        d = tmp_path / "sessions"
        d.mkdir()
        return d

    @staticmethod
    def _workspace(sessions: Path, name: str, age_secs: float) -> Path:
        """A NON-empty workspace whose newest file is ``age_secs`` old."""
        ws = sessions / name
        ws.mkdir()
        (ws / "history.jsonl").write_text('{"role": "user"}\n', encoding="utf-8")
        stamp = time.time() - age_secs
        os.utime(ws / "history.jsonl", (stamp, stamp))
        os.utime(ws, (stamp, stamp))
        return ws

    def test_a_stale_non_empty_workspace_is_collected(
        self, sessions: Path, session_pid_file: Path
    ) -> None:
        from personalclaw.context_management import SESSION_MAX_AGE_SECS
        from personalclaw.session_pid import cleanup_orphaned_sessions

        stale = self._workspace(sessions, "dashboard:old", SESSION_MAX_AGE_SECS + 3600)
        fresh = self._workspace(sessions, "dashboard:new", 60)
        session_pid_file.write_text("")

        with (
            patch("personalclaw.session_pid._cleanup_orphaned_mcp_servers", return_value=0),
            patch("os.kill", side_effect=ProcessLookupError),
        ):
            cleanup_orphaned_sessions()

        assert not stale.exists(), "a workspace past the age budget must be reaped"
        assert (fresh / "history.jsonl").exists(), "a live workspace must survive"

    def test_the_sweep_reaps_by_the_owners_age_budget_whatever_it_is(
        self, sessions: Path, session_pid_file: Path, monkeypatch: pytest.MonkeyPatch, subtests
    ) -> None:
        """The sweep must DELEGATE, not re-derive the budget.

        An outcome test at the shipped seven days passes just as well if the sweep grows a
        second, hand-rolled age comparison, and two budgets drift. So the owner's budget
        (``context_management.SESSION_MAX_AGE_SECS``) is moved, both ways, and the real
        startup sweep runs over workspaces aged around it: what goes is exactly what is older
        than the budget as the owner has it now. A sweep that kept a seven-day number of its
        own keeps the three-hour-old workspace when the budget is two hours, and reaps the
        eight-day-old one when the budget is thirty days.
        """
        import personalclaw.context_management as context_management
        from personalclaw.session_pid import cleanup_orphaned_sessions

        hour, day = 3600, 86400
        ages = {"dashboard:hour": hour, "dashboard:hours": 3 * hour, "dashboard:days": 8 * day}
        budgets = (
            (2 * hour, {"dashboard:hour"}),
            (30 * day, {"dashboard:hour", "dashboard:hours", "dashboard:days"}),
        )
        assert len(budgets) == 2, "a budget was dropped from the table"
        for budget, kept in budgets:
            with row(subtests, budget=budget):
                for name, age in ages.items():
                    self._workspace(sessions, name, age)
                session_pid_file.write_text("")
                monkeypatch.setattr(context_management, "SESSION_MAX_AGE_SECS", budget)
                with (
                    patch("personalclaw.session_pid._cleanup_orphaned_mcp_servers", return_value=0),
                    patch("os.kill", side_effect=ProcessLookupError),
                ):
                    cleanup_orphaned_sessions()
                left = {d.name for d in sessions.iterdir()}
                for d in sessions.iterdir():
                    shutil.rmtree(d)
                assert left == kept, f"under a budget of {budget}s the sweep left {sorted(left)}"


class TestTransportTeardownUntracksParentPid:
    def test_teardown_untracks_parent_pid(self) -> None:
        """Verify transport teardown calls _untrack_pid with the saved PID."""
        from personalclaw.acp.transport import AcpProcess

        transport = AcpProcess(command=[], work_dir=".")
        transport._process = None
        transport._pid = 54321
        transport._sandbox_handle = None
        transport._child_pids = {}
        transport._stderr_lines = deque(["some error"], maxlen=20)
        mock_task = Mock()
        mock_task.done.return_value = False
        transport._stderr_task = mock_task

        with (
            patch("personalclaw.session._untrack_pid") as mock_untrack,
            patch("personalclaw.session._untrack_session_pid"),
        ):
            transport.teardown()

        assert transport._pid is None
        assert len(transport._stderr_lines) == 0
        assert transport._stderr_task is None
        mock_task.cancel.assert_called_once()
        mock_untrack.assert_called_once_with(54321)
