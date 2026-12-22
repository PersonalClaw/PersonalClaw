"""App backend supervisor — launch/track an app's optional backend subprocess.

An app may declare a ``backend`` (``BackendConfig``: ``entryPoint`` / ``port`` /
``healthCheck`` / ``type``). When the app is enabled, the gateway launches that
entry point as an isolated **subprocess** bound to a localhost port, and the REST
layer reverse-proxies ``/apps/{name}/api/*`` to it. This is the isolation
model chosen over an in-process ASGI mount.

This module owns the process table: start (pick a free port, spawn, record),
stop (terminate + reap), and lookup (the proxy asks "where is app X's backend?").
It does **not** proxy — that's the handler. It does **not** run setup hooks —
that's the lifecycle. A backend is just a localhost process here; its egress is
still subject to the egress layer like any other.

Process model: ``type`` selects the launcher — ``python`` runs
``python <entryPoint>``, ``node`` runs ``node <entryPoint>``; empty auto-detects
from the entry-point suffix (``.py``→python, ``.js``/``.mjs``→node) — :func:`launcher_kind`.
The chosen port is passed via ``PORT`` env (the conventional contract) and recorded so the
proxy can reach it. The desktop app has no interpreter to start a Python backend with, so it
starts none (``python_children``).

Output: what a backend prints on stdout and stderr is relayed into the gateway's log, masked and
tagged with the app, and its last lines are kept with how it ended (``child_output``), which the
app's panel and the Doctor show for a backend that is not running.

Environment: a backend does **not** inherit the gateway's environment. It receives
``sandbox.build_child_env(site="app-backend")`` — the ``CHILD_ENV_BASE_NAMES``
allowlist plus whatever the operator declared in ``sandbox.env_passthrough`` — layered
with the four variables this module computes (``PORT``, ``PERSONALCLAW_APP_NAME``,
``PERSONALCLAW_APP_SECRET_FD``, and ``PERSONALCLAW_APP_DATA_DIR`` when the app holds the
``storage`` capability), plus a read-only ``PERSONALCLAW_APP_SHARED_DIR_<SHARER>``
for every app it holds a ``storageRead`` grant on. Its proxy secret is in none of them: it is
written to the backend's standard input once (``_hand_over``). See
``docs/architecture/app-platform.md``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from personalclaw.apps.manager import app_dir
from personalclaw.apps.manifest import AppManifest
from personalclaw.periodic_sweep import PeriodicSweep

if TYPE_CHECKING:
    from personalclaw.child_output import ChildOutput
    from personalclaw.sandbox_providers import SandboxHandle, SandboxSpec

logger = logging.getLogger(__name__)

_TERM_TIMEOUT = 5  # seconds to wait for graceful termination before kill
#: How often :meth:`BackendSupervisor.reap_orphans` looks again for the processes it stopped.
_REAP_POLL = 0.1
#: Set by a harness that must not have app backends spawned (or orphans reaped) underneath it —
#: the test suite. Honoured by every start the platform makes: a load's and the watchdog's.
SKIP_ENV = "PERSONALCLAW_SKIP_APP_BACKENDS"
#: What the app's panel says while its running backend refuses the requests PersonalClaw signs
#: (``BackendSupervisor.refusing``). It says what was seen, not why.
REFUSED_TEXT = (
    "The app's backend refused PersonalClaw's signed requests and may need an update or a restart."
)


def _sel_capability_grant(*, consumer: str, sharer: str) -> None:
    """Audit one active shared-storage read grant on the HMAC-chained SEL.

    Emitted at the moment the grant becomes REAL — when the sharer's data dir is
    mounted into a running consumer backend — mirroring how ``messaging._sel_message``
    audits at the point of enforcement. Never raises: an audit failure must not stop a
    backend from launching."""
    try:
        from datetime import datetime, timezone
        from uuid import uuid4

        from personalclaw.sel import SecurityEvent, sel

        sel().log(
            SecurityEvent(
                event_id=uuid4().hex[:16],
                timestamp=datetime.now(timezone.utc).isoformat(),
                event_type="capability_grant",
                caller_identity=f"app:{consumer}",
                agent="personalclaw",
                source="apps",
                operation="storage_shared_read",
                outcome="granted",
                resources=f"sharer={sharer}",
                error="",
            )
        )
    except Exception:  # audit must never break the backend launch
        logger.debug("capability_grant SEL emit failed for %s->%s", consumer, sharer, exc_info=True)


def shared_storage_env(consumer: str) -> dict[str, str]:
    """The read-only shared-storage env mounts a CONSUMER backend is granted.

    For every INSTALLED app the consumer holds a double-declared, deny-by-default
    ``storageRead`` grant on (``permissions.can_read_shared_storage`` — consumer names
    it AND the sharer declared ``storageShared``), map
    ``PERSONALCLAW_APP_SHARED_DIR_<SHARER>`` → that app's ``app_data_dir``. An app with
    no grant gets ``{}`` — NO mount. Read-only is the contract: the path points at the
    sharer's live data dir but the SDK hands the consumer a read-only handle
    (``sdk.util.shared_app_data_dir``) and writes stay broker-only. Emits one
    ``capability_grant`` SEL per active grant."""
    from personalclaw.apps.manager import app_data_dir, list_apps, shared_dir_env_name
    from personalclaw.apps.permissions import checker_for

    checker = checker_for(consumer)
    if checker is None or not checker.permissions.storageRead:
        return {}
    mounts: dict[str, str] = {}
    for entry in list_apps():
        sharer = entry.get("name", "")
        if not sharer or sharer == consumer:
            continue
        if not checker.can_read_shared_storage(sharer):
            continue
        mounts[shared_dir_env_name(sharer)] = str(app_data_dir(sharer))
        _sel_capability_grant(consumer=consumer, sharer=sharer)
    return mounts


def build_backend_sandbox_spec(
    *,
    workspace_dir: str,
    data_dir: object | None,
    env: dict[str, str],
    port: int,
    can_network: bool,
) -> "SandboxSpec":
    """Map an app's declared permissions to a :class:`SandboxSpec`. Pure — no I/O, no
    spawn — so the mapping is unit-testable without a running tier.

    * ``permissions.network`` → ``egress_tier``: a backend WITHOUT the network permission runs
      ``off`` (the tier isolates outbound where it can); WITH it, ``all``.
    * ``permissions.storage`` → ``allowed_write_paths``: the app's own data dir is the one host
      path it may write — and it is granted that dir ONLY when storage is permitted (the caller
      passes ``data_dir=None`` when it is not, mirroring the storage gate). Without storage the
      backend gets no writable host path beyond the workspace boundary.

    ``expose_ports`` carries the backend's port so the tier maps it to the host's loopback only
    (the gateway reaches the backend at ``127.0.0.1``). ``env`` becomes the container/guest
    environment verbatim — it is already the allowlisted, secret-filtered child env the launcher
    built. ``reads_stdin``: the tier passes the backend its standard input, which carries its
    proxy secret.
    """
    from personalclaw.sandbox import PROFILE_TOOL
    from personalclaw.sandbox_providers import SandboxSpec

    allowed_write_paths = (str(data_dir),) if data_dir is not None else ()
    return SandboxSpec(
        profile=PROFILE_TOOL,
        workspace_dir=str(workspace_dir),
        allowed_write_paths=allowed_write_paths,
        egress_tier="all" if can_network else "off",
        env=dict(env),
        expose_ports=(int(port),),
        reads_stdin=True,
    )


def _hand_over(proc: subprocess.Popen, secret: str) -> None:
    """Write *secret* to *proc*'s standard input and close it. A backend that has already gone
    gets nothing, and the pipe is closed all the same."""
    stdin = proc.stdin
    if stdin is None:
        return
    with contextlib.suppress(OSError), stdin:
        stdin.write(secret.encode("ascii") + b"\n")


@dataclass
class RunningBackend:
    name: str
    port: int
    pid: int
    health_check: str = "/health"
    proc: subprocess.Popen | None = field(default=None, repr=False)
    #: The sandbox tier's handle for this launch, when the app declared one. It owns the temp
    #: state the wrap made (the ``none`` tier's seatbelt profile or launcher script), which
    #: :meth:`release` removes once the process has exited.
    sandbox: SandboxHandle | None = field(default=None, repr=False)
    #: What it prints, relayed into the gateway's log, and how it ended (``child_output``).
    output: ChildOutput | None = field(default=None, repr=False)
    #: The proxy secret this launch was handed (``apps.app_secret``); held here only.
    secret: str = field(default="", repr=False)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def release(self) -> None:
        """Remove what the sandbox wrap left for this launch. Call it after the process exits."""
        handle, self.sandbox = self.sandbox, None
        if handle is not None:
            handle.cleanup()


class BackendSupervisor:
    """Owns the table of running app-backend subprocesses (one per app)."""

    def __init__(self) -> None:
        self._procs: dict[str, RunningBackend] = {}
        self._lock = threading.Lock()
        self._held: set[str] = set()
        #: Each app's latest backend run, kept after it ends so its panel can say why it is not
        #: running, until the backend is stopped on purpose.
        self._last_runs: dict[str, ChildOutput] = {}
        #: Each app's running backend that refused a request PersonalClaw signed (:meth:`refused`),
        #: until the next start or stop.
        self._refused: dict[str, RunningBackend] = {}

    # -- holds ------------------------------------------------------------
    def hold(self, name: str) -> None:
        """Keep *name*'s backend down until :meth:`unhold`: :meth:`start` starts nothing held.

        The app runtime holds an app from its unload to its next load. Without it the watchdog
        could start a backend in between — from the old files, still in place until the update
        swaps them (and ``start`` would then hand that process back to the load as the running
        one), or from the new files before the update's own hook has run.
        """
        with self._lock:
            self._held.add(name)

    def unhold(self, name: str) -> None:
        with self._lock:
            self._held.discard(name)

    # -- lookup -----------------------------------------------------------
    def get(self, name: str) -> RunningBackend | None:
        with self._lock:
            rb = self._procs.get(name)
            if rb and not rb.is_alive():
                # Process died — drop the stale entry so the proxy 502s honestly.
                self._procs.pop(name, None)
                rb.release()
                return None
            return rb

    def list_running(self) -> list[RunningBackend]:
        with self._lock:
            return [rb for rb in self._procs.values() if rb.is_alive()]

    def refused(self, name: str, rb: RunningBackend) -> bool:
        """Record that *rb*, the backend that answered, refused a request PersonalClaw signed
        (it answered 401). Recorded only while *rb* is still *name*'s running backend, read after
        the answer: a 401 from a backend that has exited or been replaced since is the ordinary
        not-running case. ``True`` when recorded."""
        with self._lock:
            if self._procs.get(name) is not rb or not rb.is_alive():
                return False
            first = self._refused.get(name) is not rb
            self._refused[name] = rb
        if first:
            logger.warning("app %s backend: refused a signed request (401)", name)
        return True

    def refusing(self, name: str) -> str:
        """:data:`REFUSED_TEXT` while *name*'s running backend is one that refused a signed
        request (:meth:`refused`), else ``""``."""
        with self._lock:
            rb = self._refused.get(name)
            live = rb is not None and self._procs.get(name) is rb and rb.is_alive()
        return REFUSED_TEXT if live else ""

    def last_exit(self, name: str) -> dict[str, Any] | None:
        """How *name*'s latest backend run ended and the last lines it printed, when it ended
        on its own (``ChildOutput.report``); ``None`` while one runs, or when none did."""
        with self._lock:
            if name in self._procs and self._procs[name].is_alive():
                return None
            run = self._last_runs.get(name)
        return run.report() if run is not None else None

    # -- lifecycle --------------------------------------------------------
    def start(self, manifest: AppManifest) -> RunningBackend | None:
        """Launch an app's backend subprocess if it declares one. Idempotent —
        returns the already-running backend if present. ``None`` if the app
        declares no backend entry point."""
        backend = manifest.backend
        if not backend.entryPoint:
            return None
        name = manifest.name
        with self._lock:
            if name in self._held:
                logger.debug("app %s backend: held while the app is unloaded", name)
                return None
            existing = self._procs.get(name)
            if existing and existing.is_alive():
                return existing
            if existing is not None:
                # It died since it started: what its wrap left goes before a new launch wraps again.
                self._procs.pop(name, None)
                existing.release()

            root = app_dir(name)
            entry = (root / backend.entryPoint).resolve()
            # Containment: the entry point must live inside the app dir.
            if not str(entry).startswith(str(root.resolve())) or not entry.is_file():
                logger.warning(
                    "app %s backend entryPoint missing/escapes app dir: %s",
                    name,
                    backend.entryPoint,
                )
                return None
            from personalclaw import python_children

            if launcher_kind(backend.type, entry) == "python" and not python_children.available():
                # The desktop app has no interpreter to start it with, so nothing is started. Its
                # install and enable are refused, startup holds an installed one (so the watchdog
                # does not come back here), and the Apps page says the same sentence.
                logger.warning(
                    "app %s backend not started: %s", name, python_children.app_refusal(manifest)
                )
                return None

            port = self._resolve_port(backend.port)
            app_packages = bool(manifest.dependencies.pythonDependencies)
            cmd = self._launch_cmd(backend.type, entry, app_packages=app_packages)
            if cmd is None:
                logger.warning(
                    "app %s backend: cannot determine launcher for %s", name, backend.entryPoint
                )
                return None

            # The app's isolated, update-surviving storage dir is a stable
            # contract handed to the backend via env (so it never guesses a path
            # relative to __file__). Created up front so the first write works.
            # Gated by the app's declared ``storage`` permission — a backend without
            # it never receives the DATA_DIR, so it has no sanctioned place to
            # persist (the capability grants the path).
            from personalclaw.apps.manager import app_data_dir
            from personalclaw.apps.permissions import checker_for

            checker = checker_for(name)
            storage_ok = checker is not None and checker.can_use_storage()
            data_dir = app_data_dir(name) if storage_ok else None

            # Mint the per-app proxy secret for THIS launch and write it to the backend's stdin:
            # a new one each start, so it lasts as long as the backend it protects. Fail-closed:
            # a backend that cannot obtain a verifiable secret does NOT start — an unprotected
            # backend (no inbound signature check) is worse than a missing one. The value is
            # held in memory only and never logged (see apps/app_secret.py).
            from personalclaw.apps.app_secret import mint_app_secret
            from personalclaw.proxy_signature import SECRET_FD_ENV
            from personalclaw.sdk.security import APP_SECRET_ENV

            proxy_secret = mint_app_secret(name)
            if not proxy_secret:
                logger.warning(
                    "app %s backend: proxy secret unavailable; refusing to start unprotected",
                    name,
                )
                return None

            # The child env is an ALLOWLIST, not a copy of the gateway's.
            # App backends are the LEAST trusted children in the tree — third-party code,
            # scanned at install, running for as long as the app is enabled — and
            # `dict(os.environ)` handed them every variable the gateway had grown to carry,
            # including the `.env` credentials `config/loader.py` seeds into `os.environ` so
            # "trusted children" inherit them. The variables below (PORT, APP_NAME, the
            # secret's descriptor, the app's own DATA_DIR when held, plus any shared-storage
            # read-only PERSONALCLAW_APP_SHARED_DIR_<SHARER> mounts) are the ones this
            # site COMPUTES; everything else arrives only if it is in
            # `CHILD_ENV_BASE_NAMES` or the operator declared it by name in
            # `sandbox.env_passthrough`. Withheld names are logged under the `app-backend`
            # site so an app author can diagnose a variable that stopped arriving.
            from personalclaw._installer import node_cli_env
            from personalclaw.sandbox import PROFILE_TOOL, build_child_env, spawn_shim_argv

            extra = {
                # A backend run through Node keeps its compile cache in the home, not the temp
                # folder.
                **node_cli_env(),
                "PORT": str(port),
                "PERSONALCLAW_APP_NAME": name,
                SECRET_FD_ENV: "0",
            }
            if data_dir is not None:
                extra["PERSONALCLAW_APP_DATA_DIR"] = str(data_dir)
            # Mount each app this consumer holds a read-only storageRead grant
            # on as PERSONALCLAW_APP_SHARED_DIR_<SHARER>. Double-declared + deny-by-default
            # (apps/permissions.can_read_shared_storage); an undeclared pair yields no key.
            # Read-only is the contract — the SDK hands the consumer a read-only handle
            # (sdk.util.shared_app_data_dir) and writes stay broker-only.
            extra.update(shared_storage_env(name))
            if app_packages:
                from personalclaw.apps import app_python

                extra.update(app_python.child_env())
            env = build_child_env(site="app-backend", extra=extra)
            env.pop(APP_SECRET_ENV, None)
            if data_dir is None:
                # Storage not declared → don't hand the backend a data dir. The allowlist
                # cannot inherit this name (it is not in the base), but an operator CAN
                # declare it in `sandbox.env_passthrough`, which would otherwise re-open the
                # storage gate for every backend at once. The gate is enforced here, at
                # the point where the name would become a variable.
                env.pop("PERSONALCLAW_APP_DATA_DIR", None)
            # Resource ceiling: an app backend is agent-influenced (third-party
            # code, scanned at install). Wrap its argv with the post-exec ceiling shim for
            # the ``tool`` profile. This runs synchronously off the watchdog daemon thread,
            # so it uses argv-prepend (spawn_shim_argv) rather than preexec_fn — a
            # preexec_fn here would fork the whole gateway from a non-loop thread while the
            # loop holds locks. The shim sets the
            # limit AFTER exec in the single-threaded child, so no fork-time lock hazard.
            # A backend that declares a sandbox tier launches THROUGH that
            # provider — the app's declared permissions mapped to the tier's confinement policy
            # (build_backend_sandbox_spec: network → egress_tier, storage → allowed_write_paths).
            # A NAMED tier that is unregistered or unavailable refuses to launch rather than
            # falling back to an unconfined host process: a container/VM
            # backend that silently ran on the host would defeat the isolation it asked for. The
            # ceiling shim still wraps the resulting (client) argv exactly as the host path does.
            inner_cmd = list(cmd)
            handle: SandboxHandle | None = None
            sandbox_name = (backend.sandbox or "").strip()
            if sandbox_name:
                from personalclaw.sandbox_providers import (
                    SandboxUnavailableError,
                    get_provider,
                )

                provider = get_provider(sandbox_name)
                if provider is None:
                    logger.warning(
                        "app %s backend: sandbox %r is not registered (install/enable the tier "
                        "app); refusing to launch unconfined on the host",
                        name,
                        sandbox_name,
                    )
                    return None
                spec = build_backend_sandbox_spec(
                    workspace_dir=str(root),
                    data_dir=data_dir,
                    env=env,
                    port=port,
                    can_network=checker is not None and checker.can_use_network(),
                )
                try:
                    handle = provider.wrap(spec, inner_cmd)
                except SandboxUnavailableError as exc:
                    logger.warning(
                        "app %s backend: sandbox %r unavailable (%s); refusing host downgrade",
                        name,
                        sandbox_name,
                        exc,
                    )
                    return None
                inner_cmd = handle.argv
            launch_cmd = spawn_shim_argv(inner_cmd, PROFILE_TOOL)
            try:
                # Both streams are piped and relayed into the gateway's log, masked, with the
                # last lines kept for the app's panel: what a backend prints is the only account
                # of why it stopped.
                proc = subprocess.Popen(  # noqa: S603 — vetted app backend, scanned at install
                    launch_cmd,
                    cwd=str(root),
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            except OSError as exc:
                logger.warning("app %s backend failed to launch: %s", name, exc)
                if handle is not None:
                    handle.cleanup()
                return None
            _hand_over(proc, proxy_secret)
            from personalclaw.child_output import ChildOutput, relay

            output = ChildOutput(
                app=name,
                process="backend",
                pid=proc.pid,
                env={**env, APP_SECRET_ENV: proxy_secret},
            )
            relay(proc, output)
            rb = RunningBackend(
                name=name,
                port=port,
                pid=proc.pid,
                health_check=backend.healthCheck,
                proc=proc,
                sandbox=handle,
                output=output,
                secret=proxy_secret,
            )
            self._procs[name] = rb
            self._last_runs[name] = output
            self._refused.pop(name, None)
            logger.info("app %s backend started: pid=%s port=%s", name, proc.pid, port)
            return rb

    def stop(self, name: str) -> bool:
        """Terminate an app's backend subprocess (graceful, then kill). Returns
        True if a process was stopped. A backend stopped on purpose leaves no last run to
        report."""
        with self._lock:
            rb = self._procs.pop(name, None)
            self._last_runs.pop(name, None)
            self._refused.pop(name, None)
        if rb is None:
            return False
        if rb.output is not None and rb.is_alive():
            rb.output.stopping()
        try:
            return self._terminate(name, rb.proc)
        finally:
            rb.release()

    @staticmethod
    def _terminate(name: str, proc: subprocess.Popen | None) -> bool:
        if proc is None or proc.poll() is not None:
            return False
        try:
            proc.terminate()
            try:
                proc.wait(timeout=_TERM_TIMEOUT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=_TERM_TIMEOUT)
        except OSError:
            logger.debug("app %s backend stop: process already gone", name)
        logger.info("app %s backend stopped", name)
        return True

    def stop_all(self) -> None:
        """Stop every backend. One whose stop raises must not leave the others running."""
        for name in list(self._procs.keys()):
            try:
                self.stop(name)
            except Exception:  # noqa: BLE001 — the next backend still has to stop
                logger.warning("app %s backend: stop failed", name, exc_info=True)

    # -- boot-time orphan reaping -----------------------------------------
    # App backends are subprocesses on auto-ports, so a FRESH gateway (empty
    # in-memory table) can't reclaim a prior gateway's backends by port. If the
    # prior gateway died without a graceful shutdown (crash, `kill -9`, or the
    # double-signal force-exit path) it orphaned its backends (reparented to
    # init). Repeated hard-kills pile up MANY orphans per app. The reliable,
    # self-healing signal is the OS process table itself: on boot, scan for every
    # live process whose command line runs THIS app's exact entry path and reap
    # them all. Path-identity (not a recorded PID number) means no recycled-PID
    # risk and no dependence on a PID file surviving a hard kill.
    def reap_orphans(self, name: str, entry: Path) -> int:
        """Kill every TRULY ORPHANED process running ``entry`` for app ``name``.

        Only processes re-parented to init/launchd (PPID 1) are reaped — a
        process whose parent is still alive belongs to a live supervisor
        (this gateway, another gateway instance, or a test run) and must not
        be killed out from under it. Returns the count reaped. Best-effort.

        Returns only once each one has exited, or has been killed after :data:`_TERM_TIMEOUT`
        seconds, so the start that follows never runs beside it: a backend still holding a fixed
        port would answer in the new one's place. Each process is known by its start time as well
        as its pid, read before the first signal in the one ``ps`` call that also rechecks its
        parent and its command line (:meth:`_record`); one whose record can't be read, or no longer
        shows parent 1 and the entry path, is left alone, and no signal reaches a pid that has since
        become another process."""
        needle = str(entry)
        owned = {rb.pid for rb in self._procs.values()}
        signalled: dict[int, str] = {}
        for pid, ppid in self._pids_running(entry):
            if pid in owned or pid <= 1 or ppid != 1:
                continue
            record = self._record(pid)
            if record is None or record[0] != 1 or needle not in record[2]:
                continue
            started = record[1]
            try:
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                continue
            signalled[pid] = started
            logger.info("app %s backend: reaped orphaned process pid=%s from prior run", name, pid)
        self._wait_reaped(name, signalled)
        return len(signalled)

    def _wait_reaped(self, name: str, signalled: dict[int, str]) -> None:
        """Wait up to :data:`_TERM_TIMEOUT` seconds for each process :meth:`reap_orphans` sent
        SIGTERM, then send SIGKILL to each one that is still the same process (same start time)."""
        left = dict(signalled)
        deadline = time.monotonic() + _TERM_TIMEOUT
        while left and time.monotonic() < deadline:
            time.sleep(_REAP_POLL)
            left = {pid: s for pid, s in left.items() if self._started(pid) == s}
        for pid, started in left.items():
            if self._started(pid) != started:
                continue
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                continue
            logger.warning("app %s backend: orphan pid=%s outlived SIGTERM; killed it", name, pid)

    @staticmethod
    def _record(pid: int) -> tuple[int, str, str] | None:
        """*pid*'s parent pid, start time and command line, from one ``ps`` call so all three
        describe the same process; ``None`` when it has exited (a zombie counts) or can't be
        read. The start time is in :meth:`_started`'s form, so the two compare. ``LC_ALL=C``
        keeps ``lstart`` at its five fields, and ``-ww`` keeps the command line whole, as
        :meth:`_pids_running` explains."""
        try:
            with os.popen(  # noqa: S605 — the only argument is an int
                f"LC_ALL=C ps -ww -o ppid=,stat=,lstart=,command= -p {int(pid)} 2>/dev/null"
            ) as ps:
                out = ps.read().strip()
        except Exception:  # noqa: BLE001 — never let the probe break the caller
            return None
        fields = out.split(None, 7)
        if len(fields) != 8 or fields[1].startswith("Z"):
            return None
        try:
            ppid = int(fields[0])
        except ValueError:
            return None
        return ppid, " ".join(fields[2:7]), fields[7]

    @staticmethod
    def _started(pid: int) -> str:
        """*pid*'s start time as ``ps`` prints it in the C locale, one space between fields;
        ``""`` when it has exited (a zombie counts: it holds no port and runs nothing) or can't
        be read. A pid and its start time name one process. The real ``ps`` is read directly,
        as :meth:`_pids_running` does."""
        try:
            with os.popen(  # noqa: S605 — the only argument is an int
                f"LC_ALL=C ps -o stat=,lstart= -p {int(pid)} 2>/dev/null"
            ) as ps:
                out = ps.read().strip()
        except Exception:  # noqa: BLE001 — never let the probe break the caller
            return ""
        parts = out.split(None, 1)
        if len(parts) != 2 or parts[0].startswith("Z"):
            return ""
        return " ".join(parts[1].split())

    @staticmethod
    def _pids_running(entry: Path) -> list[tuple[int, int]]:
        """(pid, ppid) pairs whose full command line contains ``entry`` (the
        app's resolved backend entry path). Uses the real ``ps`` directly so a
        test that monkeypatches subprocess.Popen for the spawn path can't
        entangle this read-only lookup. Any failure → empty (conservative —
        reap nothing).

        ``-ww`` disables the command-column truncation Linux ``ps`` applies when
        stdout is not a TTY (it clips ``command=`` to ~screen width, defaulting to
        80 cols). Without it, a backend under a long path (a CI temp dir, a deep
        home) has its entry path clipped off, ``needle`` never matches, and no
        orphan is ever found/reaped. ``-ww`` is a harmless no-op on macOS ``ps``."""
        needle = str(entry)
        pids: list[tuple[int, int]] = []
        try:
            # Closing the pipe waits for ``ps``, so no child outlives the lookup.
            with os.popen(  # noqa: S605 — static command
                "ps -Awwo pid=,ppid=,command= 2>/dev/null"
            ) as ps:
                out = ps.read()
        except Exception:  # noqa: BLE001 — never let the probe break the caller
            return pids
        for line in out.splitlines():
            line = line.strip()
            if needle not in line:
                continue
            parts = line.split(None, 2)
            try:
                pids.append((int(parts[0]), int(parts[1])))
            except (ValueError, IndexError):
                continue
        return pids

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _resolve_port(declared: str) -> int:
        if declared and declared != "auto":
            try:
                return int(declared)
            except ValueError:
                logger.debug("invalid declared port %r; falling back to auto", declared)
        # auto: ask the OS for a free ephemeral port.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    @staticmethod
    def _launch_cmd(
        backend_type: str, entry: Path, *, app_packages: bool = False
    ) -> list[str] | None:
        """The child's argv. ``app_packages`` — the app declares ``pythonDependencies`` — starts a
        Python child through ``app_python.child_argv``, which loads ``<home>/app-python`` AFTER
        the interpreter's own packages; ``PYTHONPATH`` would put them first, ahead of the
        resource-ceiling shim these children are started through."""
        kind = launcher_kind(backend_type, entry)
        if kind == "python":
            if app_packages:
                from personalclaw.apps import app_python

                return app_python.child_argv(entry)
            return [sys.executable, str(entry)]
        if kind == "node":
            return ["node", str(entry)]
        return None


def launcher_kind(backend_type: str, entry: str | Path) -> str:
    """What runs an app's backend or worker *entry*: ``"python"``, ``"node"``, or ``""`` when
    nothing does. ``type`` names it (``asgi`` is Python's); left empty, the entry's suffix does."""
    kind = backend_type.strip().lower()
    if kind in ("python", "asgi"):
        return "python"
    if kind == "node":
        return "node"
    if kind:
        return ""
    suffix = Path(entry).suffix.lower()
    if suffix == ".py":
        return "python"
    if suffix in (".js", ".mjs", ".cjs"):
        return "node"
    return ""


_supervisor: BackendSupervisor | None = None


def get_backend_supervisor() -> BackendSupervisor:
    """Process-wide singleton backend supervisor."""
    global _supervisor
    if _supervisor is None:
        _supervisor = BackendSupervisor()
    return _supervisor


def start_app_backend(manifest: AppManifest) -> RunningBackend | None:
    """Start *manifest*'s backend now, if it declares one. The app runtime's load calls this.

    A process a previous gateway left running from the same entry point — a crash, a ``kill -9``,
    the double-signal force exit — is reaped first, or every hard exit would leave one more
    backend per app running beside the new one. It honours :data:`SKIP_ENV`, as the watchdog
    does, so a harness that must not have app backends spawned underneath it gets none from here
    either. ``None`` when nothing was started.
    """
    if not manifest.backend.entryPoint or os.environ.get(SKIP_ENV):
        return None
    supervisor = get_backend_supervisor()
    supervisor.reap_orphans(
        manifest.name, (app_dir(manifest.name) / manifest.backend.entryPoint).resolve()
    )
    return supervisor.start(manifest)


# ---------------------------------------------------------------------------
# Watchdog — periodic health check that relaunches crashed backends
# ---------------------------------------------------------------------------

_WATCHDOG_INTERVAL = 30  # seconds between sweeps

# The sweep is looked up per pass (not bound here), so it is always the module's current one.
_WATCHDOG = PeriodicSweep("app-backend-watchdog", _WATCHDOG_INTERVAL, lambda: _check_and_revive())


def start_backend_watchdog() -> threading.Thread:
    """Start the daemon sweep that relaunches crashed backends every 30s — or return the one
    already running, since two would race to revive the same backend.

    Ended by :func:`stop_backend_watchdog`, which the gateway's cleanup calls: a watchdog that
    outlives its gateway revives, 30s later, every backend the shutdown just terminated.
    """
    return _WATCHDOG.start()


def stop_backend_watchdog() -> None:
    """Stop the sweep :func:`start_backend_watchdog` started. Idempotent."""
    _WATCHDOG.stop()


def _check_and_revive() -> None:
    """One watchdog sweep: for each enabled app with a backend, ensure the
    process is alive. If it died, relaunch it."""
    if os.environ.get(SKIP_ENV):
        return

    from personalclaw.apps.manager import list_apps
    from personalclaw.apps.manifest import AppManifest

    sup = get_backend_supervisor()
    for app_info in list_apps():
        if not app_info.get("enabled", False):
            continue
        manifest_data = app_info.get("manifest", {})
        if not manifest_data.get("backend", {}).get("entryPoint"):
            continue
        name = app_info.get("name", "")
        rb = sup.get(name)
        if rb is not None:
            continue  # alive and tracked — nothing to do
        # Backend is dead or not tracked — relaunch
        try:
            manifest = AppManifest.from_dict(manifest_data)
            launched = sup.start(manifest)
            if launched is not None:
                logger.info(
                    "watchdog: revived app %s backend (pid=%s port=%s)",
                    name,
                    launched.pid,
                    launched.port,
                )
        except Exception:
            logger.debug("watchdog: failed to revive %s", name, exc_info=True)
