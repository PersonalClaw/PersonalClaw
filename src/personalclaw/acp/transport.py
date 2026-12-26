"""AcpProcess — the ACP backend subprocess + its stdio, as a standalone transport.

The process lifecycle (spawn with sandbox wrap + the child environment + process-group
isolation, kill via ``killpg`` tree-sweep + escaped-child cleanup, PID/child-PID tracking,
stderr draining, liveness) and the raw stdio primitives (stdin ``write``, stdout
``readline``) used to live fused inside :class:`~personalclaw.acp.client.AcpClient` next
to its inline single-reader turn loop. Pulled out here so BOTH the one-session client and
the concurrent :class:`~personalclaw.acp.session.AcpConnection` drive the SAME process
machinery — no duplicate spawn/kill/track code — and so a
:class:`~personalclaw.acp.reader.FrameRouter`
can take ``readline`` as its line source directly.

Vendor-neutral: the caller supplies the launch argv; this layer knows nothing about any
specific ACP backend. Raises :class:`~personalclaw.acp.errors.AcpError` /
:class:`~personalclaw.acp.errors.AcpProcessDied` (the leaf error module) so it never has
to import the client.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import subprocess as subprocess_mod
import sys
import time
from collections import deque
from collections.abc import Iterable
from pathlib import Path

from personalclaw import process_facts
from personalclaw.acp.errors import AcpError, AcpProcessDied
from personalclaw.env import augmented_path, startup_path

logger = logging.getLogger(__name__)

#: How long an agent CLI's turn may work: its prompt's deadline, for the agent's own work. Time the
#: turn spends waiting on its owner's answer to one of its own asks is not counted, up to one owner
#: window in all (``session.WorkClock``). The one copy, which the one-session client and the
#: concurrent session both read: each used to say 7200 for itself.
PROMPT_WORK_SECS = 7200.0

_ACP_TRACE = os.environ.get("PERSONALCLAW_ACP_TRACE") == "1"


def _acp_trace(direction: str, text: str) -> None:
    if _ACP_TRACE:
        logger.info("ACP-TRACE %s %s", direction, text[:600])


# Subprocess stdout buffer — agents can send large JSON-RPC lines (tool outputs)
_STDOUT_BUFFER_LIMIT = 10 * 1024 * 1024  # 10MB


def _get_child_pids(parent_pid: int | None, _visited: set[int] | None = None) -> list[int]:
    """Return PIDs of all descendants recursively (best-effort).

    Uses a visited set to prevent infinite loops from PID cycles.
    On Linux, reads /proc/<pid>/task/*/children (kernel-provided, fast).
    Falls back to pgrep -P on other platforms.
    """
    if not parent_pid:
        return []
    if _visited is None:
        _visited = set()
    if parent_pid in _visited:
        return []
    _visited.add(parent_pid)

    direct = _direct_children(parent_pid)
    all_pids = []
    for cpid in direct:
        if cpid not in _visited:
            all_pids.append(cpid)
            all_pids.extend(_get_child_pids(cpid, _visited))
    return all_pids


def _direct_children(pid: int) -> list[int]:
    """Return direct child PIDs. Uses /proc on Linux, pgrep elsewhere."""
    if sys.platform == "linux":
        try:
            children: list[int] = []
            tasks_dir = Path(f"/proc/{pid}/task")
            if tasks_dir.is_dir():
                for tid in tasks_dir.iterdir():
                    cf = tid / "children"
                    if cf.exists():
                        children.extend(int(p) for p in cf.read_text().split() if p.strip())
            if children:
                return children
        except Exception:
            pass  # fall through to pgrep
    try:
        out = subprocess_mod.check_output(["pgrep", "-P", str(pid)], stderr=subprocess_mod.DEVNULL)
        return [int(p) for p in out.decode().split() if p.strip()]
    except Exception:
        return []


def _get_start_time(pid: int) -> int | None:
    """When *pid* started, in the kernel's own count (``process_facts``), or ``None`` when it is
    not running or that cannot be read.

    A pid the system later gives another program starts at another moment, so a start recorded
    with a pid tells that process from any later one. The count is the same in every process and
    on every start of the gateway, so a start recorded in a pid file compares with one read later.
    """
    found = process_facts.process(pid)
    return found.started if found is not None else None


def _tree_of(
    root_pid: int | None,
    root_start: int | None,
    pgid: int | None = None,
    members: Iterable[tuple[int, int]] = (),
) -> dict[int, int] | None:
    """``{pid: start}`` of every process below *root_pid* while it is still the process that
    started at *root_start*, and, given *pgid*, of every process in that group while it is still
    the group recorded: the root is still in it, or one of *members* (each ``(pid, started)``, seen
    in it earlier) still is. ``None`` when neither is shown, as when no start was recorded or a
    start cannot be read.

    One read of the process table gives each process's parent, group and start together, so each
    pid here was below the root, or in its group, when its start was read: a process the system
    gives one of these pids later starts at another moment, and a check against this start refuses
    it. A group's number is not given to another group while any of its members is left, so one
    recorded member still in it shows the number still names that group. Neither this process nor
    its own group is ever included.
    """
    proven: list[tuple[int, int]] = []
    if root_pid and root_start is not None:
        proven.append((root_pid, root_start))
    seen = list(members)
    grouped = pgid is not None and pgid > 1 and pgid != os.getpgrp()
    if not proven and not (grouped and seen):
        return None
    table = process_facts.processes()

    def still(pid: int, started: int) -> process_facts.Process | None:
        found = table.get(pid)
        return found if pid > 1 and found is not None and found.started == started else None

    def in_group(pid: int, started: int) -> bool:
        found = still(pid, started)
        return found is not None and found.pgid == pgid

    root = still(*proven[0]) if proven else None
    grouped = grouped and any(in_group(pid, started) for pid, started in [*proven, *seen])
    if root is None and not grouped:
        return None
    me = os.getpid()
    below: dict[int, int] = {}
    if root is not None:
        links = {pid: (p.ppid, "") for pid, p in table.items()}
        below = {
            pid: table[pid].started
            for pid in process_facts.descendants(root.pid, links)
            if pid != me
        }
    if grouped:
        for pid, p in table.items():
            if p.pgid == pgid and pid not in (root_pid, me) and pid not in below:
                below[pid] = p.started
    return below


def _is_our_child(pid: int, expected_start: int | None = None) -> bool:
    """Verify a PID still belongs to an agent / MCP-related process (deny-by-default).

    Uses an allowlist on executable basename — only kills processes whose
    binary matches known ACP agent / MCP runtime names. Returns False
    for anything else, including recycled PIDs. The allowlist covers
    common ACP agent CLIs (``claude``) and MCP server runtimes
    (``node``, ``npx``, ``python``, ``ruby``, ``uv``); deployments that
    ship their own ACP backend should extend the list as needed.
    """
    allowed_prefixes = (
        b"claude",
        b"node",
        b"npx",
        b"python",
        b"ruby",
    )
    allowed_exact = (b"uv",)
    try:
        if sys.platform == "linux":
            cmdline_path = Path(f"/proc/{pid}/cmdline")
            if not cmdline_path.exists():
                return False
            cmdline = cmdline_path.read_bytes()
            exe = cmdline.split(b"\x00", 1)[0].rsplit(b"/", 1)[-1]
        else:
            out = subprocess_mod.check_output(
                ["ps", "-o", "comm=", "-p", str(pid)], stderr=subprocess_mod.DEVNULL, timeout=2
            )
            exe = out.strip().rsplit(b"/", 1)[-1]
        # Match runtime prefixes, exact names, or any binary with "mcp" in the name
        if not (
            any(exe.startswith(tok) for tok in allowed_prefixes)
            or exe in allowed_exact
            or b"mcp" in exe
        ):
            return False
        # Start-time check: definitive PID recycling detection (always required)
        actual_start = _get_start_time(pid)
        if expected_start is None or actual_start is None:
            logger.debug("PID %d start time unavailable — denying (fail-closed)", pid)
            return False
        if actual_start != expected_start:
            logger.debug("PID %d start time mismatch (recycled)", pid)
            return False
        return True
    except Exception:
        return False


def _kill_escaped_children(
    child_pids: dict[int, int | None],
    *,
    pgid: int | None = None,
    root_pid: int | None = None,
    root_start: int | None = None,
) -> None:
    """SIGKILL descendants that survived killpg (different PGID). Kills leaf-first.

    Each process is signalled only while it is still the one recorded with it: *child_pids* maps
    each tracked pid to the start recorded when it was found. Besides those, what runs below
    *root_pid* is swept while *root_pid* is still the process that started at *root_start*, and
    what runs in group *pgid* while the root or a tracked process is still in it
    (:func:`_tree_of`, read before any of these signals): MCP servers that forked after the
    tracking snapshot. Once neither is shown, the pid and the group's number may name another
    program's, so nothing more is scanned.
    """
    live: dict[int, int] | None = None
    if root_pid or pgid:
        recorded = [(pid, started) for pid, started in child_pids.items() if started is not None]
        live = _tree_of(root_pid, root_start, pgid, recorded)
        if live is None:
            # A root that has exited, with nothing left in its group, is the usual end of a kill;
            # a root pid that runs another program now is a refusal worth a line in the log.
            reused = root_pid is not None and process_facts.process(root_pid) is not None
            logger.log(
                logging.INFO if reused else logging.DEBUG,
                "Did not scan below PID %s or in process group %s: neither is shown to be what "
                "this session started any more (another program may have that number now), so "
                "only the recorded processes were swept",
                root_pid,
                pgid,
            )

    # Phase 1: kill tracked PIDs that are still alive (original behavior)
    for cpid in reversed(list(child_pids.keys())):
        try:
            os.kill(cpid, 0)  # still alive?
            if not _is_our_child(cpid, expected_start=child_pids.get(cpid)):
                logger.debug("Skipping PID %d — not an ACP agent / MCP process (recycled?)", cpid)
                continue
            os.kill(cpid, signal.SIGKILL)
            logger.debug("Killed escaped child PID %d", cpid)
        except (ProcessLookupError, OSError):
            pass

    if live is None:
        return
    # Leaf-first: the scan lists a parent before what it started.
    for cpid in reversed(list(live)):
        if child_pids.get(cpid) == live[cpid]:
            continue  # swept above
        try:
            if not _is_our_child(cpid, expected_start=live[cpid]):
                logger.debug("Skipping live-scanned PID %d — not an ACP/MCP process", cpid)
                continue
            os.kill(cpid, signal.SIGKILL)
            logger.debug("Killed late-spawned descendant PID %d", cpid)
        except (ProcessLookupError, OSError):
            pass


class AcpProcess:
    """One ACP backend subprocess + its stdio pipes.

    Owns spawn/kill/PID-tree tracking/stderr drain/liveness and the raw stdin
    ``write`` + stdout ``readline`` primitives. The turn loop (client or session)
    layers on top; a FrameRouter can take :meth:`readline` as its line source.

    *keychain* lets the CLI's sandbox reach the macOS login keychain, for a CLI that keeps its
    sign-in there (``acp.dialect.ACPDialect.signs_in_through_the_keychain``). *state_folder* is
    the folder of the home its sandbox lets it keep its own state in
    (``acp.dialect.ACPDialect.keeps_its_state_in``)."""

    def __init__(
        self,
        *,
        command: list[str],
        work_dir: Path,
        sandbox_mode: str = "auto",
        extra_env: dict[str, str] | None = None,
        session_key: str | None = None,
        channel_id: str | None = None,
        ceiling_profile: str = "session_host",
        sandbox: str = "none",
        keychain: bool = False,
        state_folder: str = "",
    ) -> None:
        self._command = list(command) if command else []
        self._keychain = keychain
        self._state_folder = state_folder
        self._work_dir = Path(work_dir)
        self._sandbox_mode = sandbox_mode
        # Resource-ceiling profile. An ACP backend is a session HOST: it forks
        # many MCP stdio servers, so it needs NOFILE raised to the inherited hard limit
        # (a low cap causes EMFILE and breaks multi-MCP-server sessions) and NO OOM bias
        # (a trusted host must not be the preferred kill target). Hence session_host is
        # the default; NPROC/RSS still apply.
        self._ceiling_profile = ceiling_profile
        # Sandbox provider name. The provider composes the OS path sandbox
        # (``sandbox_mode``) + the resource ceilings (``ceiling_profile``) behind a single
        # ``wrap`` → ``exec`` seam. ``none`` is the default builtin; an installed sandbox app
        # supplies a stronger container/VM tier. A named tier that is not installed refuses the
        # spawn with the reason (``SandboxUnavailableError``): it never runs as ``none``.
        self._sandbox = sandbox or "none"
        self._extra_env = dict(extra_env) if extra_env else None
        self._session_key = session_key
        self._channel_id = channel_id

        self._process: asyncio.subprocess.Process | None = None
        self._pid: int | None = None
        self._pgid: int | None = None  # process-group id recorded at spawn
        self._start_time: int | None = None  # start time for PID-recycle detection
        self._child_pids: dict[int, int | None] = {}  # pid → start_time snapshot
        self._run_mark = ""  # the run marker the process and what it starts carry
        self._sandbox_handle: object | None = None
        self._stderr_lines: deque[str] = deque(maxlen=20)
        self._stderr_task: asyncio.Task | None = None  # type: ignore[type-arg]
        self._last_activity: float = time.monotonic()

    # ── identity ────────────────────────────────────────────────────────────────
    @property
    def process(self) -> asyncio.subprocess.Process | None:
        return self._process

    @property
    def pid(self) -> int | None:
        return self._pid

    @property
    def spool_launch(self) -> str:
        """The launch this process was started as, whose own folder of the security log's spool
        its sandbox lets it write (``sandbox.held_launch``), or ``""`` for none: the tool server
        the CLI starts is told it (``acp.mcp_servers.core_mcp_servers``), since a CLI is free to
        start it without the environment the launch gave the CLI."""
        from personalclaw.sandbox import held_launch

        handle = self._sandbox_handle
        return held_launch(list(getattr(handle, "argv", None) or [])) if handle is not None else ""

    # ── liveness ────────────────────────────────────────────────────────────────
    def is_alive(self) -> bool:
        return self._process is not None and self._process.returncode is None

    @property
    def exit_code(self) -> int | None:
        return self._process.returncode if self._process else None

    def is_responsive(self, stale_threshold: float = 600.0) -> bool:
        if not self.is_alive():
            return False
        return (time.monotonic() - self._last_activity) < stale_threshold

    def touch(self) -> None:
        """Refresh the activity timestamp without I/O (long MCP tools call this)."""
        self._last_activity = time.monotonic()

    @property
    def last_activity(self) -> float:
        return self._last_activity

    # ── stdio primitives ──────────────────────────────────────────────────────
    async def write(self, data: str) -> None:
        """Write a framed line to stdin (+drain), stamping activity. Raises
        AcpProcessDied on a broken pipe, AcpError if the process isn't running."""
        if not self._process or not self._process.stdin:
            raise AcpError("ACP process not running")
        _acp_trace(">>", data.strip())
        try:
            self._process.stdin.write(data.encode())
            await self._process.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise AcpProcessDied(f"ACP process pipe broken: {exc}") from exc
        self._last_activity = time.monotonic()

    async def readline(self) -> bytes:
        """Read one raw line from stdout (the FrameRouter/turn-loop line source).
        Returns ``b""`` on EOF. Raises AcpError if the process isn't running."""
        if not self._process or not self._process.stdout:
            raise AcpError("ACP process not running")
        return await self._process.stdout.readline()

    @property
    def program_name(self) -> str:
        """The launched program's file name, as errors and log lines name it."""
        return Path(self._command[0]).name if self._command else "acp-agent"

    async def wait_exit(self, grace: float) -> int | None:
        """The process's exit code once it has exited, giving one on its way out up to *grace*
        seconds to finish — or ``None`` while it still runs (a refusal it answered and lived on).
        Read before a teardown, whose kill would otherwise be reported as the exit."""
        proc = self._process
        if proc is None:
            return None
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=grace)
            except (asyncio.TimeoutError, TimeoutError):
                return None
        return proc.returncode

    def stderr_tail(self) -> str:
        """Redacted tail of recent stderr lines (for death diagnostics)."""
        if not self._stderr_lines:
            return ""
        from personalclaw.security import mask_child_output

        return mask_child_output("; ".join(self._stderr_lines), limit=None)

    # ── spawn / kill / teardown ─────────────────────────────────────────────────
    async def spawn(self) -> None:
        """Start the ACP agent subprocess with stdio pipes + process-group isolation."""
        self._work_dir.mkdir(parents=True, exist_ok=True)
        # PersonalClaw's tool server, which the CLI starts, runs in the CLI's sandbox, where on
        # Linux no folder can be added at the top of the home: the folders its tools write in are
        # made before the sandbox is applied.
        from personalclaw.mcp_core import make_its_folders

        make_its_folders()

        if not self._command:
            raise AcpError("AcpProcess requires a non-empty command argv to spawn an ACP agent")

        # Sandbox seam: resolve the configured provider (``none`` by default; a named tier
        # that is not installed refuses, it never becomes ``none``) and wrap the command. The
        # provider composes the OS path sandbox (``sandbox_mode``) here; the resource ceilings
        # (``ceiling_profile``) are applied post-exec in ``handle.exec``.
        from personalclaw import sandbox_writes
        from personalclaw.sandbox_providers import resolve_provider
        from personalclaw.sandbox_providers.base import SandboxSpec

        provider = resolve_provider(self._sandbox)
        with sandbox_writes.serving_tools():
            handle = provider.wrap(
                SandboxSpec(
                    mode=self._sandbox_mode,
                    profile=self._ceiling_profile,
                    keychain=self._keychain,
                    state_folder=self._state_folder,
                ),
                list(self._command),
            )
        self._sandbox_handle = handle
        argv = handle.argv

        # What the CLI runs with is built by NAME, never copied from the gateway
        # (`sandbox.build_child_env`, like every child that runs code PersonalClaw did not write).
        # The gateway holds every secret saved in PersonalClaw, and the shell that started it may
        # hold more — an API key, a session token — and an agent CLI keeps what it inherits: one
        # was measured copying its whole environment into a file in its state folder that anyone
        # on the machine could read. So it gets the child allowlist, the variables its app
        # declares (`extra_env`: a config folder, an engine path), the session it answers for,
        # and what the owner granted by name in `sandbox.env_passthrough`; one launched through
        # `npx` also gets npm's own settings. The credential floor holds even for a declared name.
        # A Node CLI keeps its compile cache in the home (`_installer.sandboxed_node_cli_env` in
        # the sandbox); what its app declares has the last word.
        from personalclaw._installer import node_cli_env, sandboxed_node_cli_env
        from personalclaw.acp.cli_resolve import is_npx_fallback
        from personalclaw.sandbox import build_child_env

        cache = sandboxed_node_cli_env() if argv != list(self._command) else node_cli_env()
        computed = {**cache, **(self._extra_env or {})}
        computed["PATH"] = augmented_path(computed.get("PATH") or startup_path() or "")
        for name, value in (
            ("PERSONALCLAW_SESSION_KEY", self._session_key),
            ("PERSONALCLAW_CHANNEL_ID", self._channel_id),
        ):
            if value:
                computed[name] = value
            else:
                computed.pop(name, None)
        # The CLI's own run marker (`run_processes`): what its commands start inherits it, so what
        # they leave running ends when this process is taken down (`teardown`), or with its loop.
        from personalclaw import run_processes

        self._run_mark = run_processes.mark(run_processes.agent_owner(self._session_key or ""))
        computed[run_processes.RUN_VARIABLE] = self._run_mark
        env = build_child_env(
            site="acp-agent",
            extra=computed,
            installer="npm" if is_npx_fallback(self._command) else "",
        )

        # Process group isolation: start_new_session=True (calls setsid, enables killpg)
        kwargs: dict = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": str(self._work_dir),
            "limit": _STDOUT_BUFFER_LIMIT,
            "start_new_session": True,
            "env": env,
        }

        # Ceiling delivery: the provider's handle prepends the post-exec shim for the
        # session_host profile. No preexec_fn — the limit is applied in the exec'd child, so this
        # spawn stays on posix_spawn and the event loop is never blocked on a fork.
        self._process = await handle.exec(**kwargs)
        self._pid = self._process.pid
        self._start_time = _get_start_time(self._pid)
        # Record process-group id at spawn for robust killpg (avoids ESRCH race
        # if the process dies between our kill decision and os.getpgid).
        try:
            self._pgid = os.getpgid(self._pid)
        except OSError:
            self._pgid = self._pid  # session-leader fallback: pgid == pid
        # Log the binary basename without leaking the full argv (may carry creds).
        binary_name = Path(argv[0]).name if argv else "acp-agent"
        logger.info("Spawned %s (PID %d)", binary_name, self._pid)
        # Track root PID + early descendant scan (agents fork MCP servers fast;
        # recording them here means kill() can clean up even if init fails).
        from personalclaw.session import _track_child_pids, _track_pid, _track_session_pid

        _track_pid(self._pid)
        _track_session_pid(self._pid)  # separate file for startup cleanup
        await asyncio.sleep(0.3)
        early_descendants = _get_child_pids(self._pid)
        if early_descendants:
            self._child_pids = {p: _get_start_time(p) for p in early_descendants}
            _track_child_pids(self._child_pids, parent_pid=self._pid or 0)
            logger.info("Early tracking %d descendants of PID %d", len(self._child_pids), self._pid)

        if self._process.stderr:
            self._stderr_task = asyncio.ensure_future(self._drain_stderr(self._process.stderr))

    async def _drain_stderr(self, stderr: asyncio.StreamReader) -> None:
        binary_name = self.program_name
        while True:
            line = await stderr.readline()
            if not line:
                break
            text = line.decode(errors="replace").strip()
            if text:
                self._stderr_lines.append(text)
                self._last_activity = time.monotonic()
                from personalclaw.security import mask_child_output

                logger.warning("%s stderr: %s", binary_name, mask_child_output(text, limit=None))

    async def snapshot_process_tree(self) -> None:
        """Discover + track the full process tree after MCP servers load.

        Merges with the early snapshot from spawn(); MCP servers (node, etc.) may
        not exist until after the session handshake."""
        descendants = _get_child_pids(self._pid)
        if not descendants:
            await asyncio.sleep(0.5)  # children may not have forked yet — retry once
            descendants = _get_child_pids(self._pid)

        for p in descendants:
            if p not in self._child_pids:
                self._child_pids[p] = _get_start_time(p)

        if self._child_pids:
            from personalclaw.session import _track_child_pids

            _track_child_pids(self._child_pids, parent_pid=self._pid or 0)
            logger.info("Tracked %d descendant PIDs for PID %d", len(self._child_pids), self._pid)

    async def kill(self, *, force: bool = False) -> None:
        """Kill the subprocess + its tree and wait for exit (killpg, then sweep
        escaped children). ``force`` skips the graceful SIGTERM."""
        if not self._process or self._process.returncode is not None:
            return
        pid = self._pid
        pgid = self._pgid
        # Close pipes first to unblock any pending reads/writes.
        for pipe in (self._process.stdin, self._process.stdout, self._process.stderr):
            if pipe:
                try:
                    pipe.close()  # type: ignore[union-attr]
                except Exception:
                    pass

        root_start = self._start_time
        # Snapshot child PIDs before killing — children in a different process
        # group survive killpg. Merge stored (from init, catches reparented PIDs)
        # with what runs below the process and in its group now, read while the
        # process is still the one started here (once it has exited, its pid and
        # its group's number may name another program's).
        merged: dict[int, int | None] = dict(self._child_pids)
        tracked = [(p, started) for p, started in merged.items() if started is not None]
        merged.update(_tree_of(pid, root_start, pgid, tracked) or {})

        if not force:
            self._signal_group(signal.SIGTERM, merged)
            try:
                await asyncio.wait_for(self._process.wait(), timeout=3.0)
                _kill_escaped_children(merged, pgid=pgid, root_pid=pid, root_start=root_start)
                return
            except asyncio.TimeoutError:
                pass
        # Force kill
        self._signal_group(signal.SIGKILL, merged)
        _kill_escaped_children(merged, pgid=pgid, root_pid=pid, root_start=root_start)
        try:
            await asyncio.wait_for(self._process.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            logger.warning("PID %s did not exit after force kill", pid)

    def _signal_group(self, sig: int, members: dict[int, int | None]) -> None:
        """Send *sig* to the process group recorded at spawn while it is still this process's.

        The group is still this process's while one process recorded with its start (the process
        itself, or one of *members*) still runs in it (``run_processes.group_still``). Otherwise
        the number may name another program's group, so only the process itself is signalled,
        through its own handle, which signals nothing once the process has been reaped. The
        gateway's own group is never signalled.
        """
        from personalclaw import run_processes

        pgid = self._pgid
        seen = [(pid, started) for pid, started in members.items() if started is not None]
        if self._pid and self._start_time is not None:
            seen.append((self._pid, self._start_time))
        if pgid and pgid != os.getpgrp() and run_processes.group_still(pgid, seen):
            try:
                os.killpg(pgid, sig)
                return
            except (ProcessLookupError, OSError):
                pass
        else:
            logger.info(
                "Process group %s is not shown to be PID %s's any more, so only the process "
                "itself was signalled",
                pgid,
                self._pid,
            )
        if self._process is None:
            return
        try:
            self._process.send_signal(sig)
        except (ProcessLookupError, OSError):
            pass

    def teardown(self) -> None:
        """Release process resources after it's dead: close pipes, unlink the
        sandbox temp profile, cancel the stderr task, untrack PIDs, null state, and end what its
        commands left running wherever it went (``run_processes``).
        (The turn/reader-state reset stays with the owning turn loop.)"""
        if self._run_mark:
            from personalclaw import run_processes

            run_processes.end_soon(self._run_mark)
            self._run_mark = ""
        if self._process:
            for pipe in (self._process.stdin, self._process.stdout, self._process.stderr):
                if pipe:
                    try:
                        pipe.close()  # type: ignore[union-attr]
                    except Exception:
                        pass
        # Clean up sandbox temp files (macOS seatbelt profile) via the provider handle.
        # Best-effort + idempotent; the handle owns whatever temp state its wrap created.
        if self._sandbox_handle is not None:
            try:
                self._sandbox_handle.cleanup()  # type: ignore[attr-defined]
            except Exception:
                logger.debug("sandbox handle cleanup failed", exc_info=True)
            self._sandbox_handle = None
        saved_pid = self._pid
        saved_child_pids = self._child_pids
        self._process = None
        self._pid = None
        self._stderr_lines.clear()
        if self._stderr_task and not self._stderr_task.done():
            self._stderr_task.cancel()
        self._stderr_task = None
        self._child_pids = {}
        # Untrack PIDs from the orphan-tracking files.
        if saved_child_pids:
            try:
                from personalclaw.session import _untrack_child_pids

                _untrack_child_pids(saved_child_pids)
            except Exception:
                pass
        if saved_pid is not None:
            try:
                from personalclaw.session import _untrack_pid

                _untrack_pid(saved_pid)
            except Exception:
                pass
            try:
                from personalclaw.session import _untrack_session_pid

                _untrack_session_pid(saved_pid)
            except Exception:
                pass
