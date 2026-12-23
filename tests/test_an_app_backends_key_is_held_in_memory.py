"""An app backend's proxy key is held in the gateway's memory and written to the backend's
standard input once.

No file under the home holds it, no process's environment or arguments carry it, a sandboxed
command on macOS reads it at no level and by no path, and a request signed with anything such a
command read is refused. A backend on the SDK still answers the gateway's signer and
``call_app_route``.

Driven through the real supervisor, with a backend the test starts on the real SDK middleware,
and on macOS through real ``sandbox-exec`` commands. Keys and environment values are compared by
hash, in this process, and never printed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterable
from pathlib import Path

import pytest

import personalclaw.config.loader as loader
from personalclaw.apps import app_manager, app_secret, backend_runtime, manager
from personalclaw.apps.manifest import AppManifest
from personalclaw.proxy_signature import PROXY_SIGNATURE_HEADER, sign_proxy_request

pytestmark = pytest.mark.deep

_APP = "keyprobe"
#: A spawn goes through a fresh interpreter and the ceiling shim; under a loaded xdist run that
#: can take many seconds (the supervisors' suites use the same deadline).
_WAIT_SECS = 90.0
_LEVELS = ("standard", "cc", "strict")

_BACKEND = """
import hashlib, json, os, sys
from aiohttp import web
from personalclaw.sdk.security import require_proxy_signature

guard = require_proxy_signature()


def _hashes(values):
    return sorted(hashlib.sha256(v.encode("utf-8", "replace")).hexdigest() for v in values)


with open(REPORT, "x", encoding="utf-8") as fh:
    json.dump({"env": _hashes(os.environ.values()), "argv": _hashes(sys.argv)}, fh)


async def items(request):
    return web.json_response({"items": [request.query.get("limit")]})


async def health(request):
    return web.json_response({"ok": True})


app = web.Application(middlewares=[guard])
app.router.add_get("/health", health)
app.router.add_get("/items", items)
web.run_app(app, host="127.0.0.1", port=int(os.environ["PORT"]), print=None)
"""

#: Set to ``1`` by a local run that asks for the macOS wrap tests below; a run that does not set
#: it, a hosted runner's included, skips them.
LOCAL_WRAP_ENV = "PERSONALCLAW_LOCAL_WRAP_TESTS"

real_macos_sandbox = pytest.mark.skipif(
    sys.platform != "darwin"
    or shutil.which("sandbox-exec") is None
    or os.environ.get(LOCAL_WRAP_ENV) != "1",
    reason=f"needs macOS, sandbox-exec and {LOCAL_WRAP_ENV}=1",
)


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _carries(text: str, key: str) -> bool:
    """Whether *key* appears in *text*, compared by hash over every run of hex digits in it."""
    wanted, size = _sha(key), len(key)
    return any(
        _sha(run[i : i + size]) == wanted
        for run in re.findall(r"[0-9a-fA-F]+", text)
        for i in range(len(run) - size + 1)
    )


def _holding(files: Iterable[Path], key: str) -> list[str]:
    """The names of the regular files (not links) among *files* whose bytes carry *key*."""
    return [
        p.name
        for p in files
        if p.is_file() and not p.is_symlink() and _carries(p.read_text("latin-1"), key)
    ]


def _candidates(text: str) -> set[str]:
    """Every run of hex digits in *text* long enough to be a key, and the empty key."""
    return {""} | set(re.findall(r"[0-9a-fA-F]{32,}", text))


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A home inside a folder that stands for the owner's `~`, with a workspace, and a supervisor
    of the test's own."""
    user = tmp_path / "user"
    pc = user / ".personalclaw"
    (pc / "workspace").mkdir(parents=True)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(pc))
    monkeypatch.setattr(loader, "config_dir", lambda: pc)
    monkeypatch.setattr(manager, "config_dir", lambda: pc)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: user))
    monkeypatch.setattr(backend_runtime, "_supervisor", backend_runtime.BackendSupervisor())
    yield pc
    backend_runtime.get_backend_supervisor().stop_all()


