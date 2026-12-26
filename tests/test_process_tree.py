"""Tests for process tree tracking, recursive kill, and session cleanup."""

import signal
from unittest.mock import MagicMock, patch

import pytest

from personalclaw import process_facts
from personalclaw.acp.client import (
    AcpProcess,
    _direct_children,
    _get_child_pids,
    _is_our_child,
    _kill_escaped_children,
)

# ── 1. _get_child_pids: visited-set prevents infinite loops ──


class TestGetChildPidsVisitedSet:
    def test_cycle_terminates(self):
        """A→B→A cycle must not recurse infinitely."""
        call_count = 0

        def fake_direct(pid):
            nonlocal call_count
            call_count += 1
            return {1: [2], 2: [1]}.get(pid, [])

        with patch("personalclaw.acp.transport._direct_children", side_effect=fake_direct):
            result = _get_child_pids(1)
        assert result == [2]
        assert call_count <= 3

    def test_self_loop(self):
        with patch("personalclaw.acp.transport._direct_children", return_value=[42]):
            assert _get_child_pids(42) == []

    def test_diamond_deduplicates(self):
        tree = {1: [2, 3], 2: [4], 3: [4]}
        with patch(
            "personalclaw.acp.transport._direct_children", side_effect=lambda p: tree.get(p, [])
        ):
            assert sorted(_get_child_pids(1)) == [2, 3, 4]

    def test_none_pid(self):
        assert _get_child_pids(None) == []

    def test_no_children(self):
        with patch("personalclaw.acp.transport._direct_children", return_value=[]):
            assert _get_child_pids(999) == []

    def test_deep_chain(self):
        tree = {1: [2], 2: [3], 3: [4], 4: [5]}
        with patch(
            "personalclaw.acp.transport._direct_children", side_effect=lambda p: tree.get(p, [])
        ):
            assert _get_child_pids(1) == [2, 3, 4, 5]


# ── 2. _kill_escaped_children: handles dead PIDs and kills bottom-up ──


class TestKillEscapedChildren:
    def test_already_dead_pid(self):
        with patch("os.kill", side_effect=ProcessLookupError):
            _kill_escaped_children({999: 100})  # should not raise

    def test_kills_verified_child(self):
        def fake_kill(pid, sig):
            if sig == 0:
                return
            assert sig == signal.SIGKILL

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.acp.transport._is_our_child", return_value=True),
        ):
            _kill_escaped_children({42: 100})

    def test_skips_recycled_pid(self):
        kills = []

        def fake_kill(pid, sig):
            kills.append((pid, sig))
            if sig == 0:
                return

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.acp.transport._is_our_child", return_value=False),
        ):
            _kill_escaped_children({42: 100})
        assert all(sig == 0 for _, sig in kills)

    def test_kills_leaf_first(self):
        killed = []

        def fake_kill(pid, sig):
            if sig == signal.SIGKILL:
                killed.append(pid)

        with (
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.acp.transport._is_our_child", return_value=True),
        ):
            _kill_escaped_children({10: 1, 20: 2, 30: 3})
        assert killed == [30, 20, 10]


# ── 2b. _kill_escaped_children: what runs below the root or in its group now ──

# Pids above any system's largest, so none of them is a real process (or this one).
ROOT, CHILD, GRANDCHILD, LATE, OTHER = 7_000_100, 7_000_200, 7_000_300, 7_000_400, 7_000_500


def _table(*rows: tuple[int, int, int, int]) -> dict[int, process_facts.Process]:
    """A process table of ``(pid, ppid, pgid, started)`` rows."""
    return {
        pid: process_facts.Process(pid=pid, ppid=ppid, pgid=pgid, uid=0, started=started)
        for pid, ppid, pgid, started in rows
    }


