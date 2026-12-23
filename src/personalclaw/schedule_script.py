"""Zero-token Schedule execution modes — Python ``script`` and shell ``command``.

These are LLM-free execution strategies of the Schedule entity: a job may run a
Python callable (``script``) or a shell string (``command``) deterministically
in the shared sandbox (``sandbox.wrap_argv``) at zero token cost — no model
invocation, no ACP turn.

Script authors get a small control-flow API via exceptions — ``Skip`` (do
nothing this tick), ``Done(msg)`` (deliver and remove the job), ``Report(msg)``
(deliver and keep the job) — and a ``ScriptContext`` with ``.notify(...)`` and
``.call_tool(...)``. Crucially, ``call_tool`` routes through PersonalClaw's
**Tool entity** (the ``POST /api/tools/invoke`` gateway route → the tool
provider registry), NOT a bespoke MCP client — so a script gets the same
MCP+native tool surface the agent has.

Layering: the parent process (gateway) calls :func:`run_script_sandboxed`, which writes a
launcher and runs it through ``wrap_argv`` (the OS path sandbox) under the ``tool``
resource ceiling (``spawn_shim_argv``) with an allowlisted child environment
(``build_child_env``). The launcher (its source is :data:`_LAUNCHER_SRC`) runs *inside*
the sandbox: it defines the author API, execs the user script, and emits a JSON
status line. The gateway internal secret is handed to the launcher via an
unlinked temp file (never an env var the user script can read).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
from pathlib import Path

from personalclaw import gateway_base, home_gateway, run_processes
from personalclaw.config import loader as config_loader
from personalclaw.hooks import validate_file_path
from personalclaw.mcp_core import InternalSecretUnavailable, _internal_secret
from personalclaw.sandbox import (
    PROFILE_TOOL,
    build_child_env,
    carrying,
    no_network_note,
    open_file_limit_words,
    remove_wrap,
    spawn_shim_argv,
    wrap_argv,
    wrap_refusal,
)


def config_dir() -> Path:
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()


logger = logging.getLogger(__name__)

_DEFAULT_SCRIPT_TIMEOUT = 30


def _crons_dir() -> Path:
    """The directory script jobs must live under (``~/.personalclaw/crons/``)."""
    return config_dir() / "crons"


# ── Author-facing control-flow exceptions (re-exported into the launcher) ──


class Skip(Exception):
    """Raise to do nothing this tick (silent — no delivery, job retained)."""


class Done(Exception):
    """Raise to deliver ``message`` and remove the job (one-shot complete)."""

    def __init__(self, message: str = "") -> None:
        super().__init__(message)
        self.message = message


class Report(Exception):
    """Raise to deliver ``message`` and keep the job scheduled."""

    def __init__(self, message: str = "") -> None:
        super().__init__(message)
        self.message = message


# ── resolve_script_path ───────────────────────────────────────────────


def resolve_script_path(spec: str) -> tuple[Path, str]:
    """Validate a ``file.py:func`` script spec and return ``(abs_path, func)``.

    Enforces: ``:func`` present and a valid identifier; ``.py`` file; the path
    is non-sensitive (``validate_file_path``); and the file resolves **under**
    ``~/.personalclaw/crons/`` (no escape). Raises ``ValueError`` otherwise.
    """
    if ":" not in spec:
        raise ValueError("script must be 'path/to/file.py:function'")
    raw_path, _, func = spec.rpartition(":")
    if not raw_path or not func.isidentifier():
        raise ValueError("invalid script spec — expected 'file.py:function'")
    if not raw_path.endswith(".py"):
        raise ValueError("script file must be a .py file")
    validated = validate_file_path(raw_path)
    if validated is None:
        raise ValueError("script path is not allowed (sensitive or invalid)")
    resolved = Path(validated).resolve()
    crons = _crons_dir().resolve()
    if not (resolved == crons or crons in resolved.parents):
        raise ValueError(f"script must live under {crons}")
    if not resolved.is_file():
        raise ValueError(f"script file not found: {resolved}")
    return resolved, func


# ── The in-sandbox launcher ────────────────────────────────────────────
# Runs as a standalone subprocess inside wrap_argv. Reads its config from a
# JSON temp file (path in argv[1]); that file also carries the internal secret,
# and is unlinked by the launcher immediately after read so the user script
# can never re-read it. Emits exactly one JSON status line on stdout prefixed
# with the sentinel so the parent can find it amid any user prints.

_RESULT_SENTINEL = "__PC_SCRIPT_RESULT__"

_LAUNCHER_SRC = r'''
import hashlib
import hmac
import importlib.util
import json
import os
import secrets
import sys
import urllib.error
import urllib.request

_SENTINEL = "__PC_SCRIPT_RESULT__"

def _load_config():
    with open(sys.argv[1], "r", encoding="utf-8") as fh:
        cfg = json.load(fh)
    # Unlink the config file immediately — it carries the internal secret.
    try:
        os.unlink(sys.argv[1])
    except OSError:
        pass
    return cfg

_CFG = _load_config()
_SECRET = _CFG.get("secret", "")
_SECRET_UNAVAILABLE = _CFG.get("secret_unavailable", "")
_PORT = _CFG.get("port", 0)
_SESSION_KEY = _CFG.get("session_key", "")
_HOME_ID = _CFG.get("home_id", "")


class Skip(Exception):
    pass

class Done(Exception):
    def __init__(self, message=""):
        super().__init__(message); self.message = message

class Report(Exception):
    def __init__(self, message=""):
        super().__init__(message); self.message = message


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# The gateway is on this machine: its credential goes to it alone, never through a proxy named in
# the environment and never on to wherever a redirect points.
_LOOPBACK = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())

def _proved():
    # A script can outlive the gateway that started it (a restart while it runs), and the port may
    # then be another home's gateway or a program that is not one. So before each call back the
    # port is asked whose it is, with a read that carries a fresh nonce and no credential, and the
    # gateway proves it holds this home's internal secret: "internal_proof", HMAC-SHA256 under it,
    # over the internal context, the nonce, and the address and port it was asked at. "proof" is
    # never read. It was asked at 127.0.0.1: a proof made anywhere else is not this one.
    nonce = secrets.token_hex(16)
    req = urllib.request.Request("http://127.0.0.1:%d/api/healthz?nonce=%s" % (_PORT, nonce))
    try:
        with _LOOPBACK.open(req, timeout=10) as resp:
            said = json.loads(resp.read(65536).decode("utf-8", "replace"))
    except Exception:
        return False
    if not (_HOME_ID and _SECRET and isinstance(said, dict) and said.get("home_id") == _HOME_ID):
        return False
    context = "personalclaw-gateway-internal-proof"
    message = ("%s\n%s\n127.0.0.1\n%d" % (context, nonce, _PORT)).encode("utf-8")
    expected = hmac.new(_SECRET.encode("utf-8"), message, hashlib.sha256).hexdigest()
    proof = said.get("internal_proof")
    return isinstance(proof, str) and hmac.compare_digest(proof.encode(), expected.encode())


def _post(path, payload):
    if _SECRET_UNAVAILABLE:
        # The gateway had no credential to hand over, so the call would be refused. It is not
        # sent, and the refusal says why, in the shape the gateway's own refusals take.
        return {"ok": False, "status": 0,
                "error": {"code": "internal_secret_unavailable", "message": _SECRET_UNAVAILABLE}}
    if not _proved():
        return {"ok": False, "status": 0,
                "error": {"code": "not_this_homes_gateway",
                          "message": "Port %d is not answered by this home's gateway, or by one "
                                     "that proves it holds this home's secret (a gateway from an "
                                     "older PersonalClaw: restart it), so the call was not "
                                     "sent." % _PORT}}
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        "http://127.0.0.1:%d%s" % (_PORT, path),
        data=data, method="POST",
        headers={"Content-Type": "application/json",
                 "X-Internal-Secret": _SECRET,
                 "X-Session-Key": _SESSION_KEY},
    )
    try:
        with _LOOPBACK.open(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # A REFUSAL IS DATA, NOT A CRASH. urlopen raises on every 4xx/5xx and throws the
        # body away, so the reason the route sent (risk_confirmation_required,
        # tool_disabled, unknown tool provider) never reached the script author and the
        # documented `if not r["ok"]` guard could not run -- the call raised first (#3407).
        # Read the body back and return it, so every refusal is a dict a script branches on.
        raw = exc.read().decode("utf-8", "replace")
        try:
            body = json.loads(raw)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            body = {"error": {"code": "http_%d" % exc.code,
                              "message": raw[:2000] or str(exc.reason)}}
        body.setdefault("ok", False)
        body.setdefault("status", exc.code)
        return body


class ScriptContext:
    """Passed to the user's run(ctx). message = the job's message field."""
    def __init__(self, message):
        self.message = message

    def notify(self, text, **kwargs):
        """Deliver a message to the cron's channel/dashboard."""
        body = {"text": text}
        body.update(kwargs)
        return _post("/api/send-message", body)

    def call_tool(self, tool, arguments=None, provider="", confirm_risk=""):
        """Invoke a tool through PersonalClaw's Tool entity. Returns the result dict.

        ALWAYS a dict, refusals included: a 4xx answer is parsed and returned with
        ok=False and the route's reason intact, never raised. So the guard below is
        the whole contract, and it runs on every outcome:

            r = ctx.call_tool("memory_forget", {"query": "stale note"})
            if not r["ok"]:
                raise Report("tool refused: " + r["error"]["code"])

        A call whose EFFECTIVE risk resolves as destructive, or a shell command PersonalClaw
        could not check, is refused with 403 risk_confirmation_required unless it names the
        tier (#506) — which reaches that guard as r["error"]["code"] ==
        "risk_confirmation_required". Pass confirm_risk="destructive" to run one deliberately:

            ctx.call_tool("bash", {"command": "rm -rf /tmp/cache"},
                          confirm_risk="destructive")

        Reads are unaffected — a read-only shell command resolves SAFE, so
        ctx.call_tool("bash", {"command": "ls"}) needs nothing. The keyword is the
        acknowledgement made legible at the call site: an unattended script that deletes
        things says so where an auditor reads it, and a script that never thought about it
        fails closed instead of deleting.
        """
        body = {"tool": tool, "arguments": arguments or {}, "provider": provider}
        if confirm_risk:
            body["confirm_risk"] = confirm_risk
        return _post("/api/tools/invoke", body)


