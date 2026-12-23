"""Each agent CLI in the runner catalog starts under the sandbox's macOS profile.

Each start runs the installed CLI through the wrap its session gets (``sandbox.wrap_program_argv``)
with the keychain refused, under a fresh, empty, 0700 ``HOME`` of the test's own, with the
network held to this Mac's own addresses by a layer the test adds to the profile. Claude Code,
Gemini CLI and Kiro CLI start to their version. Codex makes one turn against a stub of the
test's own on loopback, with a fixed fake key made here. No test uses a real sign-in, opens a
browser, or reaches a host but the stub. A CLI that is not installed here is skipped, by name.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import personalclaw.config.loader as loader
from personalclaw import sandbox
from personalclaw.agents.runners import catalog

pytestmark = [pytest.mark.security, pytest.mark.deep]

needs_sandbox_exec = pytest.mark.skipif(
    sys.platform != "darwin" or shutil.which("sandbox-exec") is None,
    reason="needs macOS's sandbox-exec",
)

#: The layer each start adds to the profile: outbound network to this Mac's own addresses.
_OWN_ADDRESSES_ONLY = (
    '(deny network-outbound (remote ip "*:*"))\n'
    '(allow network-outbound (remote ip "localhost:*"))\n'
)

#: The fixed fake key the stub takes, made here and never anyone's.
_STUB_KEY = "pct-stub-key-0000-not-a-real-key"

#: What the stub answers a turn with.
_STUB_REPLY = "stub-reply-5e1f"

#: A connect from inside to an address of no host (TEST-NET-1), over UDP so that nothing is sent:
#: ``refused`` with its errno when the profile refuses it, else what happened.
_CONNECT_OUT = (
    "import socket\n"
    "client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
    "client.settimeout(3)\n"
    "try:\n"
    "    client.connect(('192.0.2.1', 9))\n"
    "    print('connected')\n"
    "except PermissionError as exc:\n"
    "    print('refused', exc.errno)\n"
    "except OSError as exc:\n"
    "    print('other', exc.errno)\n"
)


@pytest.fixture
def started_here(tmp_path, monkeypatch):
    """A home of the test's own, the layer of this Mac's own addresses on the profile, and a
    fresh, empty, 0700 ``HOME`` for the CLI; that ``HOME``."""
    home = tmp_path / "pc-home"
    (home / "workspace").mkdir(parents=True)
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    monkeypatch.setattr(loader, "config_dir", lambda: home)
    real = sandbox._build_seatbelt_profile

    def profile(*args, **kwargs):
        return real(*args, **kwargs) + _OWN_ADDRESSES_ONLY

    monkeypatch.setattr(sandbox, "_build_seatbelt_profile", profile)
    fresh = tmp_path / "cli-home"
    fresh.mkdir(mode=0o700)
    assert not list(fresh.iterdir()) and fresh.stat().st_mode & 0o777 == 0o700
    return fresh


#: Every name a runner started here can be installed under, spelled out so CI's fingerprint of the
#: host's tools can name them (``tools/ci/capabilities.py``).
_CLI_NAMES = ("claude", "codex", "gemini", "kiro-cli", "kiro")


def _installed(runner: str) -> str:
    """The installed binary of *runner* in the catalog, or a skip naming it."""
    row = catalog()[runner]
    assert set(row.bin_names) <= set(_CLI_NAMES), f"add {runner}'s names to _CLI_NAMES"
    for name in _CLI_NAMES:
        if name in row.bin_names and (found := shutil.which(name)):
            return found
    pytest.skip(f"{runner} is not installed here ({', '.join(row.bin_names)})")


def _start(argv: list[str], env: dict[str, str], timeout: int = 60) -> subprocess.CompletedProcess:
    """*argv* through the session wrap with the keychain refused, with *env* alone."""
    wrapped, cleanup = sandbox.wrap_program_argv(argv, "standard", keychain=False)
    try:
        return subprocess.run(wrapped, capture_output=True, text=True, timeout=timeout, env=env)
    finally:
        sandbox.remove_wrap(cleanup)


def _env(home: Path, **extra: str) -> dict[str, str]:
    """``PATH`` as given, the fresh *home*, and *extra*: nothing else of this environment."""
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(home), **extra}


# closest: test_a_python_manager_starts_inside_the_sandbox (tests/test_a_sandboxed_run_reaches_no_other_programs_socket_or_the_keychain.py); not extended because it starts this interpreter, and this asks what the start's network is  # noqa: E501
@needs_sandbox_exec
def test_a_start_reaches_no_address_but_loopback(started_here):
    """Under the layer each start runs with, a connect to an address that is none of this Mac's
    own is refused by the profile itself, before anything is sent."""
    proc = _start([sys.executable, "-I", "-c", _CONNECT_OUT], _env(started_here))

    assert proc.returncode == 0 and proc.stdout.split() == ["refused", "1"], proc


# closest: test_a_start_reaches_no_address_but_loopback; not extended because it starts this interpreter, and this each agent CLI  # noqa: E501
@needs_sandbox_exec
@pytest.mark.parametrize("runner", ["claude-code", "gemini-cli", "kiro-cli"])
def test_an_agent_cli_starts_to_its_version_under_the_profile(started_here, runner):
    """The CLI's own version command (the catalog's ``version_args``) answers under the profile,
    with no update check or telemetry where the CLI has a setting for it."""
    binary = _installed(runner)
    quiet = {
        "claude-code": {
            "DISABLE_AUTOUPDATER": "1",
            "DISABLE_TELEMETRY": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        },
    }.get(runner, {})
    proc = _start([binary, *catalog()[runner].version_args], _env(started_here, **quiet))

    assert proc.returncode == 0, proc
    assert any(ch.isdigit() for ch in proc.stdout), proc


class _Stub(BaseHTTPRequestHandler):
    """A model endpoint of the test's own: each POST is kept, and answered with one streamed
    reply of :data:`_STUB_REPLY`."""

    seen: list[tuple[str, str]] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        type(self).seen.append((self.path, self.headers.get("Authorization") or ""))
        events = [
            {"type": "response.created", "response": {"id": "resp_stub"}},
            {
                "type": "response.output_item.done",
                "item": {
                    "type": "message",
                    "role": "assistant",
                    "id": "msg_stub",
                    "content": [{"type": "output_text", "text": _STUB_REPLY}],
                },
            },
            {
                "type": "response.completed",
                "response": {
                    "id": "resp_stub",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                },
            },
        ]
        body = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        return


# closest: test_an_agent_cli_starts_to_its_version_under_the_profile; not extended because that one stops at the version, and this makes one turn  # noqa: E501
@needs_sandbox_exec
def test_codex_makes_one_turn_against_the_tests_own_stub(started_here):
    """Codex, pointed by its documented provider settings at the stub on loopback with the
    fixed fake key, makes one turn under the profile: the stub is asked once with that key,
    and its reply is Codex's answer."""
    binary = _installed("codex")
    _Stub.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    codex_home = started_here / ".codex"
    codex_home.mkdir(mode=0o700)
    provider = (
        'model_providers.stub={name="stub", '
        f'base_url="http://127.0.0.1:{port}/v1", env_key="PCT_STUB_KEY", wire_api="responses"}}'
    )
    argv = [
        binary,
        "exec",
        "--skip-git-repo-check",
        "-c",
        'model_provider="stub"',
        "-c",
        provider,
        "-c",
        'model="stub-model"',
        "Say the word you are given.",
    ]
    env = _env(started_here, CODEX_HOME=str(codex_home), PCT_STUB_KEY=_STUB_KEY)
    try:
        proc = _start(argv, env, timeout=120)
    finally:
        server.shutdown()
        server.server_close()

    assert _Stub.seen and all(
        auth == f"Bearer {_STUB_KEY}" for _path, auth in _Stub.seen
    ), _Stub.seen
    assert proc.returncode == 0 and _STUB_REPLY in proc.stdout, proc


# closest: test_codex_makes_one_turn_against_the_tests_own_stub; not extended because that one reads the turn, and this what the stub listens on  # noqa: E501
def test_the_stub_listens_on_loopback_alone():
    """The stub a start is pointed at is bound to loopback, so nothing off this computer reaches
    it."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Stub)
    try:
        host = server.socket.getsockname()[0]
        assert host == "127.0.0.1" and server.socket.family == socket.AF_INET
    finally:
        server.server_close()
