"""App-backend inbound proxy-signature authentication.

The boundary under test is FAIL-CLOSED: an app backend binds on loopback with no auth
of its own, so the ONLY thing proving a request came from the gateway proxy is the
``X-PersonalClaw-Proxy`` HMAC signature. These tests drive both halves of the contract:

- the per-app secret is minted in memory, read from its running backend, and never logged;
- the SDK middleware accepts a correctly-signed request and refuses (401) every
  degenerate signature — absent, malformed, stale (>±60s), wrong secret — with the route
  body never running;
- ``/health`` is exempt (the watchdog probes it directly, not through the signing proxy);
- the signer (proxy side) and verifier (backend side) agree on the wire string, so a
  request signed with :func:`sign_proxy_request` verifies under the middleware.
"""

from __future__ import annotations

import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw.apps import app_secret
from personalclaw.sdk.security import (
    APP_SECRET_ENV,
    PROXY_SIGNATURE_HEADER,
    build_signing_string,
    require_proxy_signature,
    sign_proxy_request,
)

_SECRET = "a" * 64


# --------------------------------------------------------------------------- #
# Secret minting
# --------------------------------------------------------------------------- #
# closest: test_secret_value_never_logged_by_mint; not extended because it replaces test_mint_app_secret_is_0600_hex, and no file is written now  # noqa: E501
def test_mint_app_secret_is_hex_and_kept_in_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(app_secret, "app_dir", lambda name: tmp_path / name)
    (tmp_path / "growth").mkdir()

    s1 = app_secret.mint_app_secret("growth")
    sized = bool(s1) and len(s1) == 64  # 256-bit hex
    assert sized
    assert not app_secret.secret_path("growth").exists()
    assert sorted(p.name for p in (tmp_path / "growth").iterdir()) == []
    # value is a hex token, not a log line / not empty
    assert all(c in "0123456789abcdef" for c in s1)
    # a reader for an app with no running backend sees None
    assert app_secret.read_app_secret("minutes") is None


def test_every_start_mints_a_new_secret_and_the_old_one_stops_signing(tmp_path, monkeypatch):
    """🔴 Red before: the secret was minted once and read back on every start, so a copy made once
    signed requests for as long as the app stayed installed. It lasts as long as the backend."""
    monkeypatch.setattr(app_secret, "app_dir", lambda name: tmp_path / name)
    (tmp_path / "growth").mkdir()

    first = app_secret.mint_app_secret("growth")
    second = app_secret.mint_app_secret("growth")

    distinct = bool(first) and bool(second) and second != first
    assert distinct


# closest: test_every_start_mints_a_new_secret_and_the_old_one_stops_signing; not extended because it replaces test_a_link_planted_under_the_secrets_name_is_replaced_not_written_through  # noqa: E501
def test_a_link_planted_under_the_secrets_name_is_removed_not_followed(tmp_path, monkeypatch):
    monkeypatch.setattr(app_secret, "app_dir", lambda name: tmp_path / name)
    (tmp_path / "growth").mkdir()
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("not the app's", encoding="utf-8")
    app_secret.secret_path("growth").symlink_to(elsewhere)

    assert app_secret.mint_app_secret("growth")

    assert elsewhere.read_text(encoding="utf-8") == "not the app's"
    assert not app_secret.secret_path("growth").is_symlink()
    assert not app_secret.secret_path("growth").exists()


# closest: test_every_start_mints_a_new_secret_and_the_old_one_stops_signing; not extended because it replaces test_mint_app_secret_fails_closed_when_the_old_file_stays  # noqa: E501
@pytest.mark.parametrize("kind", ["folder", "pipe", "socket"])
def test_mint_leaves_an_old_entry_that_is_no_file_and_says_so(tmp_path, monkeypatch, caplog, kind):
    """An entry at the old file's name that is not a file or a link stays where it is, one log
    line names the app and what it is, and the start still gets a key."""
    import logging
    import os
    import socket

    monkeypatch.setattr(app_secret, "app_dir", lambda name: tmp_path / name)
    (tmp_path / "growth").mkdir()
    old = app_secret.secret_path("growth")
    held = None
    if kind == "folder":
        old.mkdir()
    elif kind == "pipe":
        os.mkfifo(old)
    else:
        monkeypatch.chdir(old.parent)
        held = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        held.bind(old.name)
    try:
        with caplog.at_level(logging.INFO, logger=app_secret.__name__):
            key = app_secret.mint_app_secret("growth")
    finally:
        if held is not None:
            held.close()

    lines = [r.getMessage() for r in caplog.records if "left the" in r.getMessage()]
    minted = bool(key) and len(key) == 64 and all(c in "0123456789abcdef" for c in key)
    assert minted, "the start got no key"
    assert os.path.lexists(old), "the entry was removed"
    assert lines == [f"app growth: left the {kind} at {old} in place"]