def _emit(d):
    sys.stdout.write("\n" + _SENTINEL + json.dumps(d) + "\n")
    sys.stdout.flush()


def _install_author_api():
    """Make Skip/Done/Report/ScriptContext available to the user script with
    or without `personalclaw` on sys.path: injected as builtins AND exposed via
    a stub `personalclaw.schedule_script` module for explicit imports."""
    import builtins
    import types as _types
    for _name, _obj in (("Skip", Skip), ("Done", Done), ("Report", Report),
                        ("ScriptContext", ScriptContext)):
        setattr(builtins, _name, _obj)
    if "personalclaw.schedule_script" not in sys.modules:
        _stub = _types.ModuleType("personalclaw.schedule_script")
        _stub.Skip = Skip; _stub.Done = Done; _stub.Report = Report
        _stub.ScriptContext = ScriptContext
        sys.modules.setdefault("personalclaw", _types.ModuleType("personalclaw"))
        sys.modules["personalclaw.schedule_script"] = _stub


def _main():
    _install_author_api()
    spec = importlib.util.spec_from_file_location("_pc_cron_script", _CFG["script_path"])
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        fn = getattr(module, _CFG["func"], None)
        if fn is None or not callable(fn):
            _emit({"status": "error", "error": "function %r not found" % _CFG["func"]}); return
        ctx = ScriptContext(_CFG.get("message", ""))
        result = fn(ctx)
        _emit({"status": "ok", "message": "" if result is None else str(result)[:4000]})
    except Skip:
        _emit({"status": "skip"})
    except Done as e:
        _emit({"status": "done", "message": e.message})
    except Report as e:
        _emit({"status": "report", "message": e.message})
    except Exception as e:
        import traceback
        _emit({"status": "error", "error": (str(e) + "\n" + traceback.format_exc())[:4000]})