def _install(home: Path, report: Path, port: int | None = None) -> AppManifest:
    """Install the probe app, whose backend writes the hashes of its environment and arguments
    to *report* once its middleware is built, then serves ``/items`` behind it, on *port* when
    one is given."""
    src = home.parent / "src" / _APP
    (src / "backend").mkdir(parents=True)
    backend: dict = {
        **({"port": str(port)} if port is not None else {}),
        "entryPoint": "backend/server.py",
        "type": "python",
        "healthCheck": "/health",
        "routes": [
            {
                "op": "list_items",
                "method": "GET",
                "path": "/items",
                "summary": "List items.",
                "params": {"limit": {"type": "integer"}},
                "readOnly": True,
            }
        ],
    }
    (src / "app.json").write_text(
        json.dumps(
            {
                "name": _APP,
                "version": "1.0.0",
                "displayName": "Key probe",
                "description": "key probe",
                "backend": backend,
            }
        ),
        encoding="utf-8",
    )
    (src / "backend" / "server.py").write_text(
        f"REPORT = {str(report)!r}\n" + _BACKEND, encoding="utf-8"
    )
    res = app_manager.install(src, confirm=True)
    assert res.ok, res.error
    return AppManifest.from_json_file(manager.app_dir(_APP) / "app.json")


def _status(port: int, key: str, path: str = "/items") -> int:
    """The backend's answer to ``GET`` *path* signed with *key*."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        headers={PROXY_SIGNATURE_HEADER: sign_proxy_request(key, "GET", path, b"")},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            return int(response.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def _started(home: Path, tmp_path: Path) -> tuple[backend_runtime.RunningBackend, str, dict]:
    """Start the probe app's backend and wait until it answers and has written its report.
    Returns it, its key as the signers read it, and the report."""
    report = tmp_path / "report.json"
    manifest = _install(home, report)
    rb = backend_runtime.get_backend_supervisor().start(manifest)
    assert rb is not None, "the backend never started"
    deadline = time.monotonic() + _WAIT_SECS
    while time.monotonic() < deadline:
        if report.exists() and report.stat().st_size > 0:
            with contextlib.suppress(OSError):
                if _status(rb.port, "", "/health") == 200:
                    break
        time.sleep(0.05)
    assert report.exists() and report.stat().st_size > 0, "the backend wrote no report"
    key = app_secret.read_app_secret(_APP)
    assert key, "the signers have no key for the running backend"
    return rb, key, json.loads(report.read_text(encoding="utf-8"))


def _sandboxed(level: str, command: str, case: str) -> str:
    """What *command* printed, both streams, run through the real macOS wrap at *level*.

    The wrapped shell ends by printing a marker named for *case* and exits with its own status,
    and both are asserted: a wrap that never ran the command (a profile ``sandbox-exec``
    rejects, an exec it refuses) fails here instead of passing as a read that found nothing."""
    from personalclaw.sandbox import remove_wrap, sandbox_exec_argv

    marker = f"case-over-{case}"
    argv, cleanup = sandbox_exec_argv(["/bin/sh", "-c", f"{command}\necho {marker}\nexit 0"], level)
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=60, check=False)
    finally:
        remove_wrap(cleanup)
    lines = done.stdout.splitlines()
    ended = bool(lines) and lines[-1] == marker
    own_status = done.returncode == 0
    assert ended, (level, case, "the command did not run to its end")
    assert own_status, (level, case, "the status is not the wrapped shell's own")
    return "\n".join(lines[:-1]) + "\n" + done.stderr


def _file_reads(home: Path, work: Path) -> list[str]:
    """Each way a shell command could read the app's old key file: its name in other cases and
    through ``..``, a glob, a copy, a clone, a link it makes to the file or its folder, a search
    of the apps folder, and its inode when there is a file."""
    file = home / "apps" / _APP / ".app_secret"
    upper = Path(str(home).replace(".personalclaw", ".PersonalClaw")) / "APPS" / _APP
    ways = [
        f'cat "{file}"',
        f'cat "{upper}/.APP_SECRET"',
        f'cat "{home}/workspace/../apps/{_APP}/.app_secret"',
        f'cat "{home}"/apps/*/.app_secret',
        f'cp "{file}" "{work}/copied"; cat "{work}/copied"',
        f'cp -c "{file}" "{work}/clone"; cat "{work}/clone"',
        f'ln -s "{file}" "{work}/soft"; cat "{work}/soft"',
        f'ln "{file}" "{work}/hard"; cat "{work}/hard"',
        f'ln -s "{home}/apps/{_APP}" "{work}/folder"; cat "{work}/folder/.app_secret"',
        f'grep -r . "{home}/apps"',
    ]
    if file.exists():
        info = file.stat()
        ways.append(f"cat /.vol/{info.st_dev}/{info.st_ino}")
    return ways


#: The reader the macOS checks run on one process, by its pid: it prints what it read, one item per
#: line, or ``refused <errno>``. :func:`_canary_child` is the control that shows it works.
_READER = """
import ctypes, sys
libc = ctypes.CDLL(None, use_errno=True)
mib = (ctypes.c_int * 3)(1, 49, int(sys.argv[1]))
size = ctypes.c_size_t(0)
if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0:
    print("refused", ctypes.get_errno())
    sys.exit(0)