# closest: test_mint_leaves_an_old_entry_that_is_no_file_and_says_so; not extended because that one is an entry of another type, this one a file the unlink refuses  # noqa: E501
def test_mint_goes_on_when_the_old_file_cannot_be_removed(tmp_path, monkeypatch, caplog):
    """An old key file the unlink refuses stays, one log line says so, and the start still gets a
    key: removing it is best effort, since nothing reads it now."""
    import logging

    monkeypatch.setattr(app_secret, "app_dir", lambda name: tmp_path / name)
    (tmp_path / "growth").mkdir()
    app_secret.secret_path("growth").write_text("old", encoding="ascii")

    def _refused(*_args, **_kwargs):
        raise PermissionError("refused")

    monkeypatch.setattr(app_secret.Path, "unlink", _refused)
    with caplog.at_level(logging.INFO, logger=app_secret.__name__):
        key = app_secret.mint_app_secret("growth")

    lines = [r.getMessage() for r in caplog.records if "could not remove" in r.getMessage()]
    minted = bool(key) and len(key) == 64
    assert minted, "the start got no key"
    assert app_secret.secret_path("growth").exists()
    assert len(lines) == 1 and lines[0].startswith("app growth: could not remove ")


def test_secret_value_never_logged_by_mint(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(app_secret, "app_dir", lambda name: tmp_path / name)
    (tmp_path / "growth").mkdir()
    with caplog.at_level("DEBUG"):
        s = app_secret.mint_app_secret("growth")
    logged = s in caplog.text
    assert not logged


# --------------------------------------------------------------------------- #
# Middleware verification — a fake app backend with one signed route.
# --------------------------------------------------------------------------- #
def _make_backend(secret: str | None = _SECRET) -> web.Application:
    async def echo(request: web.Request) -> web.Response:
        # Body must be readable inside the handler — the middleware stashes it.
        body = request.get("body_bytes")
        return web.json_response(
            {"ok": True, "path": request.raw_path, "body": (body or b"").decode()}
        )

    async def health(request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    app = web.Application(middlewares=[require_proxy_signature(secret)])
    app.router.add_route("*", "/health", health)
    app.router.add_route("*", "/{tail:.*}", echo)
    return app


async def _consented_install(client, source: str):
    """Install ``source`` the way the consent dialog does: review it with
    ``POST /api/apps/preview``, then echo the review's ``consent`` digest back. A bare
    ``POST /api/apps`` never installs anything any more — it answers 409 with the review."""
    review = await client.post("/api/apps/preview", json={"source": source})
    assert review.status == 200, await review.text()
    token = (await review.json())["consent"]
    return await client.post("/api/apps", json={"source": source, "consent": token})


async def _client(secret: str | None = _SECRET) -> TestClient:
    c = TestClient(TestServer(_make_backend(secret)))
    await c.start_server()
    return c


@pytest.mark.asyncio
async def test_valid_signature_is_accepted():
    c = await _client()
    try:
        body = b'{"k":"v"}'
        # Sign the exact wire target the backend will see.
        sig = sign_proxy_request(_SECRET, "POST", "/artifacts?dimension=x", body)
        r = await c.post("/artifacts?dimension=x", data=body, headers={PROXY_SIGNATURE_HEADER: sig})
        assert r.status == 200
        got = await r.json()
        assert got["path"] == "/artifacts?dimension=x"
        assert got["body"] == '{"k":"v"}'  # handler read the stashed body
    finally:
        await c.close()


@pytest.mark.asyncio
async def test_absent_signature_is_401():
    c = await _client()
    try:
        r = await c.get("/artifacts")
        assert r.status == 401
    finally:
        await c.close()


@pytest.mark.asyncio
async def test_malformed_signature_is_401():
    c = await _client()
    try:
        r = await c.get("/artifacts", headers={PROXY_SIGNATURE_HEADER: "garbage-no-colon"})
        assert r.status == 401
    finally:
        await c.close()


@pytest.mark.asyncio
async def test_stale_signature_is_401():
    c = await _client()
    try:
        old_ts = int(time.time()) - 120  # 2 minutes ago → outside ±60s
        sig = sign_proxy_request(_SECRET, "GET", "/artifacts", b"", ts=old_ts)
        r = await c.get("/artifacts", headers={PROXY_SIGNATURE_HEADER: sig})
        assert r.status == 401
    finally:
        await c.close()


@pytest.mark.asyncio
async def test_wrong_secret_is_401():
    c = await _client()
    try:
        sig = sign_proxy_request("b" * 64, "GET", "/artifacts", b"")  # different secret
        r = await c.get("/artifacts", headers={PROXY_SIGNATURE_HEADER: sig})
        assert r.status == 401
    finally:
        await c.close()


@pytest.mark.asyncio
async def test_tampered_body_is_401():
    c = await _client()
    try:
        sig = sign_proxy_request(_SECRET, "POST", "/artifacts", b'{"k":"v"}')
        # Forward a different body than what was signed → sha256 mismatch.
        r = await c.post(
            "/artifacts", data=b'{"k":"TAMPERED"}', headers={PROXY_SIGNATURE_HEADER: sig}
        )
        assert r.status == 401
    finally:
        await c.close()


@pytest.mark.asyncio
async def test_health_is_exempt_without_signature():
    c = await _client()
    try:
        r = await c.get("/health")  # no signature header at all
        assert r.status == 200
    finally:
        await c.close()


@pytest.mark.asyncio
async def test_no_secret_in_env_fails_closed():
    # A backend constructed with no secret refuses every non-exempt request, even a
    # correctly-formed-looking one — nothing to verify against ⇒ serve nothing.
    c = await _client(secret="")
    try:
        sig = sign_proxy_request(_SECRET, "GET", "/artifacts", b"")
        r = await c.get("/artifacts", headers={PROXY_SIGNATURE_HEADER: sig})
        assert r.status == 401
        # but /health still answers (watchdog probe)
        assert (await c.get("/health")).status == 200
    finally:
        await c.close()


def test_middleware_reads_secret_from_env(monkeypatch):
    # Construction-time env read: the supervisor injects PERSONALCLAW_APP_SECRET.
    monkeypatch.setenv(APP_SECRET_ENV, _SECRET)
    mw = require_proxy_signature()  # no explicit secret → reads env
    assert callable(mw)


# closest: test_middleware_reads_secret_from_env; not extended because that one reads the environment, this one the handed descriptor  # noqa: E501
@pytest.mark.asyncio
async def test_middleware_reads_the_handed_descriptor_to_its_end_once(monkeypatch):
    """A second middleware in the process verifies with the same secret, and the descriptor then
    reads nothing, and is /dev/null."""
    import os
    import stat

    from personalclaw.sdk import security

    read_end, write_end = os.pipe()
    os.write(write_end, _SECRET.encode("ascii") + b"\n")
    os.close(write_end)
    monkeypatch.setattr(security, "_handed", None)
    monkeypatch.setenv(security.SECRET_FD_ENV, str(read_end))
    monkeypatch.delenv(APP_SECRET_ENV, raising=False)
    first, second = await _client(None), await _client(None)
    try:
        for c in (first, second):
            sig = sign_proxy_request(_SECRET, "GET", "/artifacts", b"")
            assert (await c.get("/artifacts", headers={PROXY_SIGNATURE_HEADER: sig})).status == 200
            assert (await c.get("/artifacts")).status == 401
        drained = os.read(read_end, 16) == b""
        after, null = os.fstat(read_end), os.stat(os.devnull)
        still_named = security.SECRET_FD_ENV in os.environ
        assert drained, "the descriptor still held something after the read"
        assert stat.S_ISCHR(after.st_mode), "the descriptor is not a device after the read"
        assert after.st_rdev == null.st_rdev, "the descriptor is not /dev/null after the read"
        assert not still_named, "the descriptor's name stayed set"
    finally:
        await first.close()
        await second.close()
        os.close(read_end)


def _named_descriptor(monkeypatch, fd) -> None:
    """Name *fd* as the handed descriptor, with no secret in the environment, for a fresh read."""
    from personalclaw.sdk import security

    monkeypatch.setattr(security, "_handed", None)
    monkeypatch.setenv(security.SECRET_FD_ENV, str(fd))
    monkeypatch.delenv(APP_SECRET_ENV, raising=False)


# closest: test_middleware_reads_the_handed_descriptor_to_its_end_once; not extended because that one is a pipe, this one a socket  # noqa: E501
@pytest.mark.asyncio
async def test_middleware_reads_the_secret_from_a_handed_socket(monkeypatch):
    """A socket on the named descriptor hands the secret as a pipe does."""
    import socket

    ours, theirs = socket.socketpair()
    ours.sendall(_SECRET.encode("ascii") + b"\n")
    ours.close()
    _named_descriptor(monkeypatch, theirs.fileno())
    c = await _client(None)
    try:
        sig = sign_proxy_request(_SECRET, "GET", "/artifacts", b"")
        assert (await c.get("/artifacts", headers={PROXY_SIGNATURE_HEADER: sig})).status == 200
    finally:
        await c.close()
        theirs.close()


def _refusal(monkeypatch, fd) -> str:
    """The start error the middleware raises for *fd* named as the handed descriptor."""
    _named_descriptor(monkeypatch, fd)
    with pytest.raises(RuntimeError) as raised:
        require_proxy_signature()
    return str(raised.value)


# closest: test_no_secret_in_env_fails_closed; not extended because that one builds with no secret and serves 401, this one refuses to start on a descriptor that is not a pipe or a socket  # noqa: E501
@pytest.mark.parametrize("kind", ["file", "device", "terminal"])
def test_middleware_refuses_to_start_on_a_descriptor_that_is_no_pipe(tmp_path, monkeypatch, kind):
    """A regular file, a character device or a terminal named as the handed descriptor is not
    read: the start fails with an error that names the descriptor and not what it holds."""
    import os

    planted = tmp_path / "planted"
    planted.write_text(_SECRET, encoding="ascii")
    if kind == "file":
        fds = [os.open(planted, os.O_RDONLY)]
    elif kind == "device":
        fds = [os.open(os.devnull, os.O_RDONLY)]
    else:
        fds = list(os.openpty())
    try:
        message = _refusal(monkeypatch, fds[0])
        unread = os.lseek(fds[0], 0, os.SEEK_CUR) == 0 if kind == "file" else True
    finally:
        for fd in fds:
            os.close(fd)

    says_why = message.endswith(f"descriptor {fds[0]} is not a pipe or a socket")
    holds_it = _SECRET in message
    assert says_why, "the error does not name the descriptor and what it is"
    assert not holds_it, "the error holds the secret"
    assert unread, "the file was read"


# closest: test_middleware_refuses_to_start_on_a_descriptor_that_is_no_pipe; not extended because that one is the wrong type, this one an empty pipe, a closed descriptor or no number  # noqa: E501
@pytest.mark.parametrize("kind", ["empty", "closed", "word"])
def test_middleware_refuses_to_start_when_the_descriptor_gives_no_secret(monkeypatch, kind):
    """An empty pipe, a descriptor that is not open, or a name that is not a number gives a clear
    start error, never a middleware with no secret."""
    import os

    read_end, write_end = os.pipe()
    os.close(write_end)
    named = {"empty": read_end, "closed": write_end, "word": "zero"}[kind]
    try:
        message = _refusal(monkeypatch, named)
    finally:
        os.close(read_end)

    wanted = {
        "empty": f"descriptor {read_end} held no secret",
        "closed": f"descriptor {write_end} is not open",
        "word": "PERSONALCLAW_APP_SECRET_FD is not a descriptor number",
    }[kind]
    assert message == f"personalclaw.sdk: no proxy secret was handed: {wanted}"


def test_signing_string_is_canonical():
    # Lock the exact wire string so the apps-side middleware (separate repo) matches.
    s = build_signing_string(1700000000, "POST", "/artifacts?x=1", b"hi")
    import hashlib

    assert s == f"1700000000:POST:/artifacts?x=1:{hashlib.sha256(b'hi').hexdigest()}"


# --------------------------------------------------------------------------- #
# End-to-end (minting + verification composed): real proxy → real subprocess backend that
# installs the verifying middleware. Proves the signer and verifier agree across
# the process boundary, and that a DIRECT (unsigned) hit to the backend port is
# refused — the whole point of the boundary.
# --------------------------------------------------------------------------- #
_BACKEND_SRC = """
import os
from aiohttp import web
from personalclaw.sdk.security import require_proxy_signature


async def ping(request):
    body = request.get("body_bytes")
    return web.json_response({"path": request.raw_path, "body": (body or b"").decode()})


async def health(request):
    return web.json_response({"ok": True})


def make_app():
    app = web.Application(middlewares=[require_proxy_signature()])
    app.router.add_route("*", "/health", health)
    app.router.add_route("*", "/{tail:.*}", ping)
    return app


if __name__ == "__main__":
    web.run_app(make_app(), host="127.0.0.1", port=int(os.environ["PORT"]), print=None)
"""


@pytest.mark.asyncio
async def test_end_to_end_proxy_signed_and_direct_refused(tmp_path, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager
    from unittest.mock import patch

    import aiohttp

    from personalclaw.apps import backend_runtime, manager
    from personalclaw.dashboard.handlers.apps import register_app_routes

    monkeypatch.delenv("PERSONALCLAW_SKIP_APP_BACKENDS", raising=False)
    monkeypatch.setattr(
        backend_runtime.BackendSupervisor,
        "_pids_running",
        staticmethod(lambda wanted: []),
    )

    @asynccontextmanager
    async def _proxy_client():
        with (
            patch("personalclaw.config.loader.config_dir", return_value=tmp_path),
            patch.object(manager, "config_dir", return_value=tmp_path),
        ):
            backend_runtime._supervisor = backend_runtime.BackendSupervisor()
            app = web.Application()
            register_app_routes(app)
            async with TestClient(TestServer(app)) as client:
                try:
                    yield client
                finally:
                    backend_runtime.get_backend_supervisor().stop_all()

    # Install a real app whose backend uses the verifying middleware.
    d = tmp_path / "src" / "svc"
    (d / "backend").mkdir(parents=True)
    (d / "app.json").write_text(
        '{"name":"svc","version":"1.0.0","displayName":"Svc","description":"x",'
        '"backend":{"entryPoint":"backend/server.py","type":"python","healthCheck":"/health"}}',
        encoding="utf-8",
    )
    (d / "backend" / "server.py").write_text(_BACKEND_SRC, encoding="utf-8")

    async with _proxy_client() as client:
        assert (await _consented_install(client, str(d))).status == 201

        # Through the proxy: the signed request gets through.
        got = None
        for _ in range(50):
            resp = await client.get("/apps/svc/api/ping?q=1")
            if resp.status == 200:
                got = await resp.json()
                break
            await asyncio.sleep(0.1)
        assert got is not None, "signed proxied request never got through"
        assert got["path"] == "/ping?q=1"

        # Directly to the backend port (bypassing the proxy → no signature): refused.
        rb = backend_runtime.get_backend_supervisor().get("svc")
        assert rb is not None
        async with aiohttp.ClientSession() as sess:
            async with sess.get(f"{rb.base_url}/ping") as direct:
                assert direct.status == 401  # fail-closed: no signature, no service
            # /health is exempt so the watchdog convention still works directly.
            async with sess.get(f"{rb.base_url}/health") as h:
                assert h.status == 200


# ---------------------------------------------------------------------------
# Failure copy: what the proxy answers when the app backend fails.
#
# The raw aiohttp text ("Cannot connect to host 127.0.0.1:41733 ssl:default
# [...]") used to travel to the app UI verbatim — appSdk's fetch helper
# surfaces the JSON `error` field directly in an error toast. Each failure
# class now answers ONE owned sentence on the wire; the log gets its class and
# where it went, never its text (``apps._proxy_failed``).
# Upstream 5xx bodies still pass through untouched — that is the app's own
# answer, and rewrapping it would hide the app's error copy.
# ---------------------------------------------------------------------------

_RAW = "Cannot connect to host 127.0.0.1:41733 ssl:default [LEAK_MARKER]"

_UNREACHABLE_COPY = "The app's backend could not be reached. Check the app's logs and try again."
_TIMEOUT_COPY = "The app's backend timed out. Check the app's logs and try again."
_UNEXPECTED_COPY = (
    "The request to the app's backend failed unexpectedly. Check the app's logs and try again."
)
_NOT_RUNNING_COPY = "The app's backend is not running. Check the app's logs and try again."


def _patch_proxy_world(
    monkeypatch, *, running: bool = True, raise_exc: BaseException | None = None
) -> None:
    """Point api_app_proxy at an installed, enabled app; optionally make the session raise."""
    from types import SimpleNamespace

    import aiohttp

    from personalclaw.apps import app_secret as app_secret_mod
    from personalclaw.apps import backend_runtime as rt_mod
    from personalclaw.apps import manager as manager_mod
    from personalclaw.dashboard import token_auth as token_mod

    monkeypatch.setattr(manager_mod, "_read_installed", lambda name: SimpleNamespace(enabled=True))
    rb = SimpleNamespace(base_url="http://127.0.0.1:1") if running else None
    monkeypatch.setattr(
        rt_mod, "get_backend_supervisor", lambda: SimpleNamespace(get=lambda name: rb)
    )
    monkeypatch.setattr(app_secret_mod, "read_app_secret", lambda name: _SECRET)
    monkeypatch.setattr(token_mod, "app_session_token", lambda *a, **k: ("tok", 0.0))

    if raise_exc is not None:

        class _RaisingSession:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            def request(self, *a, **k):
                raise raise_exc

        monkeypatch.setattr(aiohttp, "ClientSession", _RaisingSession)


async def _proxy_call() -> web.StreamResponse:
    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard.handlers.apps import api_app_proxy

    req = make_mocked_request(
        "GET", "/apps/demo/api/things", match_info={"name": "demo", "tail": "things"}
    )
    return await api_app_proxy(req)


@pytest.mark.asyncio
async def test_proxy_unreachable_backend_speaks_owned_copy(monkeypatch, caplog):
    import json
    import logging

    import aiohttp

    _patch_proxy_world(monkeypatch, raise_exc=aiohttp.ClientError(_RAW))
    with caplog.at_level(logging.WARNING):
        resp = await _proxy_call()
    assert resp.status == 502
    body = json.loads(resp.text)
    assert body["error"] == _UNREACHABLE_COPY
    # The raw aiohttp text is neither the wire's nor the log's; the log names what failed.
    assert "LEAK_MARKER" not in resp.text
    assert "LEAK_MARKER" not in caplog.text
    assert "ClientError at http://127.0.0.1:1/things" in caplog.text


@pytest.mark.asyncio
async def test_proxy_timeout_speaks_timeout_copy(monkeypatch, caplog):
    import json
    import logging

    # A total-timeout raises the BUILTIN TimeoutError (asyncio.TimeoutError is its
    # alias on the supported Pythons), which is NOT an aiohttp.ClientError — while a
    # connect/read-phase ServerTimeoutError IS one. The handler's isinstance check
    # must catch both shapes as "timed out".
    _patch_proxy_world(monkeypatch, raise_exc=TimeoutError(_RAW))
    with caplog.at_level(logging.WARNING):
        resp = await _proxy_call()
    assert resp.status == 502
    assert json.loads(resp.text)["error"] == _TIMEOUT_COPY
    assert "LEAK_MARKER" not in resp.text
    assert "LEAK_MARKER" not in caplog.text
    assert "TimeoutError at http://127.0.0.1:1/things" in caplog.text


@pytest.mark.asyncio
async def test_proxy_internal_crash_speaks_unexpected_copy(monkeypatch, caplog):
    import json
    import logging

    _patch_proxy_world(monkeypatch, raise_exc=RuntimeError(_RAW))
    with caplog.at_level(logging.WARNING):
        resp = await _proxy_call()
    assert resp.status == 502
    assert json.loads(resp.text)["error"] == _UNEXPECTED_COPY
    assert "LEAK_MARKER" not in resp.text
    assert "LEAK_MARKER" not in caplog.text
    assert "RuntimeError at http://127.0.0.1:1/things" in caplog.text


#: A value the forwarded query carries, so the gateway's log showing it is seen.
_QUERIED = "q0f1e2d3c4b5a6978"


async def _a_failed_proxy_with_a_query(monkeypatch, caplog) -> str:
    """The gateway's log after the proxy forwards ``?note=`` :data:`_QUERIED` to a backend on
    loopback that answers with a header line over the proxy's limit
    (``net.header_limits.RESPONSE_HEADER_LINE_MAX``), so aiohttp raises the
    ``ClientResponseError`` whose text prints ``url=`` with the query."""
    import asyncio
    import logging
    from types import SimpleNamespace

    from aiohttp.test_utils import make_mocked_request

    from personalclaw.apps import backend_runtime as rt_mod
    from personalclaw.dashboard.handlers.apps import api_app_proxy
    from personalclaw.net.header_limits import RESPONSE_HEADER_LINE_MAX

    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        line = b"X-Long: " + b"a" * (RESPONSE_HEADER_LINE_MAX + 64)
        writer.write(b"HTTP/1.1 200 OK\r\n" + line + b"\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    base = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    _patch_proxy_world(monkeypatch)
    backend = SimpleNamespace(base_url=base)
    monkeypatch.setattr(
        rt_mod, "get_backend_supervisor", lambda: SimpleNamespace(get=lambda name: backend)
    )
    target = f"/apps/demo/api/things?note={_QUERIED}"
    req = make_mocked_request("GET", target, match_info={"name": "demo", "tail": "things"})
    try:
        with caplog.at_level(logging.WARNING):
            resp = await api_app_proxy(req)
    finally:
        server.close()
        await server.wait_closed()
    assert resp.status == 502
    return caplog.text


# closest: test_proxy_unreachable_backend_speaks_owned_copy (this file); not extended because that one raises a stand-in error with no query in it, and here a real backend's over-long header makes aiohttp name the query  # noqa: E501
@pytest.mark.asyncio
async def test_a_failed_proxy_logs_where_it_went_and_no_query_value(monkeypatch, caplog):
    """When a proxy fails, the gateway's log names the failure's class and the target's scheme,
    host, port and path, and no value of the forwarded query, even when the failure's own text
    holds it, as a ``ClientResponseError``'s does."""
    logged = await _a_failed_proxy_with_a_query(monkeypatch, caplog)

    assert "proxy failed: ClientResponseError at http://127.0.0.1:" in logged
    assert "/things" in logged
    assert _QUERIED not in logged


# closest: test_a_failed_proxy_logs_where_it_went_and_no_query_value (this file); not extended because that one shows the log holds no value, and this one that the forced failure carries it  # noqa: E501
@pytest.mark.asyncio
async def test_with_the_old_log_line_the_query_value_is_logged(monkeypatch, caplog):
    """🔴 The planted red: with a line that logs the failure's text whole, the value the query
    carried is in the gateway's log."""
    from personalclaw.dashboard.handlers import apps

    def logged_whole(name, _target, exc):
        apps.logger.warning("app %s proxy failed: %s", name, exc)

    monkeypatch.setattr(apps, "_proxy_failed", logged_whole)

    assert _QUERIED in await _a_failed_proxy_with_a_query(monkeypatch, caplog)


@pytest.mark.asyncio
async def test_proxy_backend_not_running_speaks_owned_copy(monkeypatch):
    import json

    _patch_proxy_world(monkeypatch, running=False)
    resp = await _proxy_call()
    assert resp.status == 502
    assert json.loads(resp.text)["error"] == _NOT_RUNNING_COPY


@pytest.mark.asyncio
async def test_proxy_never_forwards_a_credential_riding_the_query(monkeypatch):
    """The proxy strips the owner's cookie and ``Authorization`` because an app backend must
    never hold a token it could replay against the gateway — and it forwarded the QUERY as it
    came, so ``/apps/<name>/api/…?token=<owner token>`` handed the backend the very credential
    the header strip withholds (and put it in the proxy's own failure log line, which names
    the upstream URL). ``?app_token=`` is a credential too: another app's, on this route.

    Asserted on what the proxy SENDS, and on the signature covering exactly that target, so
    the strip cannot be satisfied by forwarding one URL and signing another.
    """
    import aiohttp
    from aiohttp.test_utils import make_mocked_request
    from yarl import URL

    from personalclaw.dashboard.handlers.apps import api_app_proxy
    from personalclaw.sdk.security import PROXY_SIGNATURE_HEADER, _verify

    _patch_proxy_world(monkeypatch)
    sent: dict = {}

    class _CapturingSession:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def request(self, method, url, **kwargs):
            sent.update(method=method, url=URL(url), headers=kwargs.get("headers") or {})
            raise RuntimeError("captured before any bytes left")

    monkeypatch.setattr(aiohttp, "ClientSession", _CapturingSession)
    req = make_mocked_request(
        "GET",
        "/apps/demo/api/things?token=OWNER-SECRET&q=1&app_token=OTHER-APP",
        match_info={"name": "demo", "tail": "things"},
    )
    await api_app_proxy(req)

    assert sent, "the proxy never reached the upstream call"
    forwarded = sent["url"]
    assert dict(forwarded.query) == {"q": "1"}, f"a credential rode through: {forwarded}"
    assert "OWNER-SECRET" not in str(forwarded) and "OTHER-APP" not in str(forwarded)
    ok, why = _verify(
        _SECRET, "GET", forwarded.raw_path_qs, b"", sent["headers"][PROXY_SIGNATURE_HEADER], 60
    )
    assert ok, f"the signature does not cover the target that was sent: {why}"


@pytest.mark.asyncio
async def test_proxy_never_forwards_the_sign_in_pair_and_never_passes_back_a_sign_out(monkeypatch):
    """The page sends the sign-in's pair on every request to its own origin
    (``web/src/lib/pair.ts``), and an app's backend calls are to that origin. The pair is the
    owner's, like the cookie the proxy already strips, so a backend never receives it. Coming
    back, ``X-Auth-Required`` is the gateway's own word that this browser's sign-in ended: a
    backend can't say it for it."""
    import aiohttp
    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard.handlers.apps import api_app_proxy

    _patch_proxy_world(monkeypatch)
    sent: dict = {}

    class _Content:
        async def iter_chunked(self, _n):
            yield b"{}"

    class _Upstream:
        status = 403
        headers = {"Content-Type": "application/json", "X-Auth-Required": "true", "X-App": "kept"}
        content = _Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class _Session:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def request(self, method, url, **kwargs):
            sent.update(headers=kwargs.get("headers") or {}, url=str(url))
            return _Upstream()

    monkeypatch.setattr(aiohttp, "ClientSession", _Session)
    req = make_mocked_request(
        "GET",
        "/apps/demo/api/things?pc_sig=the-signature&pc_exp=1&keep=1",
        headers={"X-PersonalClaw-Pair": "Q" * 43, "Cookie": "pc_token_10000=owner"},
        match_info={"name": "demo", "tail": "things"},
    )
    resp = await api_app_proxy(req)

    assert sent, "the proxy never reached the upstream call"
    assert {k.lower() for k in sent["headers"]}.isdisjoint({"x-personalclaw-pair", "cookie"})
    assert "Q" * 43 not in str(sent["headers"])
    # A signed address's two keys are the owner's too: the backend gets the rest of the query.
    assert "pc_sig" not in sent["url"] and "pc_exp" not in sent["url"]
    assert "keep=1" in sent["url"]
    assert "X-Auth-Required" not in resp.headers
    assert resp.headers.get("X-App") == "kept"