class TestKillEscapedChildrenScan:
    def _sweep(self, table, child_pids, **kwargs) -> list[int]:
        """The pids *table* and *child_pids* lead the sweep to SIGKILL, in order; an agent
        process here is one that runs in *table* with the start it is checked against."""
        killed: list[int] = []

        def fake_kill(pid, sig):
            if sig == signal.SIGKILL:
                killed.append(pid)

        def ours(pid, expected_start=None):
            found = table.get(pid)
            return found is not None and found.started == expected_start

        with (
            patch("personalclaw.process_facts.processes", return_value=table),
            patch("personalclaw.process_facts.process", side_effect=table.get),
            patch("os.getpgrp", return_value=1),
            patch("os.kill", side_effect=fake_kill),
            patch("personalclaw.acp.transport._is_our_child", side_effect=ours),
        ):
            _kill_escaped_children(child_pids, **kwargs)
        return killed

    def test_sweeps_below_the_root_it_started_leaf_first(self):
        table = _table(
            (ROOT, 1, ROOT, 1000), (CHILD, ROOT, ROOT, 2000), (GRANDCHILD, CHILD, GRANDCHILD, 3000)
        )
        killed = self._sweep(table, {}, root_pid=ROOT, root_start=1000, pgid=ROOT)
        assert killed == [GRANDCHILD, CHILD]

    def test_scans_nothing_below_a_root_pid_that_started_at_another_time(self):
        table = _table((ROOT, 1, ROOT, 1001), (CHILD, ROOT, ROOT, 2000))
        assert self._sweep(table, {}, root_pid=ROOT, root_start=1000, pgid=ROOT) == []

    def test_scans_nothing_when_no_start_was_recorded_for_the_root(self):
        table = _table((ROOT, 1, ROOT, 1000), (CHILD, ROOT, ROOT, 2000))
        assert self._sweep(table, {}, root_pid=ROOT, root_start=None, pgid=ROOT) == []

    def test_a_recorded_member_still_in_the_group_shows_it_after_the_root_exits(self):
        table = _table((CHILD, 1, ROOT, 2000), (LATE, CHILD, ROOT, 4000))
        killed = self._sweep(table, {CHILD: 2000}, root_pid=ROOT, root_start=1000, pgid=ROOT)
        assert killed == [CHILD, LATE]

    def test_scans_no_group_that_nothing_recorded_is_in(self):
        # The group's number now names another program's group: its members started later.
        table = _table((OTHER, 1, ROOT, 5000))
        assert self._sweep(table, {CHILD: 2000}, root_pid=ROOT, root_start=1000, pgid=ROOT) == []
        assert self._sweep(table, {}, pgid=ROOT) == []


# ── 3. _is_our_child: allowlist and start-time verification ──


class TestIsOurChild:
    @pytest.fixture(autouse=True)
    def _force_linux(self):
        with patch("personalclaw.acp.transport.sys") as mock_sys:
            mock_sys.platform = "linux"
            yield

    def test_rejects_missing_proc(self):
        with patch("personalclaw.acp.transport.Path") as mock_path_cls:
            mock_path_cls.return_value.exists.return_value = False
            assert _is_our_child(999, expected_start=1) is False

    def test_rejects_unknown_binary(self):
        with patch("personalclaw.acp.transport.Path") as mock_path_cls:
            inst = mock_path_cls.return_value
            inst.exists.return_value = True
            inst.read_bytes.return_value = b"postgres\x00--flag"
            assert _is_our_child(999, expected_start=1) is False

    def test_rejects_start_time_mismatch(self):
        with (
            patch("personalclaw.acp.transport.Path") as mock_path_cls,
            patch("personalclaw.acp.transport._get_start_time", return_value=200),
        ):
            inst = mock_path_cls.return_value
            inst.exists.return_value = True
            inst.read_bytes.return_value = b"claude\x00acp"
            assert _is_our_child(999, expected_start=100) is False

    def test_accepts_matching_agent(self):
        with (
            patch("personalclaw.acp.transport.Path") as mock_path_cls,
            patch("personalclaw.acp.transport._get_start_time", return_value=100),
        ):
            inst = mock_path_cls.return_value
            inst.exists.return_value = True
            # The allowlist covers ACP agent CLIs (claude) and MCP runtimes;
            # personalclaw's own agent now runs in-process (no self-spawned CLI).
            inst.read_bytes.return_value = b"claude\x00acp"
            assert _is_our_child(999, expected_start=100) is True

    def test_accepts_mcp_in_name(self):
        with (
            patch("personalclaw.acp.transport.Path") as mock_path_cls,
            patch("personalclaw.acp.transport._get_start_time", return_value=50),
        ):
            inst = mock_path_cls.return_value
            inst.exists.return_value = True
            inst.read_bytes.return_value = b"my-mcp-server\x00serve"
            assert _is_our_child(999, expected_start=50) is True

    def test_none_start_time_denied(self):
        with patch("personalclaw.acp.transport.Path") as mock_path_cls:
            inst = mock_path_cls.return_value
            inst.exists.return_value = True
            inst.read_bytes.return_value = b"personalclaw-cli\x00acp"
            assert _is_our_child(999, expected_start=None) is False