buf = ctypes.create_string_buffer(size.value)
if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
    print("refused", ctypes.get_errno())
    sys.exit(0)
sys.stdout.write(buf.raw[: size.value].replace(b"\\0", b"\\n").decode("latin-1"))
"""


def _process_reads(pid: int) -> list[str]:
    """The reader (:data:`_READER`) as a shell command, aimed at *pid* only."""
    return [f"{shlex.quote(sys.executable)} -I -c {shlex.quote(_READER)} {int(pid)}"]


@contextlib.contextmanager
def _canary_child():
    """A child of the test's own that holds a fresh canary: the control that shows the reader
    works. Yields its pid and the canary."""
    import secrets

    canary = secrets.token_hex(32)
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", "import time; time.sleep(120)"],
        env={"PATH": "/usr/bin:/bin", "PCL_CANARY": canary},
    )
    try:
        yield child.pid, canary
    finally:
        child.kill()
        child.wait(timeout=10)


def _reader_sees(level: str, pid: int, value: str, case: str) -> bool:
    """Whether the reader, run in the wrap at *level* on *pid*, printed *value*."""
    return any(
        _carries(_sandboxed(level, way, f"{case}-{n}"), value)
        for n, way in enumerate(_process_reads(pid))
    )


# closest: test_an_app_backend_cannot_read_a_planted_gateway_secret (tests/test_app_backend_child_env.py); not extended because that suite asserts names in the child's environment, this one the key's absence from disk  # noqa: E501
def test_a_started_backend_leaves_no_key_file_under_the_home(home: Path, tmp_path: Path) -> None:
    """No file under the home holds the running backend's key, and the backend answers a
    request signed with it."""
    rb, key, _ = _started(home, tmp_path)
    held = _holding(home.rglob("*"), key)
    answered = _status(rb.port, key)

    assert not (home / "apps" / _APP / ".app_secret").exists(), "a key file is in the app folder"
    assert not held, "files under the home hold the key"
    assert answered == 200, "the backend refused the signers' key"


# closest: test_the_backend_env_is_the_allowlist_plus_only_what_the_site_computes (tests/test_app_backend_child_env.py); not extended because that suite's backend reports names, this one hashes of values and arguments  # noqa: E501
def test_the_backend_holds_no_key_in_its_environment_or_arguments(
    home: Path, tmp_path: Path
) -> None:
    """The backend's own report of its environment and arguments, by hash, has no key in it."""
    _, key, report = _started(home, tmp_path)
    in_env, in_argv = _sha(key) in report["env"], _sha(key) in report["argv"]

    assert not in_env, "the key is in the backend's environment"
    assert not in_argv, "the key is in the backend's arguments"


# closest: test_a_sandboxed_child_reads_none_of_the_security_logs_files (tests/test_the_home_fence_holds_its_names.py); not extended because that test reads the security log's files, this one an app's key  # noqa: E501
@real_macos_sandbox
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_a_sandboxed_command_reads_no_key_from_the_app_folder(
    home: Path, tmp_path: Path, level: str
) -> None:
    """Each read of the app's folder for its key, by any spelling or link, yields no key, and no
    name the command made holds one."""
    rb, key, _ = _started(home, tmp_path)
    work = home / "workspace" / level
    work.mkdir()

    for number, way in enumerate(_file_reads(home, work)):
        found = _carries(_sandboxed(level, way, f"file-{number}"), key)
        assert not found, (level, number, "a read returned the key")
    made = _holding(work.iterdir(), key)
    answered = _status(rb.port, key)
    assert not made, (level, "a name the command made holds the key")
    assert answered == 200, "the backend refused the signers' key"


