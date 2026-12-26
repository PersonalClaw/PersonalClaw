"""Process tracking and orphan cleanup for ACP agent sessions.

Manages PID files (``agent_pids.txt`` and ``session_pids.txt``) that
track spawned ACP agent processes.  Provides startup cleanup, periodic
sweeping, and per-process track/untrack operations.

An entry records when its process started (``process_facts``), as its last ``:``-separated
field: ``<gateway_pid>:<pid>:<started>`` in ``session_pids.txt`` and
``<child_pid>:<parent_pid>:<started>`` in ``agent_pids.txt``. A process is signalled only while
its start is still the recorded one, read right before the signal: once a process has exited, the
system may give its pid to any other program of the same user. An entry with no start (one an
earlier release wrote) proves nothing, so its process is never signalled: the entry is logged
and dropped instead.

See ``session.py`` module docstring for the full Process Sweep Architecture.
"""

import ctypes
import ctypes.util
import fcntl
import logging
import os
import signal
import struct
import subprocess
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from personalclaw import process_facts
from personalclaw.config import loader as config_loader
from personalclaw.llm.base import ModelProvider


def config_dir() -> Path:
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()


logger = logging.getLogger(__name__)

_PID_FILE = "agent_pids.txt"
_SESSION_PID_FILE = "session_pids.txt"


def _pid_file_path() -> Path:
    return config_dir() / _PID_FILE


def _session_pid_file_path() -> Path:
    return config_dir() / _SESSION_PID_FILE


@contextmanager
def _session_pid_file_lock():  # type: ignore[no-untyped-def]
    """Exclusive file lock for session PID file operations."""
    from personalclaw.durability.home_paths import open_lock

    lock_path = _session_pid_file_path().with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open_lock(lock_path) as lock_fd:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)


def _started(pid: int) -> int | None:
    """When *pid* started, in the kernel's own count (``process_facts``), or ``None`` when it is
    not running or that cannot be read."""
    found = process_facts.process(pid)
    return found.started if found is not None else None


def _track_session_pid(pid: int) -> None:
    """Append an ACP agent PID to the session tracking file (dedup).

    Entries are written as ``<gateway_pid>:<child_pid>:<started>`` so each gateway
    instance can identify and sweep only its own children, and a sweep can tell the
    process from another program given the same pid later. Called right after the
    spawn; a start that cannot be read then leaves ``<gateway_pid>:<child_pid>``,
    which no sweep ever signals.
    """
    started = _started(pid)
    entry = f"{os.getpid()}:{pid}" if started is None else f"{os.getpid()}:{pid}:{started}"
    with _session_pid_file_lock():
        path = _session_pid_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            existing = set(path.read_text(encoding="utf-8").split())
            if entry in existing:
                return
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{entry}\n")


def agent_processes_of_this_gateway() -> set[int]:
    """The agent CLI processes this gateway spawned (its ACP sessions and warm pool), by pid.

    Read from the ``<gateway_pid>:<pid>:<started>`` entries :func:`_track_session_pid` writes at
    every spawn. An entry can outlive its process until a sweep prunes it, so a caller matches these
    against processes it sees running rather than trusting each one to be alive.
    """
    mine = str(os.getpid())
    with _session_pid_file_lock():
        path = _session_pid_file_path()
        entries = path.read_text(encoding="utf-8").split() if path.exists() else []
    fields = [e.split(":") for e in entries]
    return {int(f[1]) for f in fields if len(f) in (2, 3) and f[0] == mine and f[1].isdigit()}


@contextmanager
def _pid_file_lock():  # type: ignore[no-untyped-def]
    """Exclusive file lock for all PID file read-modify-write operations."""
    from personalclaw.durability.home_paths import open_lock

    lock_path = _pid_file_path().with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open_lock(lock_path) as lock_fd:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)