# ── 4. _direct_children: /proc and pgrep fallback ──


class TestDirectChildren:
    def test_proc_children_parsed(self):
        with (
            patch("personalclaw.acp.transport.sys") as mock_sys,
            patch("personalclaw.acp.transport.Path") as mock_path_cls,
        ):
            mock_sys.platform = "linux"
            mock_path = MagicMock()
            mock_path_cls.return_value = mock_path
            mock_path.is_dir.return_value = True
            child_file = MagicMock()
            child_file.exists.return_value = True
            child_file.read_text.return_value = "200 300 "
            tid = MagicMock()
            tid.__truediv__ = lambda self, x: child_file
            mock_path.iterdir.return_value = [tid]
            result = _direct_children(100)
        assert result == [200, 300]


# ── 5. _snapshot_process_tree: captures full descendant tree ──


class TestSnapshotProcessTree:
    # PID-tree tracking moved onto AcpProcess (transport.py) in the client/transport
    # split: the snapshot is AcpProcess.snapshot_process_tree(); _pid/_child_pids are
    # the transport's own attributes (the AcpClient properties just delegate to them).
    # These tests build a bare AcpProcess via __new__ and set only what the method reads.

    @pytest.mark.asyncio
    async def test_tracks_all_descendants(self, tmp_path):
        proc = AcpProcess.__new__(AcpProcess)
        proc._pid = 100
        proc._child_pids = {}

        with (
            patch("personalclaw.acp.transport._get_child_pids", return_value=[200, 300, 400]),
            patch("personalclaw.acp.transport._get_start_time", side_effect=lambda p: p * 10),
            patch("personalclaw.session_pid.config_dir", return_value=tmp_path),
        ):
            await proc.snapshot_process_tree()

        assert proc._child_pids == {200: 2000, 300: 3000, 400: 4000}
        # Verify child:parent:started lines written to agent_pids.txt
        content = (tmp_path / "agent_pids.txt").read_text()
        lines = {ln.strip() for ln in content.splitlines() if ln.strip()}
        assert lines == {"200:100:2000", "300:100:3000", "400:100:4000"}

    @pytest.mark.asyncio
    async def test_no_descendants_no_tracking(self):
        proc = AcpProcess.__new__(AcpProcess)
        proc._pid = 100
        proc._child_pids = {}

        with patch("personalclaw.acp.transport._get_child_pids", return_value=[]):
            await proc.snapshot_process_tree()

        assert proc._child_pids == {}

    @pytest.mark.asyncio
    async def test_merges_early_and_late_snapshots(self, tmp_path):
        """Early snapshot from spawn() + late snapshot from snapshot_process_tree() merge."""
        proc = AcpProcess.__new__(AcpProcess)
        proc._pid = 100
        # Simulate early snapshot already captured PID 200
        proc._child_pids = {200: 2000}

        with (
            patch("personalclaw.acp.transport._get_child_pids", return_value=[200, 300]),
            patch("personalclaw.acp.transport._get_start_time", side_effect=lambda p: p * 10),
            patch("personalclaw.session_pid.config_dir", return_value=tmp_path),
        ):
            await proc.snapshot_process_tree()

        # PID 200 keeps original start_time, PID 300 is new
        assert proc._child_pids == {200: 2000, 300: 3000}


# ── 6. _track_pid / _untrack_pid file operations ──


class TestPidTracking:
    def test_track_and_untrack(self, tmp_path):
        """_track_pid appends, _untrack_pid removes."""
        from personalclaw.session_pid import _track_pid, _untrack_pid

        pid_file = tmp_path / "pids.txt"
        with patch("personalclaw.session_pid._pid_file_path", return_value=pid_file):
            _track_pid(100)
            _track_pid(200)
            _track_pid(300)
            assert "100" in pid_file.read_text()
            assert "200" in pid_file.read_text()

            _untrack_pid(200)
            content = pid_file.read_text()
            assert "200" not in content
            assert "100" in content
            assert "300" in content