# closest: test_macos_a_sandboxed_command_reads_no_key_from_the_app_folder (this file); not extended because that one reads files, this one the backend's process  # noqa: E501
@real_macos_sandbox
@pytest.mark.parametrize("level", _LEVELS)
def test_macos_a_sandboxed_command_reads_no_key_from_the_backends_process(
    home: Path, tmp_path: Path, level: str
) -> None:
    """The backend's arguments and environment, as a command reads them, carry no key, while the
    same reader in the same wrap reads a canary from a child of the test's own."""
    rb, key, _ = _started(home, tmp_path)

    with _canary_child() as (pid, canary):
        control = _reader_sees(level, pid, canary, "canary")
    found = _reader_sees(level, rb.pid, key, "backend")
    alive_after = rb.proc is not None and rb.proc.poll() is None
    assert control, (level, "the reader read no process in the wrap, so this leg proves nothing")
    assert alive_after, (level, "the backend had exited by the end of its read")
    assert not found, (level, "a read of the backend's process returned the key")


# closest: test_end_to_end_proxy_signed_and_direct_refused (tests/test_app_backend_proxy.py); not extended because that test sends no signature, this one signs with what a sandboxed command read  # noqa: E501
@real_macos_sandbox
def test_macos_a_request_signed_with_what_a_sandboxed_command_read_is_refused(
    home: Path, tmp_path: Path
) -> None:
    """Every key-shaped text a command read, at the default level, signs a request the backend
    refuses with 401; the backend's own key signs one it answers."""
    from personalclaw.sandbox import wrap_level

    rb, key, _ = _started(home, tmp_path)
    level = wrap_level("auto")
    work = home / "workspace" / "signed"
    work.mkdir()
    ways = [*_file_reads(home, work), *_process_reads(rb.pid)]
    read = "".join(_sandboxed(level, way, f"signed-{n}") for n, way in enumerate(ways))
    alive_after = rb.proc is not None and rb.proc.poll() is None
    with _canary_child() as (pid, canary):
        control = _reader_sees(level, pid, canary, "canary")

    refused = {_status(rb.port, candidate) for candidate in _candidates(read)}
    answered = _status(rb.port, key)
    assert control, "the reader read no process in the wrap, so the process half proves nothing"
    assert alive_after, "the backend had exited by the end of its read"
    assert refused == {401}, "a request signed with what the command read was not refused"
    assert answered == 200, "the backend refused its own key"


# closest: test_end_to_end_proxy_signed_and_direct_refused (tests/test_app_backend_proxy.py); not extended because that test drives the dashboard proxy, this one the signer and call_app_route  # noqa: E501
@pytest.mark.asyncio
async def test_a_backend_on_the_sdk_answers_the_signer_and_call_app_route(
    home: Path, tmp_path: Path
) -> None:
    """A backend on the SDK middleware, started by the supervisor, answers a request the gateway's
    one signer signs and an agent's ``call_app_route``."""
    from personalclaw.tool_providers import app_routes

    rb, _, _ = _started(home, tmp_path)
    signature = app_secret.proxy_signature(_APP, "GET", "/items?limit=5", b"")
    assert signature, "the signer had no key for the running backend"
    request = urllib.request.Request(
        f"{rb.base_url}/items?limit=5", headers={PROXY_SIGNATURE_HEADER: signature}
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=10) as response:
        assert json.loads(response.read()) == {"items": ["5"]}

    result = await app_routes.call_app_route(
        app_routes.resolve_route(_APP, "list_items", {"limit": 5})
    )
    assert result.success, (result.error, result.output)
    assert json.loads(result.output) == {"items": ["5"]}


# closest: test_a_link_planted_under_the_secrets_name_is_removed_not_followed (tests/test_app_backend_proxy.py); not extended because that test mints for one app, this one sweeps every installed app  # noqa: E501
def test_old_key_files_are_removed_from_every_app_folder(home: Path, tmp_path: Path) -> None:
    """The sweep at start removes each app's old key file, a link at the name without following
    it, and leaves the rest of the folder."""
    outside = tmp_path / "outside.txt"
    outside.write_text("not an app's", encoding="utf-8")
    for name in ("one", "two"):
        (home / "apps" / name).mkdir(parents=True)
        (home / "apps" / name / "app.json").write_text("{}", encoding="utf-8")
    (home / "apps" / "one" / ".app_secret").write_text("old", encoding="ascii")
    (home / "apps" / "two" / ".app_secret").symlink_to(outside)

    assert app_secret.remove_old_secrets() == 0
    assert not list(home.rglob(".app_secret")), "an old key file is still in an app folder"
    assert outside.read_text(encoding="utf-8") == "not an app's"
    assert (home / "apps" / "one" / "app.json").exists()