_main()
'''


def _parse_launcher_output(stdout: str) -> dict:
    """Extract the sentinel-prefixed JSON status line from launcher stdout."""
    for line in reversed(stdout.splitlines()):
        if line.startswith(_RESULT_SENTINEL):
            try:
                return json.loads(line[len(_RESULT_SENTINEL) :])
            except json.JSONDecodeError:
                break
    return {"status": "error", "error": "no result emitted by script"}


def run_script_sandboxed(
    script_spec: str,
    job_id: str,
    job_message: str,
    timeout: int = 0,
    *,
    session_key: str = "",
    cwd: str = "",
) -> dict:
    """Run a ``file.py:func`` script in the sandbox; return a status dict.

    *cwd* is the folder the script runs in (``ActionContext.cwd``: a lifecycle hook's chat folder),
    the gateway's own when "". The script itself is found by its own path, wherever it runs.

    Returns ``{"status": "ok"|"skip"|"done"|"report"|"error", "message"|"error"}``.
    The internal secret + port are passed to the launcher via an unlinked temp
    file, so the user script process never sees them in its environment.

    The child runs under all three isolation controls: the OS path sandbox, the ``tool``
    resource ceiling, and the allowlisted child environment, and with no network when the run it
    is started for gives its commands none (``sandbox.wrap_argv``). Where the sandbox cannot start
    (the desktop app on a Linux host), or cannot take that network away, the run is refused with
    the sentence saying so before anything is written (``sandbox.wrap_refusal``), and the script
    never runs outside it.
    """
    resolved, func = resolve_script_path(script_spec)
    if refused := wrap_refusal("standard"):
        from personalclaw.command_audit import audit_command_refusal

        audit_command_refusal(
            script_spec,
            refused,
            source="action_provider",
            operation="run_script",
            control="sandbox",
        )
        return {"status": "error", "error": refused}
    timeout = timeout if timeout and timeout > 0 else _DEFAULT_SCRIPT_TIMEOUT

    # The port is resolved AT CALL TIME from the ONE owner, never from
    # ``config.loader.DASHBOARD_PORT``. That constant is evaluated at IMPORT, long before the
    # gateway binds, so it is permanently the pre-bind value: a gateway on ``--port N`` wrote
    # the stale port into this cfg and the launcher POSTed there. Measured on two isolated
    # homes (#2539): instance B (bound ``127.0.0.1:10771``) fired a ``run-script`` action whose
    # ``ctx.notify()`` was persisted into instance A's ``notifications.jsonl`` (bound
    # ``127.0.0.1:10772``) — B's own store stayed empty, the child reported ``{'ok': True}``,
    # and B's gateway secret travelled to A in the header. A refusal here fails the run with
    # a named cause, which is the honest answer; a guessed port is a write into a stranger.
    try:
        _port = gateway_base.resolve_port()
    except gateway_base.GatewayBaseUnresolved as exc:
        return {"status": "error", "error": str(exc)}
    # The credential a call back carries. With none to hand over, a ctx.notify or ctx.call_tool
    # would be refused with nothing to say why, so the launcher refuses it itself with this reason
    # and sends nothing. A script that never calls back runs as before.
    try:
        _secret, _no_secret = _internal_secret(), ""
    except InternalSecretUnavailable as exc:
        _secret, _no_secret = "", str(exc)
    cfg = {
        "script_path": str(resolved),
        "func": func,
        "message": job_message,
        "secret": _secret,
        "secret_unavailable": _no_secret,
        "port": _port,
        "session_key": f"cron:{job_id}",
        # What the gateway at that port must say it serves before a call back goes to it.
        "home_id": home_gateway.home_id(),
    }
    cfg_fd, cfg_path = tempfile.mkstemp(prefix="pc-cron-cfg-", suffix=".json")
    launcher_fd, launcher_path = tempfile.mkstemp(prefix="pc-cron-run-", suffix=".py")
    try:
        with os.fdopen(cfg_fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh)
        os.chmod(cfg_path, 0o600)
        with os.fdopen(launcher_fd, "w", encoding="utf-8") as fh:
            fh.write(_LAUNCHER_SRC)

        argv = ["python3", launcher_path, cfg_path]
        with carrying(launcher_path, cfg_path):
            wrapped, cleanup = wrap_argv(argv, mode="standard")
        # Resource ceiling (swept here). The OS sandbox above bounds what the
        # child can REACH; it does nothing about how much it can CONSUME, so before this a
        # scheduled script could exhaust the gateway's descriptors or fork-bomb in ways an
        # agent bash command already could not. The `tool` profile is the same one that bash
        # command gets.
        #
        # The shim is prepended OUTSIDE the sandbox wrap, matching the one routed spawn seam
        # (`sandbox_providers/none.py` wraps argv, then delivers ceilings at exec):
        #   * rlimits inherit through `exec`, so a limit set before `sandbox-exec`/`unshare`
        #     covers the sandboxed target and every descendant it spawns;
        #   * inside the wrap, the shim's own `python -m personalclaw._spawn_exec_shim`
        #     import would have to survive the seatbelt/namespace profile — one denied read of
        #     the interpreter's path would turn the ceiling into a dead cron job;
        #   * `wrap_argv` hands back its namespace-backend cleanup path as `wrapped[1]`, so
        #     the prepend must follow that unpacking, never precede it.
        # This cannot silently degrade to an unshimmed spawn: the `tool` policy is never empty
        # (it always carries the OOM bias), and a shim that failed to import would surface as
        # a loud `error` status from the run below rather than as an uncapped child.
        wrapped = spawn_shim_argv(wrapped, PROFILE_TOOL)
        # The child env is an ALLOWLIST, not a filtered copy. The internal secret
        # still travels only via the unlinked-on-read cfg file — and now no OTHER gateway
        # variable rides along either. What this replaced was a denylist of exactly one
        # prefix (`PERSONALCLAW_SECRET`), which left every other inherited variable —
        # including the `.env` credentials `config/loader.py` seeds into `os.environ` for
        # "trusted children" — readable by a user script via `os.environ`. The one value added is
        # the script's run marker: what it starts, a server that detached included, ends when it
        # exits (`run_processes`).
        run = run_processes.own()
        env = build_child_env(site="cron-script", extra={run_processes.RUN_VARIABLE: run.mark})
        try:
            proc = subprocess.run(
                wrapped,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
                cwd=cwd or None,
            )
        except subprocess.TimeoutExpired:
            return {"status": "error", "error": f"script timed out after {timeout}s"}
        finally:
            remove_wrap(cleanup)
            run_processes.end_now(run.mark)
        result = _parse_launcher_output(proc.stdout)
        if result.get("status") == "error" and proc.returncode != 0 and not result.get("error"):
            result["error"] = (proc.stderr or "script failed")[:4000]
        if result.get("status") == "error" and (note := no_network_note()):
            result["error"] = f"{result.get('error') or 'script failed'}\n{note}"
        if result.get("status") == "error" and (
            limit := open_file_limit_words(
                f"{proc.stderr or ''}\n{result.get('error') or ''}",
                child=f"the scheduled script {script_spec.rsplit('/', 1)[-1]}",
            )
        ):
            result["error"] = f"{result.get('error') or 'script failed'}\n{limit}"
        return result
    finally:
        # cfg_path is normally unlinked by the launcher; remove if it survived
        # (e.g. the subprocess never started).
        for p in (cfg_path, launcher_path):
            try:
                os.unlink(p)
            except OSError:
                pass