def _is_managed_agent_process(pid: int) -> bool:
    """Check if a PID belongs to an agent process managed by PersonalClaw (guards against PID recycling)."""  # noqa: E501
    try:
        if sys.platform == "linux":
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
            return b"claude" in cmdline
        # macOS: use ps
        out = subprocess.check_output(
            ["ps", "-o", "command=", "-p", str(pid)],
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        return b"claude" in out
    except Exception:
        return False


def _collect_active_pids(sessions: "dict") -> tuple[set[int], bool]:
    """Extract PIDs from live sessions. Returns ``(pids, ok)``.

    If any session's PID is not an int or extraction fails,
    returns ``(partial_set, False)`` — caller should skip the sweep.
    """
    pids: set[int] = set()
    for sess in sessions.values():
        # ACP provider: long-lived process PID via client._pid
        client = getattr(sess.provider, "client", None)
        if client is not None:
            try:
                pid = client._pid  # type: ignore[attr-defined]
                if not isinstance(pid, int):
                    logger.warning(
                        "PID for session is not an int (%r) — skipping orphan sweep this cycle", pid
                    )
                    return pids, False
                pids.add(pid)
            except Exception:
                logger.warning("Failed to read PID for session — skipping orphan sweep this cycle")
                return pids, False
        # CC provider: protect long-lived process PID (per_session mode)
        cc_proc = getattr(sess.provider, "_proc", None)
        if cc_proc is not None and cc_proc.returncode is None:
            pids.add(cc_proc.pid)
        # CC provider: protect in-flight subprocess PID (ephemeral mode)
        active_proc = getattr(sess.provider, "_active_proc", None)
        if active_proc is not None and active_proc.returncode is None:
            pids.add(active_proc.pid)
    return pids, True


def _kill_if_still(pid: int, started: int | None) -> bool:
    """SIGKILL *pid* only while it is the process that started at *started*; True once sent.

    The start is read right before the signal: a pid the system has given another program since
    starts at another moment, and a start that cannot be read proves nothing."""
    if pid <= 0 or started is None or _started(pid) != started:
        logger.info(
            "PID %d is not the process recorded with it (its start differs or cannot be read), "
            "so it was not signalled",
            pid,
        )
        return False
    try:
        os.kill(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True


def _in_group(pid: int, pgid: int) -> bool:
    try:
        return os.getpgid(pid) == pgid
    except OSError:
        return False


def _kill_pid_tree(pid: int, started: int) -> tuple[int, bool]:
    """Kill *pid*, the agent process recorded as started at *started*, with what is left in the
    process group it leads and the ACP agent processes below it (bottom-up).

    The recorded start is what shows it to be the agent, whatever its program is called. What it
    started in a group of its own is not the agent's (a server a loop keeps through a restart):
    that ends with its run (``run_processes``).

    Its descendants are read with their starts only while *pid* is still that process
    (``acp.transport._tree_of``), and each one, the root last, is signalled only while its start
    is still the one read (:func:`_kill_if_still`). When *pid* is another process now, nothing
    is signalled.

    Returns ``(total_killed, root_killed)`` so callers can distinguish
    whether the root process itself was sent SIGKILL.
    """
    if pid <= 0:
        return 0, False
    # circular import: session_pid → acp → acp.client → session → session_pid
    from personalclaw.acp.transport import _tree_of

    killed = 0
    below = _tree_of(pid, started, pid)
    if below is None:
        logger.info(
            "PID %d is not the agent process its entry recorded (its start differs or cannot be "
            "read), so nothing below it was signalled",
            pid,
        )
    else:
        # Bottom-up: the scan lists a parent before what it started.
        for cpid in reversed(list(below)):
            ours = _in_group(cpid, pid) or _is_managed_agent_process(cpid)
            if ours and _kill_if_still(cpid, below[cpid]):
                killed += 1
    root_killed = _kill_if_still(pid, started)
    return killed + int(root_killed), root_killed


def _write_back_pid_file(killed_or_dead: set[str]) -> None:
    """Remove *killed_or_dead* entries from the session PID file."""
    with _session_pid_file_lock():
        path = _session_pid_file_path()
        if path.exists():
            current = path.read_text(encoding="utf-8").splitlines()
            keep = [
                entry for entry in current if entry.strip() and entry.strip() not in killed_or_dead
            ]
            path.write_text(
                ("\n".join(keep) + "\n") if keep else "",
                encoding="utf-8",
            )


def _sweep_pid_entries(
    lines: list[str],
    *,
    should_skip_tagged: "Callable[[int, int], bool]",
    should_skip_bare: "Callable[[int], bool]",
    is_managed: "Callable[[int], bool] | None" = None,
    dry_run: bool = False,
) -> tuple[int, set[str], list[tuple[int, int]]]:
    """Shared per-entry sweep logic for startup and periodic cleanup.

    Parses each line, applies caller-provided skip predicates, probes
    liveness, and either kills orphaned ACP agent processes or collects
    them as candidates (when *dry_run* is True). An entry that records no
    start is dropped without a signal, with a log line; one whose process
    started at another time is refused at the kill (:func:`_kill_pid_tree`)
    and dropped then.

    Returns:
        ``(killed_count, killed_or_dead_entries, candidates)`` where
        *candidates*, each ``(pid, started)``, is non-empty only when ``dry_run=True``.
    """
    killed = 0
    killed_or_dead: set[str] = set()
    candidates: list[tuple[int, int]] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            fields = stripped.split(":")
            started: int | None = None
            if len(fields) > 3:
                killed_or_dead.add(stripped)
                continue
            if len(fields) > 1:
                try:
                    gw_pid = int(fields[0])
                    pid = int(fields[1])
                    if len(fields) == 3:
                        started = int(fields[2])
                except ValueError:
                    killed_or_dead.add(stripped)
                    continue
                if gw_pid <= 0 or pid <= 0:
                    killed_or_dead.add(stripped)
                    continue
                if should_skip_tagged(gw_pid, pid):
                    continue
            else:
                try:
                    pid = int(stripped)
                except ValueError:
                    killed_or_dead.add(stripped)
                    continue
                if pid <= 0:
                    killed_or_dead.add(stripped)
                    continue
                if should_skip_bare(pid):
                    continue
            # Probe liveness
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                killed_or_dead.add(stripped)
                continue
            except PermissionError:
                logger.debug("No permission to signal PID %s — skipping", pid)
                continue
            except OSError:
                continue
            # Managed check (periodic only)
            if is_managed is not None and is_managed(pid):
                continue
            if started is None:
                logger.info(
                    "Agent process entry %s records no start, so PID %d was not signalled; "
                    "the entry is dropped",
                    stripped,
                    pid,
                )
                killed_or_dead.add(stripped)
                continue
            if _started(pid) != started:
                # The pid is another process's now, or its start cannot be read.
                killed_or_dead.add(stripped)
                continue
            if dry_run:
                candidates.append((pid, started))
                continue
            total_killed, root_killed = _kill_pid_tree(pid, started)
            killed += total_killed
            if root_killed or _started(pid) != started:
                killed_or_dead.add(stripped)
        except Exception:
            logger.debug("Error processing PID entry %s", stripped, exc_info=True)
    return killed, killed_or_dead, candidates


def _periodic_pid_sweep(
    my_gw_pid: int, active_pids: set[int]
) -> tuple[set[str], list[tuple[int, int]]]:
    """Identify orphan candidates off the event loop (no killing here).

    Runs in a worker thread. Returns ``(killed_or_dead, candidates)`` where
    *killed_or_dead* are entries to prune (dead/invalid) and *candidates* are
    the ``(pid, started)`` of processes that appear orphaned and should be
    killed — but the final kill decision is made back on the event loop where
    ``self._sessions`` is authoritative.

    Also reaps entries from dead gateways so that orphans are cleaned up
    regardless of gateway restart (the LaunchAgent daemon may run for days
    without a restart, so startup cleanup never fires).
    """
    from personalclaw.durability.home_paths import LinkInTheWay, open_lock

    path = _session_pid_file_path()
    if not path.exists():
        return set(), []
    lock_path = path.with_suffix(".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        lock_fd = open_lock(lock_path)
    except (OSError, LinkInTheWay):
        return set(), []
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return set(), []
        try:
            lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        lock_fd.close()

    if not lines:
        return set(), []

    def _should_skip_tagged(gw_pid: int, pid: int) -> bool:
        if gw_pid == my_gw_pid:
            return False  # our entry — always process
        # Entry belongs to another gateway: skip only if that gateway is alive.
        # If it's dead, this PID is orphaned and we should reap it.
        try:
            os.kill(gw_pid, 0)
            return True  # other gateway alive — it owns this PID
        except ProcessLookupError:
            return False  # other gateway dead — orphan candidate
        except (PermissionError, OSError):
            return True  # can't determine — preserve (fail-closed)

    _, killed_or_dead, candidates = _sweep_pid_entries(
        lines,
        should_skip_tagged=_should_skip_tagged,
        should_skip_bare=lambda _p: False,
        is_managed=lambda p: p in active_pids,
        dry_run=True,
    )
    return killed_or_dead, candidates


def _kill_confirmed_and_writeback(
    my_gw_pid: int, confirmed: list[tuple[int, int]], killed_or_dead: set[str]
) -> int:
    """Kill confirmed orphans, each ``(pid, started)`` as its entry recorded it, and write back
    the PID file (sync, thread-safe). An entry of this gateway whose process is gone or is another
    process now is dropped; one a dead gateway left is dropped by the next sweep."""
    orphan_killed = 0
    for pid, started in confirmed:
        total, root = _kill_pid_tree(pid, started)
        orphan_killed += total
        if root or _started(pid) != started:
            killed_or_dead.add(f"{my_gw_pid}:{pid}:{started}")
    if killed_or_dead:
        _write_back_pid_file(killed_or_dead)
    return orphan_killed


def _held_process(provider: ModelProvider) -> Any:
    """The running process *provider* holds a handle of itself, not through an agent client, or
    ``None``."""
    for name in ("_proc", "_active_proc"):
        proc = getattr(provider, name, None)
        if proc is not None and proc.returncode is None:
            return proc
    return None


def _kill_held(proc: Any) -> None:
    """SIGKILL the process *proc* is the handle of. Through the handle, never by its pid: a handle
    signals nothing once its process has been collected."""
    try:
        proc.kill()
    except OSError:
        pass


def _sync_kill_provider(provider: ModelProvider) -> None:
    """Synchronously kill a provider's agent process and what runs in its process group.

    Used during CancelledError handling where async shutdown is unreliable
    (asyncio.shield + await raises CancelledError immediately, leaving
    shutdown fire-and-forget).  Sends SIGTERM then SIGKILL to the entire
    process group so MCP server children are reaped alongside the root.

    The group is signalled only once the agent is shown to be the process recorded at its spawn,
    leading it, and each signal goes out only while one of the members seen then is still in it
    (``run_processes.group_still``): after that the number may be another program's. A provider
    that holds a process handle of its own is signalled through the handle, which signals nothing
    once its process has been collected.
    """
    from personalclaw import run_processes

    client = getattr(provider, "_client", None)
    pid = getattr(client, "_pid", None) if client else None
    if pid is None:
        held = _held_process(provider)
        if held is not None:
            _kill_held(held)
        return

    table = process_facts.processes()
    agent = table.get(pid)
    recorded = getattr(client, "_start_time", None)
    if agent is None or recorded is None or agent.started != recorded or agent.pgid != pid:
        logger.info("PID %d is not shown to be the agent a leaked provider started", pid)
        return
    if pid == os.getpgrp():
        return
    members = [(p.pid, p.started) for p in table.values() if p.pgid == pid]
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if not run_processes.group_still(pid, members):
            return
        try:
            os.killpg(pid, sig)
        except OSError:
            break
        if sig == signal.SIGTERM:
            import time as _time

            _time.sleep(0.1)  # brief grace period before escalating
    logger.warning("_sync_kill_provider: killed process group %d of a leaked provider", pid)


_libproc: ctypes.CDLL | None = None


def _get_ppid_libproc(pid: int) -> int:
    """Get parent PID via libproc (macOS) - no entitlement required."""
    global _libproc
    if _libproc is None:
        path = ctypes.util.find_library("proc")
        if path is None:
            raise OSError("libproc not found")
        _libproc = ctypes.CDLL(path)
        _libproc.proc_pidinfo.argtypes = [
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint64,
            ctypes.c_void_p,
            ctypes.c_int,
        ]
        _libproc.proc_pidinfo.restype = ctypes.c_int
    PROC_PIDTBSDINFO = 3  # noqa: N806 — macOS kernel constant
    buf = ctypes.create_string_buffer(136)
    ret = _libproc.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, buf, 136)
    if ret <= 0:
        return -1
    return struct.unpack_from("<I", buf.raw, 16)[0]


def _cleanup_orphaned_mcp_servers() -> int:
    """Kill tracked child PIDs whose parent ACP agent session is dead.

    Child entries are stored as ``child_pid:parent_pid:started`` in ``agent_pids.txt``.
    A child is orphaned when its parent PID is no longer alive.  Bare PID
    lines (sandbox root PIDs) are pruned when the process is confirmed dead.

    Zero false positives: we only kill PIDs we tracked, only when the
    specific parent session that spawned them is confirmed dead, and only
    while the child's start is still the one its entry recorded. An entry
    with no start is dropped with a log line, never signalled.
    """
    path = _pid_file_path()
    if not path.exists():
        return 0

    # Hold the lock for the entire read-kill-write cycle so that a concurrent
    # _untrack_child_pids (clean shutdown) cannot remove an entry between our
    # read and our kill decision.  os.kill is non-blocking so lock duration is
    # negligible.
    with _pid_file_lock():
        lines = path.read_text(encoding="utf-8").splitlines()
        killed = 0
        lines_to_remove: set[str] = set()

        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if ":" not in stripped:
                # Bare PID (sandbox root). Prune if dead.
                try:
                    os.kill(int(stripped), 0)
                except ProcessLookupError:
                    lines_to_remove.add(stripped)
                except (ValueError, PermissionError, OSError):
                    pass
                continue
            parts = stripped.split(":")
            if len(parts) > 3:
                continue
            try:
                child_pid = int(parts[0])
                parent_pid = int(parts[1])
                started = int(parts[2]) if len(parts) == 3 else None
            except (ValueError, IndexError):
                continue

            # Is the child still alive?
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                lines_to_remove.add(stripped)  # confirmed dead — prune
                continue
            except (PermissionError, OSError):
                continue  # alive (different user) or unknown — leave alone

            # Is the parent session still alive?
            try:
                os.kill(parent_pid, 0)
            except ProcessLookupError:
                # Parent confirmed dead → child is orphaned — kill it.
                # Guard against PID reuse: if the child was truly ours, its
                # PPid should be 1 (reparented to init) since the parent died.
                # A reused PID would have a different PPid.
                try:
                    if sys.platform == "linux":
                        ppid_line = Path(f"/proc/{child_pid}/status").read_text()
                        for ln in ppid_line.splitlines():
                            if ln.startswith("PPid:"):
                                actual_ppid = int(ln.split()[1])
                                break
                        else:
                            actual_ppid = -1
                    else:
                        # Use libproc directly - ps requires
                        # com.apple.system-task-ports.read entitlement
                        # on macOS 26+ which some ACP agents lack.
                        actual_ppid = _get_ppid_libproc(child_pid)
                except Exception:
                    actual_ppid = -1  # can't read - process died between checks
                if actual_ppid not in (1, parent_pid):
                    # PID was reused by an unrelated process — just prune
                    lines_to_remove.add(stripped)
                    continue
                if started is None:
                    logger.info(
                        "MCP server entry %s records no start, so PID %d was not signalled; "
                        "the entry is dropped",
                        stripped,
                        child_pid,
                    )
                elif _kill_if_still(child_pid, started):
                    killed += 1
                lines_to_remove.add(stripped)
            except (PermissionError, OSError):
                continue  # cannot confirm death — leave child alone

        if lines_to_remove:
            kept = [ln for ln in lines if ln.strip() not in lines_to_remove]
            path.write_text(
                "\n".join(kept) + "\n" if kept else "",
                encoding="utf-8",
            )

    return killed


def cleanup_orphaned_sessions() -> None:
    """Kill leftover ACP agent processes from a previous gateway run.

    Reads ``session_pids.txt`` (written at spawn time), validates each
    PID is still the ACP agent process its entry recorded (the same start,
    which guards against PID recycling), kills descendants bottom-up, then
    truncates the file.

    Runs at gateway startup before any new sessions are created, so the file
    contains only PIDs from the previous run.

    Also sweeps orphaned MCP server processes via ``_cleanup_orphaned_mcp_servers``
    which uses the separate ``agent_pids.txt`` (child:parent format).

    Additionally cleans up:
    - Stale ``session_pid_*.txt`` files for processes that no longer exist.
    - Empty directories under ``sessions/`` left by subagents that produced
      no output before timing out.
    - Session workspaces untouched for ``SESSION_MAX_AGE_SECS`` (7 days), via
      :func:`context_management.cleanup_stale_sessions`. Emptiness and age are
      separate axes: a workspace holding a ``history.jsonl`` or a
      ``tool_results/`` dir is never empty, so before this pass existed the
      age budget had no enforcer and retained tool output never expired
      (#2994).
    """
    # Step 1: Read file under lock (fast I/O only)
    with _session_pid_file_lock():
        path = _session_pid_file_path()
        lines: list[str] = path.read_text(encoding="utf-8").splitlines() if path.exists() else []

    # Step 2: Process outside lock (slow: os.kill, the process-table read, SIGKILL)
    def _skip_tagged(gw_pid: int, _pid: int) -> bool:
        """Skip if owning gateway is still alive."""
        try:
            os.kill(gw_pid, 0)
            return True  # gateway alive — preserve
        except ProcessLookupError:
            return False  # gateway dead — orphan
        except (PermissionError, OSError):
            return True  # can't tell — preserve

    killed, killed_or_dead, _ = _sweep_pid_entries(
        lines,
        should_skip_tagged=_skip_tagged,
        should_skip_bare=lambda _pid: False,  # startup processes all entries
    )

    # Step 3: Re-read and write under lock — only remove handled entries,
    # preserving entries for alive gateways and un-signalable processes.
    if killed_or_dead:
        _write_back_pid_file(killed_or_dead)

    if killed:
        logger.info("Cleaned up %d orphaned ACP agent processes", killed)

    # Second pass: sweep MCP servers that escaped process-group kill
    mcp_killed = _cleanup_orphaned_mcp_servers()
    if mcp_killed:
        logger.info("Cleaned up %d orphaned MCP server processes", mcp_killed)

    # Third pass: remove stale session_pid_*.txt files for dead processes
    stale_pid_files = 0
    for pid_file in config_dir().glob("session_pid_*.txt"):
        try:
            pid = int(pid_file.stem.removeprefix("session_pid_"))
            os.kill(pid, 0)  # raises ProcessLookupError if dead
        except ProcessLookupError:
            pid_file.unlink(missing_ok=True)
            stale_pid_files += 1
        except ValueError:
            # Malformed filename (e.g. MagicMock leak) -- safe to delete
            logger.debug("Removing malformed pid file: %s", pid_file.name)
            try:
                pid_file.unlink(missing_ok=True)
                stale_pid_files += 1
            except OSError:
                logger.debug("Could not remove malformed pid file: %s", pid_file.name)
        except (PermissionError, OSError):
            pass  # alive but different user, or unexpected
    if stale_pid_files:
        logger.info("Cleaned up %d stale session PID files", stale_pid_files)

    # Fourth pass: remove empty session workspace dirs (orphaned subagent dirs)
    sessions_dir = config_dir() / "sessions"
    empty_dirs = 0
    if sessions_dir.exists():
        for d in sessions_dir.iterdir():
            if d.is_dir() and not any(d.iterdir()):
                try:
                    d.rmdir()
                    empty_dirs += 1
                except OSError:
                    pass  # directory became non-empty or was already removed
    if empty_dirs:
        logger.info("Cleaned up %d empty session workspace dirs", empty_dirs)

    # Fifth pass: remove session workspaces past their age budget. The fourth
    # pass only collects empty dirs, so this is the only enforcer of
    # SESSION_MAX_AGE_SECS on disk.
    from personalclaw.context_management import cleanup_stale_sessions

    cleanup_stale_sessions()


def _track_pid(pid: int) -> None:
    """Append a PID to the tracking file."""
    with _pid_file_lock():
        path = _pid_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{pid}\n")


def _track_child_pids(pids: dict[int, int | None], parent_pid: int = 0) -> None:
    """Append descendant PIDs to the tracking file as ``child:parent:started`` entries.

    *pids* maps each pid to the start recorded when it was found; one with no start is written
    as ``child:parent``, which no sweep ever signals."""
    if not pids:
        return
    with _pid_file_lock():
        path = _pid_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = set(path.read_text(encoding="utf-8").splitlines()) if path.exists() else set()
        with open(path, "a", encoding="utf-8") as f:
            for pid, started in pids.items():
                entry = f"{pid}:{parent_pid}"
                if started is not None:
                    entry = f"{entry}:{started}"
                if entry not in existing:
                    f.write(f"{entry}\n")
                    existing.add(entry)


def _untrack_child_pids(pids: dict[int, int | None]) -> None:
    """Remove descendant PIDs from the tracking file."""
    if not pids:
        return
    to_remove = {str(p) for p in pids}
    with _pid_file_lock():
        path = _pid_file_path()
        if not path.exists():
            return
        lines = path.read_text(encoding="utf-8").splitlines()
        lines = [
            ln for ln in lines if ":" not in ln.strip() or ln.strip().split(":")[0] not in to_remove
        ]
        path.write_text("\n".join(lines) + "\n" if lines else "", encoding="utf-8")


def _untrack_pid(pid: int) -> None:
    """Remove a PID from the tracking file."""
    with _pid_file_lock():
        path = _pid_file_path()
        if not path.exists():
            return
        lines = path.read_text(encoding="utf-8").splitlines()
        lines = [ln for ln in lines if ln.strip() != str(pid)]
        path.write_text("\n".join(lines) + "\n" if lines else "", encoding="utf-8")


def tie_to_session(pid: object, session_key: str) -> None:
    """Record that the agent process *pid* serves the session *session_key*
    (``session_pid_<pid>.txt``), where the tool server its agent CLI runs (``mcp-core``) finds the
    chat it serves by walking up from its own process (``mcp_core._resolve_session_key``).

    That server is told its chat in its environment when the agent CLI is started for one. A
    warm-pool process is started before any chat, so it is tied to the session that claims it
    (``SessionManager.get_or_create``), and each dashboard turn ties its process again
    (``chat_runner``). A server with no tie names no chat, and makes none of the calls it is asked
    for. Written whole (``atomic_write``), so the server never reads half a key; a tie that cannot
    be written is logged and leaves the server's calls refused rather than guessed."""
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0 or not session_key:
        return
    from personalclaw.atomic_write import atomic_write

    try:
        atomic_write(config_dir() / f"session_pid_{pid}.txt", session_key)
    except OSError:
        logger.warning("could not tie agent process %d to its session", pid, exc_info=True)


def _untrack_session_pid(pid: int) -> None:
    """Remove this gateway's ``<gw_pid>:<pid>`` entry from the session PID
    tracking file.  Called on clean provider shutdown so the periodic
    orphan sweep doesn't race against legitimate still-running ACP agent
    processes whose in-memory session entry has transiently gone away
    (e.g. during compaction/reset/replace)."""
    entry = f"{os.getpid()}:{pid}"
    with _session_pid_file_lock():
        path = _session_pid_file_path()
        if not path.exists():
            return
        lines = path.read_text(encoding="utf-8").splitlines()
        lines = [
            ln for ln in lines if ln.strip() != entry and not ln.strip().startswith(f"{entry}:")
        ]
        path.write_text("\n".join(lines) + "\n" if lines else "", encoding="utf-8")