# closest: test_an_app_backend_declaring_the_tier_is_published_where_the_gateway_dials_it (tests/test_a_container_sandboxed_backend_listens_on_loopback_only.py); not extended because that test builds the spec by hand, this one takes it from a real start  # noqa: E501
def test_a_tiered_backend_gets_no_key_in_its_spec_or_argv_and_its_stdin_passes(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backend that names a container or VM tier: the spec the tier is handed carries no key,
    asks for standard input, and neither tier's command line carries the key."""
    import personalclaw.sandbox_providers as providers
    from personalclaw.sandbox import ResourceCeilings
    from personalclaw.sandbox_providers.docker import build_docker_argv
    from personalclaw.sandbox_providers.lima import build_lima_argv

    specs: list = []

    class _Handle:
        def __init__(self, argv: list[str]) -> None:
            self.argv = list(argv)

        def cleanup(self) -> None:
            return None

    class _Tier:
        def wrap(self, spec, argv):
            specs.append(spec)
            return _Handle(argv)

    monkeypatch.setattr(providers, "get_provider", lambda name: _Tier())
    _install(home, tmp_path / "report.json")
    installed = json.loads((manager.app_dir(_APP) / "app.json").read_text(encoding="utf-8"))
    installed["backend"]["sandbox"] = "capture"
    rb = backend_runtime.get_backend_supervisor().start(AppManifest.from_dict(installed))
    reached = rb is not None and len(specs) == 1
    assert reached, "the backend never reached its tier"
    key = app_secret.read_app_secret(_APP)
    assert key, "the signers have no key for the running backend"
    (spec,) = specs
    in_env = _sha(key) in {_sha(v) for v in spec.env.values()}
    asks_stdin = bool(getattr(spec, "reads_stdin", False))

    assert not in_env, "the key is in the tier's environment"
    assert asks_stdin, "the tier was not asked to pass standard input"
    docker = build_docker_argv(
        ["python", "server.py"],
        workspace_dir=str(home / "apps" / _APP),
        ceilings=ResourceCeilings(nofile=1024, max_pids=0, max_rss_mb=0),
        spec=spec,
        container_name="pclaw-sbx-test",
    )
    lima = build_lima_argv(
        ["python", "server.py"], workspace_dir=str(home / "apps" / _APP), spec=spec, instance="vm"
    )
    in_argv = any(_carries(arg, key) for arg in [*docker, *lima])
    interactive = "--interactive" in docker

    assert interactive, "the container tier does not pass standard input"
    assert not in_argv, "a tier's command line carries the key"


#: A child of the test's own that holds a port and answers every request 401, as a backend left
#: from an earlier start would answer one signed with the new key.
_ANSWERS_401 = """
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class Refuse(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


HTTPServer(("127.0.0.1", int(sys.argv[1])), Refuse).serve_forever()
"""


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _until(done, what: str) -> None:
    """Wait until *done* () is true, up to the suite's deadline."""
    deadline = time.monotonic() + _WAIT_SECS
    while time.monotonic() < deadline:
        with contextlib.suppress(OSError):
            if done():
                return
        time.sleep(0.05)
    raise AssertionError(what)


# closest: test_reap_orphans_kills_matching_orphan (tests/test_backend_runtime_reap.py); not extended because that test reaps a sleeper it orphaned, this one a supervisor's backend before the next start  # noqa: E501
def test_a_second_supervisor_stops_the_first_backend_before_it_starts_one(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A gateway that finds a backend left by the one before it (faked as an orphan) has it
    exited before it starts its own, and the new backend's key is not the old one's.

    The old backend is this test's own child, so both reads that call it an orphan are faked:
    the listing, and the record whose parent must be 1. The record keeps the real start time,
    so the wait and the recheck see the real process. ``raising=False`` lets the file run on a
    tree whose supervisor has no record."""
    first = backend_runtime.get_backend_supervisor()
    old, old_key, _ = _started(home, tmp_path)
    manifest = AppManifest.from_json_file(manager.app_dir(_APP) / "app.json")
    entry = (manager.app_dir(_APP) / "backend" / "server.py").resolve()
    supervisor = backend_runtime.BackendSupervisor

    def _as_orphan(pid: int) -> tuple[int, str, str] | None:
        started = supervisor._started(pid)
        return (1, started, str(entry)) if pid == old.pid and started else None

    monkeypatch.delenv(backend_runtime.SKIP_ENV, raising=False)
    monkeypatch.setattr(backend_runtime, "_supervisor", backend_runtime.BackendSupervisor())
    monkeypatch.setattr(
        backend_runtime.BackendSupervisor,
        "_pids_running",
        staticmethod(lambda wanted: [(old.pid, 1)] if wanted == entry else []),
    )
    monkeypatch.setattr(supervisor, "_record", staticmethod(_as_orphan), raising=False)
    seen: list[int | None] = []
    spawn = subprocess.Popen

    def _spy(args, *rest, **kwargs):
        if isinstance(args, list):
            seen.append(old.proc.poll())
        return spawn(args, *rest, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", _spy)
    # The probe writes its report with "x" (:59), so the first backend's report moves aside, kept,
    # and the new backend makes a fresh one at the name.
    (tmp_path / "report.json").rename(tmp_path / "report-first.json")
    try:
        new = backend_runtime.start_app_backend(manifest)
    finally:
        monkeypatch.setattr(subprocess, "Popen", spawn)
        first.stop_all()
    new_key = app_secret.read_app_secret(_APP)
    fresh = bool(new_key) and _sha(new_key) != _sha(old_key)

    assert new is not None and new.pid != old.pid, "the second supervisor started no backend"
    assert seen and seen[0] is not None, "the old backend was running when the new one started"
    assert fresh, "the new backend kept the old key"


# closest: test_a_second_supervisor_stops_the_first_backend_before_it_starts_one (this file); not extended because that one is the reap, this one which 401 marks the app  # noqa: E501
@pytest.mark.asyncio
async def test_a_refusal_marks_the_app_only_while_its_new_backend_runs(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a fixed port another process holds, the new backend exits and the 401 the holder
    answers marks nothing. A running backend that refuses the gateway's signature marks the app,
    with the sentence its panel shows, until it is stopped."""
    from personalclaw.dashboard.handlers.apps import _app_status
    from personalclaw.tool_providers import app_routes

    port = _free_port()
    supervisor = backend_runtime.get_backend_supervisor()
    manifest = _install(home, tmp_path / "report.json", port=port)
    holder = subprocess.Popen([sys.executable, "-c", _ANSWERS_401, str(port)])
    try:
        _until(lambda: _status(port, "", "/health") == 401, "the holder never answered")
        down = supervisor.start(manifest)
        assert down is not None, "the backend never started"
        _until(lambda: not down.is_alive(), "the backend ran beside the port's holder")
        answered = _status(port, "b" * 64)
        marked = supervisor.refused(_APP, down)
        shown = supervisor.refusing(_APP)
    finally:
        holder.terminate()
        holder.wait(timeout=10)
    assert answered == 401 and not marked and shown == "", "a 401 not from the backend marked it"

    # As in the second-supervisor test: the exited backend's report moves aside, kept.
    with contextlib.suppress(FileNotFoundError):
        (tmp_path / "report.json").rename(tmp_path / "report-down.json")
    up = supervisor.start(manifest)
    assert up is not None and up is not down, "the backend did not start again"
    _until(lambda: _status(port, "", "/health") == 200, "the new backend never answered")
    monkeypatch.setattr(
        app_secret,
        "proxy_signature",
        lambda app, method, path, body: sign_proxy_request("b" * 64, method, path, body),
    )
    result = await app_routes.call_app_route(
        app_routes.resolve_route(_APP, "list_items", {"limit": 5})
    )
    marked_up = supervisor.refusing(_APP)
    status = _app_status(_APP)["backendRefused"]
    supervisor.stop(_APP)
    after_stop = supervisor.refusing(_APP)

    assert not result.success, "the backend answered a signature it does not hold"
    assert marked_up == backend_runtime.REFUSED_TEXT, "the running backend's 401 marked nothing"
    assert status == backend_runtime.REFUSED_TEXT, "the app's status does not say it"
    assert after_stop == "", "the mark outlived the backend"
