"""A multi-device owner is never silently signed out, and every sign-in is listed.

Measured on main before this change: the gateway kept FIVE live sessions in total and minted every
token into the same pool — the startup link, the harness token, a password sign-in, a paired
phone, every ``personalclaw token``, every ``personalclaw run``, and an app-scoped token for every
request an app's backend proxied. The sixth mint silently signed out the least recently used
session, wherever it was: three ``personalclaw token`` calls signed the owner's browser AND their
paired phone out, and both then read ``403 {"error": "token superseded"}`` — no sentence, and a
Settings → Devices that listed only paired phones, so the evicted browser was never even visible.

These tests drive the real middleware and routes with one cookie jar per device, the way the
persona uses the gateway: a desktop browser, a second browser, a paired phone, the CLI and a
script that mints tokens. They assert what each device SEES, not how the store is laid out.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import json
import logging
import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer, make_mocked_request
from browser_sign_in import handed_pair, shell
from fresh_interpreter import measure

from personalclaw.auth import credentials as creds
from personalclaw.auth import pairing
from personalclaw.dashboard import session_store as ss
from personalclaw.dashboard import token_auth
from personalclaw.dashboard.handlers import auth as auth_h
from personalclaw.dashboard.handlers import core as core_h
from personalclaw.dashboard.handlers import devices as devices_h
from personalclaw.dashboard.pair_refusals import MIN_DESKTOP_VERSION
from personalclaw.dashboard.sign_in_pair import PAIR_HEADER

PORT = 10000
SECRET = "synthetic-local-secret"
COOKIE = f"pc_token_{PORT}"
PASSWORD = "correct-horse-battery-staple"

#: The decided limit for each kind of sign-in (browsers, paired devices, tokens). Stated here as a
#: number, not read from the code, so the test says what the owner was promised.
LIMIT = 20

CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/140.0.0.0 Safari/537.36"
)
FIREFOX = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.0; rv:140.0) Gecko/20100101 Firefox/140.0"
IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
CURL = "curl/8.7.1"

#: The owner's consent to "Sign out all other devices" — what the panel sends from its dialog.
CONFIRM = {"confirm": True}


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    """Every store this surface touches lives in *tmp_path*; the last-seen throttle is off.

    The throttle is a write-rate knob (one stamp per device per minute). These tests run a
    device's whole day in a second, so with it on, "least recently used" would be decided by a
    stamp up to a minute stale — the behaviour under test is the ordering, not the knob.
    """
    import personalclaw.config.loader as loader

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(pairing, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(creds, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(ss, "config_dir", lambda: tmp_path, raising=False)
    monkeypatch.setattr(ss, "LAST_SEEN_THROTTLE_SECS", 0.0)
    monkeypatch.setattr(token_auth, "_OWED_ENDINGS", {})
    (tmp_path / "config.json").write_text(json.dumps({"auth": {}}), encoding="utf-8")
    token_auth.use_persistent_secret()
    token_auth.revoke_all_sessions()
    auth_h.reset_lockouts()
    _ANSWERS.clear()
    yield tmp_path
    token_auth.revoke_all_sessions()
    auth_h.reset_lockouts()
    # No answer a browser or device gets names the home. Its folder's name is unique to this
    # test, so it is the marker, whatever part of the path an answer would carry.
    marker = tmp_path.name.encode()
    named = [
        (path, status)
        for path, status, this_machine, body in _ANSWERS
        if marker in body and not _may_name_the_home(path, status, _code(body), this_machine)
    ]
    _ANSWERS.clear()
    assert not named, f"an answer named the home's path: {named}"


@pytest.fixture()
def sel_events(monkeypatch) -> list[dict[str, Any]]:
    """Every SEL row, through the one ``sel()`` accessor every writer calls."""
    import personalclaw.sel as sel_mod
    from personalclaw.dashboard import token_auth as ta

    events: list[dict[str, Any]] = []
    recorder = MagicMock()
    recorder.log_api_access.side_effect = lambda **kw: events.append(kw)
    monkeypatch.setattr(sel_mod, "sel", lambda: recorder)
    monkeypatch.setattr(ta, "_sel_fn", lambda: recorder)
    return events


async def _status(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "user": request.get("user", "")})


_page = shell

#: Every answer this module's gateway gave in the running test, as (request path, status, whether
#: this machine asked, body), for the check `_isolated` makes when the test ends.
_ANSWERS: list[tuple[str, int, bool, bytes]] = []

#: Why an answer may name the home: it relays a provider's own words, or by design.
_RELAYED_WORDS = "it relays the provider's own words"
_LOCAL_BY_DESIGN = "local door by design: loopback plus the local secret"

#: Every answer the rail lets name the home, as (request path, status, error code, why), and no
#: other. Two relay the speech provider's own cause (credentials redacted), which can name a file
#: in the home; the fix that folds the home into ~ removes both from this list. One is the token
#: door's refusal on an unread store, which names the store's path to this machine only.
_MAY_NAME_THE_HOME: dict[str, tuple[str, int, str, str]] = {
    "the microphone's unavailable answer": (
        "/api/stt/transcribe",
        503,
        "stt_unavailable",
        _RELAYED_WORDS,
    ),
    # It answers no code: the provider's words alone.
    "the microphone's provider failure": (
        "/api/stt/transcribe",
        502,
        "",
        _RELAYED_WORDS,
    ),
    "the token door's unread store": (
        "/api/token/local",
        503,
        "session_store_unread",
        _LOCAL_BY_DESIGN,
    ),
}


def _code(body: bytes) -> str:
    """The answer's error code, in either shape the routes give it, or "" when it has none."""
    try:
        said = json.loads(body)
    except ValueError:
        return ""
    if not isinstance(said, dict):
        return ""
    error = said.get("error")
    code = error.get("code") if isinstance(error, dict) else said.get("code")
    return code if isinstance(code, str) else ""


def _may_name_the_home(path: str, status: int, code: str, this_machine: bool) -> bool:
    """Whether `_MAY_NAME_THE_HOME` lets this answer name the home: the local door only when this
    machine asked (loopback and the local secret), the others until their fix."""
    allowed = {entry[:3]: entry[3] for entry in _MAY_NAME_THE_HOME.values()}
    why = allowed.get((path, status, code))
    return why == _RELAYED_WORDS or (why == _LOCAL_BY_DESIGN and this_machine)


def _this_machine_asked(request: web.Request) -> bool:
    """Loopback and the local secret, judged the way the token door judges them."""
    import personalclaw.dashboard.handlers as handlers

    expected = str(request.app.get("local_secret", "") or "")
    given = request.headers.get("X-Local-Secret", "")
    return handlers.is_loopback(request.remote or "") and bool(expected) and given == expected


@web.middleware
async def _keep_answers(request: web.Request, handler: Any) -> web.StreamResponse:
    """Keeps each answer's body. Outermost, so it sees the token middleware's refusals too."""
    this_machine = _this_machine_asked(request)
    try:
        resp = await handler(request)
    except web.HTTPException as exc:
        _ANSWERS.append((request.path, exc.status, this_machine, (exc.text or "").encode()))
        raise
    if isinstance(resp, web.Response) and isinstance(resp.body, (bytes, bytearray)):
        _ANSWERS.append((request.path, resp.status, this_machine, bytes(resp.body)))
    return resp


def _gateway_app(port: int = PORT) -> web.Application:
    """The real token middleware in front of the real sign-in, token and device routes, on a
    gateway started on *port* (0: a port the system picks, as ``--port auto`` starts one)."""
    app = web.Application(middlewares=[_keep_answers, token_auth.token_auth_middleware(port=port)])
    app["port"] = port
    app["local_secret"] = SECRET
    app["allowed_origins"] = {f"http://localhost:{port}"}
    app.router.add_get("/", _page)
    app.router.add_get("/api/status", _status)
    app.router.add_get("/api/token/local", core_h.api_token_local)
    app.router.add_post("/api/logout", core_h.api_logout)
    app.router.add_get("/login", auth_h.login_page)
    app.router.add_post("/api/auth/login", auth_h.api_auth_login)
    app.router.add_post("/api/auth/logout", auth_h.api_auth_logout)
    devices_h.register_device_routes(app)
    return app


class Device:
    """One device: its own cookie jar and its own User-Agent, like a real browser or phone, and
    the pair its page keeps (``sign_in_pair``): taken from the sign-in that hands it over (the
    ``?token=`` document's scrub script, a sign-in's answer, the exchange's header) and sent with
    every request, as ``web/src/lib/pair.ts`` sends it."""

    def __init__(self, server: TestServer, user_agent: str) -> None:
        self.server = server
        self.user_agent = user_agent
        self.pair = ""
        self.http = aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True), headers={"User-Agent": user_agent}
        )

    def _sent(self, kw: dict[str, Any]) -> dict[str, Any]:
        if self.pair:
            kw["headers"] = {PAIR_HEADER: self.pair, **(kw.get("headers") or {})}
        return kw

    async def _kept(self, resp: aiohttp.ClientResponse) -> aiohttp.ClientResponse:
        handed = handed_pair(resp.headers, resp.content_type, await resp.read())
        if handed:
            self.pair = handed
        return resp

    async def get(self, path: str, **kw: Any) -> aiohttp.ClientResponse:
        resp = await self.http.get(
            self.server.make_url(path), allow_redirects=False, **self._sent(kw)
        )
        return await self._kept(resp)

    async def post(self, path: str, body: Any = None, **kw: Any) -> aiohttp.ClientResponse:
        resp = await self.http.post(
            self.server.make_url(path), json=body if body is not None else {}, **self._sent(kw)
        )
        return await self._kept(resp)

    async def signed_in(self) -> bool:
        return (await self.get("/api/status")).status == 200


class Gateway:
    """A running gateway plus the ways the persona gets a device into it."""

    def __init__(self, port: int = PORT) -> None:
        self.server = TestServer(_gateway_app(port))
        self.devices: list[Device] = []

    async def __aenter__(self) -> "Gateway":
        await self.server.start_server()
        return self

    async def __aexit__(self, *exc: object) -> None:
        for device in self.devices:
            await device.http.close()
        await self.server.close()

    def device(self, user_agent: str) -> Device:
        device = Device(self.server, user_agent)
        self.devices.append(device)
        return device

    async def mint_token(self, *, user_agent: str = CURL, query: str = "") -> str:
        """What `personalclaw token`, `personalclaw run` and a script all do: /api/token/local."""
        async with aiohttp.ClientSession(headers={"User-Agent": user_agent}) as http:
            resp = await http.get(
                self.server.make_url(f"/api/token/local{query}"), headers={"X-Local-Secret": SECRET}
            )
            assert resp.status == 200, await resp.text()
            return (await resp.json())["token"]

    async def token_response(self, query: str = "") -> dict[str, Any]:
        async with aiohttp.ClientSession(headers={"User-Agent": CURL}) as http:
            resp = await http.get(
                self.server.make_url(f"/api/token/local{query}"), headers={"X-Local-Secret": SECRET}
            )
            assert resp.status == 200, await resp.text()
            return await resp.json()

    async def sign_in_with_link(self, device: Device, token: str | None = None) -> str:
        """Open a `personalclaw token` link in *device*, the way the 403 gate tells you to."""
        token = token or await self.mint_token()
        resp = await device.get(f"/?token={token}")
        assert resp.status == 200, await resp.text()
        return token

    async def pair(self, phone: Device, *, using: Device) -> str:
        """Settings → Devices → Pair a device on *using*; the phone redeems the code."""
        start = await using.post("/api/devices/pair/start")
        assert start.status == 200, await start.text()
        code = (await start.json())["code"]
        done = await phone.post("/api/devices/pair/complete", {"code": code})
        assert done.status == 200, await done.text()
        return (await done.json())["device_id"]

    async def bearer_status(self, token: str, *, user_agent: str = CURL) -> int:
        async with aiohttp.ClientSession(headers={"User-Agent": user_agent}) as http:
            resp = await http.get(
                self.server.make_url("/api/status"), headers={"Authorization": f"Bearer {token}"}
            )
            return resp.status


def _startup_link() -> str:
    """The link the gateway prints, and opens, when it starts."""
    return token_auth.mint_session("local-startup", 3600, issuer=ss.ISSUER_STARTUP).token


def _cookie_nonce(device: Device) -> str:
    """The session *device*'s cookie holds: its own sign-in, never the link it opened."""
    held = [c.value for c in device.http.cookie_jar if c.key == COOKIE and c.value]
    assert held, "the device holds no session cookie"
    return token_auth.token_nonce(held[0])


async def _refusal(device: Device, path: str = "/api/status") -> dict[str, Any]:
    """The refusal *device* reads, asserted to be a signed-out answer the SPA can recognise."""
    resp = await device.get(path)
    assert resp.status == 403, f"expected a refusal, got {resp.status}"
    assert resp.headers.get("X-Auth-Required") == "true"
    body = await resp.json()
    assert isinstance(body.get("error"), dict), f"a bare refusal, no sentence: {body}"
    return body["error"]


def _without_time(error: dict[str, Any]) -> dict[str, Any]:
    """A refusal minus its clock: two refusals of the same kind differ only in ``detail.at``."""
    detail = {k: v for k, v in (error.get("detail") or {}).items() if k != "at"}
    return {**error, "detail": detail}


def _signed(**claims: Any) -> tuple[str, str]:
    """A token this gateway's key really signed, with exactly *claims* — for the states only time
    produces (a link past its window) — and its session recorded as live."""
    now = time.time()
    payload = {
        "sub": "local-app",
        "exp": now + 3600,
        "session_exp": now + 7 * 86400,
        "iat": now,
        "nonce": f"n{time.monotonic_ns()}",
        **claims,
    }
    raw = json.dumps(payload).encode()
    token = f"{token_auth._b64url_encode(raw)}.{token_auth._sign(raw)}"
    ss.remember_session(payload["nonce"], payload["session_exp"], issuer=ss.ISSUER_TOKEN)
    return token, payload["nonce"]


# ── Nobody normal is signed out ─────────────────────────────────────────


@pytest.mark.asyncio
async def test_script_and_cli_tokens_never_sign_out_a_browser_or_a_phone() -> None:
    """THE measured bug: three `personalclaw token` calls signed out a browser and a phone."""
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)

        for _ in range(3 * LIMIT):  # the CLI and a script, minting through a long day
            await gw.mint_token()

        assert await browser_a.signed_in(), "the owner's browser was signed out by script tokens"
        assert await phone.signed_in(), "the paired phone was signed out by script tokens"
        assert await browser_b.signed_in(), "the second browser was signed out by script tokens"


@pytest.mark.asyncio
async def test_app_tokens_never_sign_out_the_owner() -> None:
    """An app's backend got a fresh app-scoped token on every proxied request, in the same pool."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser)

        for _ in range(5 * LIMIT):
            token_auth.generate_token("owner", ttl_seconds=3600, app="notes")

        assert await browser.signed_in(), "app tokens signed the owner's browser out"
        assert await phone.signed_in(), "app tokens signed the owner's phone out"


@pytest.mark.asyncio
async def test_after_a_restart_the_limits_count_what_is_on_disk() -> None:
    """The old limit lived in memory, so after a restart it counted only what that process had
    Every token minted before the restart was invisible to it and stayed live on top of
    the limit, so the bound that justified the limit did not survive a reboot."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser)
        before = [await gw.mint_token() for _ in range(LIMIT)]

        token_auth._state.clear_all()  # the in-memory half of a restart; the disk is intact

        after = [await gw.mint_token() for _ in range(LIMIT)]
        live = [t for t in before + after if await gw.bearer_status(t) == 200]
        assert live == after, f"{len(live)} tokens are live after a restart; the limit is {LIMIT}"
        assert await browser.signed_in()
        assert await phone.signed_in()


# ── The security rationale still holds: each kind stays bounded ─────────


@pytest.mark.asyncio
async def test_each_kind_stays_bounded_and_the_idle_token_goes_first() -> None:
    """Why there was a limit at all: a token pasted into a terminal should not stay live forever
    just because newer ones keep being minted. That still holds, within each kind."""
    async with Gateway() as gw:
        active = await gw.mint_token()
        minted = []
        for _ in range(LIMIT + 10):
            minted.append(await gw.mint_token())
            assert await gw.bearer_status(active) == 200, "a token in use was signed out"

        live = [t for t in minted if await gw.bearer_status(t) == 200]
        assert len(live) + 1 == LIMIT, f"{len(live) + 1} tokens are live, the limit is {LIMIT}"
        assert live == minted[-(LIMIT - 1) :], "the idle, oldest tokens must be the ones that go"
    assert ss.POOL_CAPS[ss.POOL_TOKEN] == LIMIT


@pytest.mark.asyncio
async def test_the_browser_signed_out_by_the_limit_is_told_why() -> None:
    async with Gateway() as gw:
        first = gw.device(CHROME)
        await gw.sign_in_with_link(first)
        for _ in range(LIMIT):
            await gw.sign_in_with_link(gw.device(FIREFOX))

        error = await _refusal(first)
        assert error["code"] == "session_signed_out"
        assert error["detail"]["reason"] == "limit"
        assert f"more than {LIMIT} browsers" in error["message"], error["message"]
        assert "personalclaw token" in error["message"], "the sentence must say how to get back in"


# ── A signed-out or expired device is told why, and how to sign back in ─


@pytest.mark.asyncio
async def test_a_device_signed_out_from_settings_is_told_why_and_how_to_sign_back_in() -> None:
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        phone = gw.device(IPHONE)
        device_id = await gw.pair(phone, using=browser)

        assert (await browser.post(f"/api/devices/{device_id}/revoke")).status == 200

        error = await _refusal(phone)
        assert error["code"] == "session_signed_out"
        assert error["detail"]["reason"] == "signed_out_elsewhere"
        message = error["message"]
        assert (
            "signed out" in message and "Settings → Devices & Access → Devices" in message
        ), message
        assert "Pair a device" in message, "a paired phone signs back in by pairing again"


@pytest.mark.asyncio
async def test_an_expired_sign_in_is_told_how_long_it_lasted() -> None:
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser, token_auth.generate_token("owner", ttl_seconds=1))
        await asyncio.sleep(1.5)

        error = await _refusal(browser)
        assert error["code"] == "session_expired"
        assert "lasted 1 second" in error["message"], error["message"]
        assert "personalclaw token" in error["message"]


@pytest.mark.asyncio
async def test_a_signed_out_browser_reads_the_sentence_on_the_page_it_opens() -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        rows = (await (await browser_a.get("/api/devices")).json())["devices"]
        other = next((r for r in rows if r["name"] == "Firefox on Mac"), None)
        assert other is not None, f"the second browser is not listed: {rows}"
        assert (await browser_a.post(f"/api/devices/{other['id']}/revoke")).status == 200

        page = await browser_b.get("/")
        html = await page.text()
        assert page.status == 403
        # The sentence is HTML-escaped on the page, so its "&" is "&amp;".
        assert "signed out" in html and "Settings → Devices &amp; Access → Devices" in html, html[
            -600:
        ]
        assert "403 — no active sessions" not in html


@pytest.mark.asyncio
async def test_with_password_sign_in_the_sign_in_page_says_why(_isolated) -> None:
    creds.set_password("jordan", PASSWORD)
    (_isolated / "config.json").write_text(
        json.dumps({"auth": {"login_enabled": True}}), encoding="utf-8"
    )
    async with Gateway() as gw:
        laptop = gw.device(CHROME)
        phone = gw.device(IPHONE)
        for device in (laptop, phone):
            resp = await device.post(
                "/api/auth/login", {"username": "jordan", "password": PASSWORD}
            )
            assert resp.status == 200, await resp.text()
        assert (await laptop.post("/api/devices/revoke-others", CONFIRM)).status == 200

        redirect = await phone.get("/")
        assert redirect.status == 302 and redirect.headers["Location"] == "/login"
        html = await (await phone.get("/login")).text()
        assert "signed out" in html and "Sign out all other devices" in html, html[:800]
        assert "password" in html.lower()


@pytest.mark.asyncio
async def test_a_forged_token_learns_nothing() -> None:
    """The why-and-when sentence is for a device that really held the session. A token signed by
    another key — or garbage in the cookie — reads exactly what presenting NOTHING reads: that
    this device is not signed in, and how to sign in. No reason, no timestamp, nothing to tell
    a forgery that almost worked from one that did not."""
    async with Gateway() as gw:
        nobody = gw.device(CHROME)
        expected = _without_time(await _refusal(nobody))
        assert expected["code"] == "session_required"
        token_auth.use_ephemeral_secret(b"k" * 32)
        forged = token_auth.generate_token("owner", ttl_seconds=3600)
        token_auth.use_persistent_secret()
        for cookie in (forged, "garbage", forged.split(".")[0] + ".AAAA"):
            stranger = gw.device(CHROME)
            stranger.http.cookie_jar.update_cookies({COOKIE: cookie}, gw.server.make_url("/"))
            assert _without_time(await _refusal(stranger)) == expected, cookie[:12]
        assert "signed out" not in expected["message"]


@pytest.mark.asyncio
async def test_the_session_cookie_outlives_its_session_so_the_end_can_be_explained() -> None:
    """A browser drops a cookie the moment its Max-Age runs out — and a gateway that never sees
    the expired cookie cannot say it expired. It still refuses it: the expiry is signed."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        resp = await browser.get(f"/?token={token_auth.generate_token('owner', ttl_seconds=3600)}")
        max_age = int(resp.cookies[COOKIE]["max-age"])
        assert max_age == pytest.approx(3600 + 7 * 86400, abs=5), "no grace to explain the end"
    assert token_auth.SIGNED_OUT_NOTICE_GRACE_SECS == 7 * 86400


# ── Every refusal a device reads says why, and how to sign in ─
#
# Measured on main after #3727: only a session known to have ENDED got a sentence. Every other
# refusal a browser or the desktop app could meet still read as a bare reason — `{"error":
# "Token required"}` and a page headed "403 — Token required" for no sign-in at all, "IP
# mismatch" for a link opened on a second device, "token expired" for a link past its 24 hours,
# "session not found" for a sign-in whose ending nobody remembers, and "Forbidden" on an
# internal route. A script's Bearer keeps its one uniform code.

#: A current desktop app's window: the first version with the window door, wherever that moves.
DESKTOP = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    f"PersonalClaw/{MIN_DESKTOP_VERSION} Chrome/140.0.0.0 Electron/38.2.0 Safari/537.36"
)
#: The last desktop app from before the window door.
OLDER_DESKTOP = DESKTOP.replace(f"PersonalClaw/{MIN_DESKTOP_VERSION}", "PersonalClaw/0.3.6")


@pytest.mark.asyncio
async def test_a_device_with_no_sign_in_is_told_how_to_sign_in() -> None:
    async with Gateway() as gw:
        nobody = gw.device(CHROME)
        error = await _refusal(nobody)
        assert error["code"] == "session_required"
        assert error["detail"]["reason"] == "not_signed_in"
        message = error["message"]
        assert "isn’t signed in" in message, message
        assert "`personalclaw token`" in message and "pair this device" in message, message

        page = await nobody.get("/")
        html = await page.text()
        assert page.status == 403
        assert "<h1>Sign in to PersonalClaw</h1>" in html, html[-900:]
        assert "isn’t signed in" in html and "<code>personalclaw token</code>" in html
        assert "403 —" not in html


@pytest.mark.asyncio
async def test_a_sign_in_link_past_its_window_says_it_expired() -> None:
    """The link could sign a browser in for 24 hours; its session had days left."""
    async with Gateway() as gw:
        token, _ = _signed(exp=time.time() - 60)
        browser = gw.device(CHROME)
        error = await _refusal(browser, f"/api/status?token={token}")
        assert error["code"] == "session_expired"
        assert error["detail"]["reason"] == "link_expired"
        assert "could be opened until" in error["message"], error["message"]
        assert "`personalclaw token`" in error["message"]

        page = await browser.get(f"/?token={token}")
        html = await page.text()
        assert page.status == 403 and "<h1>This link has expired</h1>" in html, html[-900:]


@pytest.mark.asyncio
async def test_a_link_already_opened_elsewhere_says_so_without_saying_where() -> None:
    async with Gateway() as gw:
        token = await gw.mint_token()
        claims = json.loads(token_auth._b64url_decode(token.split(".")[0]))
        token_auth.bind_token_ip(token, "192.0.2.10", claims["session_exp"])
        second = gw.device(FIREFOX)
        error = await _refusal(second, f"/api/status?token={token}")
        assert error["code"] == "session_required"
        assert error["detail"]["reason"] == "link_used"
        assert "another device" in error["message"], error["message"]
        assert "192.0.2.10" not in json.dumps(error), "the other device's address is not ours"


@pytest.mark.asyncio
async def test_a_sign_in_whose_ending_nobody_remembers_says_it_ended() -> None:
    """A genuine session with neither a row nor a recorded ending: it ended more than a week ago,
    or the store was cleared. Main answered "session not found"."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        nonce = _cookie_nonce(browser)
        stored = json.loads(ss.sessions_path().read_text())
        stored["sessions"].pop(nonce)
        ss.sessions_path().write_text(json.dumps(stored))
        token_auth.revoke_nonce(nonce)  # and out of this process's memory
        error = await _refusal(browser)
        assert error["code"] == "session_signed_out"
        assert error["detail"]["reason"] == "ended"
        assert "has ended" in error["message"], error["message"]


@pytest.mark.asyncio
async def test_an_internal_route_refuses_a_browser_in_the_same_words() -> None:
    async def _probe(request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    middleware = token_auth.token_auth_middleware(
        port=PORT,
        mixed_internal_routes=frozenset({"GET /api/internal/probe"}),
        internal_secret="an-internal-secret",
    )
    app = web.Application(middlewares=[middleware])
    app.router.add_get("/api/internal/probe", _probe)
    app.router.add_get("/api/status", _status)
    server = TestServer(app)
    await server.start_server()
    try:
        browser = Device(server, CHROME)
        internal = _without_time(await _refusal(browser, "/api/internal/probe"))
        assert internal == _without_time(await _refusal(browser, "/api/status"))
        assert internal["code"] == "session_required"
        await browser.http.close()
    finally:
        await server.close()


@pytest.mark.asyncio
async def test_a_script_still_reads_the_one_uniform_code() -> None:
    async with Gateway() as gw:
        async with aiohttp.ClientSession() as http:
            resp = await http.get(
                gw.server.make_url("/api/status"), headers={"Authorization": "Bearer nope"}
            )
            body = await resp.json()
        assert resp.status == 403 and body["error"]["code"] == "auth_bearer_invalid"
        assert "personalclaw token" not in json.dumps(body)


@pytest.mark.asyncio
@pytest.mark.parametrize("agent", [DESKTOP, OLDER_DESKTOP], ids=["current app", "older app"])
async def test_a_paired_desktop_app_is_told_where_it_pairs_again(agent: str) -> None:
    """The desktop app redeems a pairing link in its own Gateways window, not in a browser, so
    "choose Pair a device" alone left it holding a code with nowhere to put it. An older app is
    told to update first, and then the same."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        desktop = gw.device(agent)
        device_id = await gw.pair(desktop, using=browser)
        assert (await browser.post(f"/api/devices/{device_id}/revoke")).status == 200
        message = (await _refusal(desktop))["message"]
        assert "Pair a device" in message and "Gateway → Gateways…" in message, message


async def _desktop_window(
    gw: Gateway, *, ttl: int = 3600, issuer: str = ss.ISSUER_READY
) -> tuple[Device, str]:
    """The desktop app's own window: signed in with the session its gateway's ready line hands
    out (or, with ``issuer=ISSUER_TOKEN``, the one the app signs in for at this home's running
    gateway, ``GET /api/token/local``), carried as the session cookie the app sets. Returns the
    window and its device id."""
    window = gw.device(DESKTOP)
    user = "local-startup" if issuer == ss.ISSUER_READY else "local-app"
    minted = token_auth.mint_session(user, ttl, issuer=issuer, bound=True)
    window.http.cookie_jar.update_cookies({COOKIE: minted.token}, gw.server.make_url("/"))
    window.pair = minted.pair
    assert await window.signed_in(), "the window the app signed in is not signed in"
    return window, minted.session_id


@pytest.mark.asyncio
async def test_the_desktop_apps_own_window_is_told_to_open_the_app_again() -> None:
    """The app signs its own window in each time it starts its gateway, and the window has no
    address bar: "open the link it prints here" would name a door it does not have."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        window, device_id = await _desktop_window(gw)

        assert (await browser.post(f"/api/devices/{device_id}/revoke")).status == 200

        error = await _refusal(window)
        assert error["detail"]["reason"] == "signed_out_elsewhere", error
        message = error["message"]
        assert "To sign it back in, quit PersonalClaw and open it again." in message, message
        assert "personalclaw token" not in message, message


@pytest.mark.asyncio
async def test_the_desktop_app_on_a_gateway_it_found_is_told_to_open_the_app_again() -> None:
    """The app signs itself in at this home's running gateway (``/api/token/local``) each time it
    opens, and its window has no address bar either: the link a ``personalclaw token`` session is
    told to open names a door it does not have. A browser holding the same kind of session is
    still told the link."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        window, device_id = await _desktop_window(gw, issuer=ss.ISSUER_TOKEN)
        assert (await browser.post(f"/api/devices/{device_id}/revoke")).status == 200

        message = (await _refusal(window))["message"]
        assert "To sign it back in, quit PersonalClaw and open it again." in message, message
        assert "personalclaw token" not in message, message

        tab = gw.device(CHROME)
        minted = token_auth.mint_session("local-app", 3600, issuer=ss.ISSUER_TOKEN, bound=True)
        tab.http.cookie_jar.update_cookies({COOKIE: minted.token}, gw.server.make_url("/"))
        tab.pair = minted.pair
        assert await tab.signed_in()
        assert (await browser.post(f"/api/devices/{minted.session_id}/revoke")).status == 200
        told = (await _refusal(tab))["message"]
        assert "personalclaw token" in told, told
        assert "quit PersonalClaw" not in told, told


@pytest.mark.asyncio
async def test_the_desktop_apps_own_window_whose_sign_in_ran_out_is_told_the_same() -> None:
    async with Gateway() as gw:
        window, _device_id = await _desktop_window(gw, ttl=1)
        await asyncio.sleep(1.5)

        error = await _refusal(window)
        assert error["code"] == "session_expired", error
        assert "quit PersonalClaw and open it again" in error["message"], error["message"]


@pytest.mark.asyncio
async def test_a_gateway_on_a_port_the_system_picks_keeps_every_sign_in_it_hands_out(
    _isolated,
) -> None:
    """``--port auto`` starts a gateway on port 0. Its cookie was ``pc_token_0`` for a link, while
    a password sign-in and a pairing set the default port's name, which nothing read: the browser
    and the phone they signed in were signed out on their next request."""
    creds.set_password("jordan", PASSWORD)
    (_isolated / "config.json").write_text(
        json.dumps({"auth": {"login_enabled": True}}), encoding="utf-8"
    )
    async with Gateway(port=0) as gw:
        served = f"pc_token_{gw.server.port}"
        linked = gw.device(CHROME)
        await gw.sign_in_with_link(linked)
        password = gw.device(FIREFOX)
        resp = await password.post("/api/auth/login", {"username": "jordan", "password": PASSWORD})
        assert resp.status == 200, await resp.text()
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=linked)

        for device in (linked, password, phone):
            names = {c.key for c in device.http.cookie_jar if c.value}
            assert names == {served}, (device.user_agent[:40], names)
            assert await device.signed_in(), f"{device.user_agent[:40]} was signed out at once"


@pytest.mark.asyncio
async def test_the_password_page_greets_a_first_visit_without_a_refusal(_isolated) -> None:
    creds.set_password("jordan", PASSWORD)
    (_isolated / "config.json").write_text(
        json.dumps({"auth": {"login_enabled": True}}), encoding="utf-8"
    )
    async with Gateway() as gw:
        html = await (await gw.device(CHROME).get("/login")).text()
        assert "isn’t signed in" not in html and "signed out" not in html


# ── Settings → Devices lists every sign-in, truthfully ──────────────────


@pytest.mark.asyncio
async def test_the_list_names_every_signed_in_device_its_kind_first_and_last_seen_and_where() -> (
    None
):
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        script = await gw.mint_token()
        assert await gw.bearer_status(script) == 200
        token_auth.generate_token("owner", ttl_seconds=3600, app="notes")
        await phone.get("/api/status")
        await browser_b.get("/api/status")

        payload = await (await browser_a.get("/api/devices")).json()
        rows = payload["devices"]
        by_name = {row["name"]: row for row in rows}
        assert {"Chrome on Mac", "Firefox on Mac", "curl"} <= set(by_name), sorted(by_name)
        assert any(row["kind"] == "mobile" for row in rows), "the paired phone is missing"
        assert by_name["Chrome on Mac"]["kind"] == "browser"
        assert by_name["curl"]["kind"] == "cli"
        assert all(row["issuer"] != "app" for row in rows), "an app token is not a device"
        # Each `personalclaw token` link a browser opened stays the token it is, beside the
        # browser's own sign-in: still a Bearer for whoever holds it, and never a second browser.
        links = [row for row in rows if row["kind"] == "unknown"]
        assert [row["issuer"] for row in links] == ["token", "token"], links
        assert len(rows) == 6, [row["name"] for row in rows]
        now = time.time()
        for row in rows:
            assert 0 < row["minted_at"] <= now, row
            assert row["last_seen"] >= row["minted_at"], row
            assert row["ip"] == "127.0.0.1", row
            assert row["expires_at"] > now, row
        assert [row["name"] for row in rows if row["current"]] == ["Chrome on Mac"]
        assert payload["limits"] == {
            "device": LIMIT,
            "browser": LIMIT,
            "token": LIMIT,
            "automation": 4,
        }


@pytest.mark.asyncio
async def test_signing_one_device_out_ends_exactly_that_one() -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)

        rows = (await (await browser_a.get("/api/devices")).json())["devices"]
        firefox = next((r for r in rows if r["name"] == "Firefox on Mac"), None)
        assert firefox is not None, f"the second browser is not listed: {rows}"
        assert (await browser_a.post(f"/api/devices/{firefox['id']}/revoke")).status == 200

        assert not await browser_b.signed_in()
        assert await browser_a.signed_in() and await phone.signed_in()
        rows = (await (await browser_a.get("/api/devices")).json())["devices"]
        assert "Firefox on Mac" not in {r["name"] for r in rows}


def _a_full_disk(*_args: Any, **_kwargs: Any) -> None:
    """The atomic write on a disk with no room for the copy it makes."""
    raise OSError(errno.ENOSPC, "No space left on device")


@contextlib.contextmanager
def _a_full_disk_store() -> Iterator[None]:
    """A store whose every write finds the disk full, until the block ends."""
    with pytest.MonkeyPatch.context() as disk:
        disk.setattr(ss, "atomic_write", _a_full_disk)
        yield


def _cannot_write_into(folder: Path) -> None:
    """Fail the test, not pass it, where the folder's modes don't bind, as for a root runner."""
    probe = folder / ".a-write-that-must-fail"
    try:
        probe.write_text("", encoding="utf-8")
    except PermissionError:
        return
    probe.unlink()
    pytest.fail(f"{folder} took a write at mode 0500: this runner ignores file modes (root?)")


@contextlib.contextmanager
def _a_read_only_store() -> Iterator[None]:
    """The session store and its folder, readable and not writable, until the block ends."""
    store = ss.sessions_path()
    store.chmod(0o400)
    store.parent.chmod(0o500)
    try:
        _cannot_write_into(store.parent)
        yield
    finally:
        store.parent.chmod(0o700)
        store.chmod(0o600)


@contextlib.contextmanager
def _a_store_whose_folder_cannot_be_written() -> Iterator[None]:
    """A store file that can be written, in a folder that takes no new file, until the block ends:
    the atomic write's copy has nowhere to go."""
    store = ss.sessions_path()
    store.parent.chmod(0o500)
    try:
        _cannot_write_into(store.parent)
        yield
    finally:
        store.parent.chmod(0o700)


@contextlib.contextmanager
def _a_disk_that_fills_after_the_next_mint() -> Iterator[None]:
    """Room for the next sign-in's row and for nothing after it, until the block ends: the mint is
    saved, and the ending that comes after it isn't."""
    with pytest.MonkeyPatch.context() as disk:
        remember = ss.remember_session

        def _mint_then_fill(*args: Any, **kwargs: Any) -> Any:
            remembered = remember(*args, **kwargs)
            disk.setattr(ss, "atomic_write", _a_full_disk)
            return remembered

        disk.setattr(ss, "remember_session", _mint_then_fill)
        yield


@contextlib.contextmanager
def _a_disk_that_fills_after_the_link_ends() -> Iterator[None]:
    """Room for the next sign-in's row and for the end of the link it came through, and for
    nothing after them, until the block ends."""
    with pytest.MonkeyPatch.context() as disk:
        end = ss.end_sessions

        def _end_then_fill(nonces: list[str], reason: str, **kwargs: Any) -> Any:
            ended = end(nonces, reason, **kwargs)
            if reason == ss.END_LINK_OPENED:
                disk.setattr(ss, "atomic_write", _a_full_disk)
            return ended

        disk.setattr(ss, "end_sessions", _end_then_fill)
        yield


@contextlib.contextmanager
def _an_unreadable_store() -> Iterator[None]:
    """A store file this gateway can't read (a root-owned file left by a `sudo` run), until the
    block ends. Its folder can still be written."""
    store = ss.sessions_path()
    store.chmod(0o000)
    try:
        try:
            store.read_bytes()
        except PermissionError:
            pass
        else:
            pytest.fail(f"{store} read at mode 0000: this runner ignores file modes (root?)")
        yield
    finally:
        store.chmod(0o600)


@contextlib.contextmanager
def _the_store_holding(make: Callable[[bytes], bytes]) -> Iterator[None]:
    """The store file holding ``make(its bytes)``, which reads but isn't a store, until the block
    ends, when its whole bytes are put back in the same file. A block that leaves the file
    holding anything else fails: something saved over it."""
    store = ss.sessions_path()
    whole = store.read_bytes()
    held = make(whole)
    store.write_bytes(held)
    try:
        yield
        assert store.read_bytes() == held, "a save wrote over a store it couldn't read"
    finally:
        store.write_bytes(whole)


def _an_unparseable_store() -> contextlib.AbstractContextManager[None]:
    """Cut off halfway, as by a copy that stopped."""
    return _the_store_holding(lambda whole: whole[: len(whole) // 2])


def _a_store_that_is_no_object() -> contextlib.AbstractContextManager[None]:
    return _the_store_holding(lambda _whole: b"null\n")


def _a_store_whose_sessions_are_a_list() -> contextlib.AbstractContextManager[None]:
    """A JSON object of another shape: a hand edit, or another build's."""
    return _the_store_holding(lambda _whole: b'{"sessions": []}\n')


def _a_store_whose_endings_are_a_string() -> contextlib.AbstractContextManager[None]:
    return _the_store_holding(lambda _whole: b'{"ended": "x"}\n')


def _a_store_of_whitespace() -> contextlib.AbstractContextManager[None]:
    """Not zero bytes, so not an empty store."""
    return _the_store_holding(lambda _whole: b" \n\t\n")


def _a_store_of_one_brace() -> contextlib.AbstractContextManager[None]:
    """The first byte of a store, and no more."""
    return _the_store_holding(lambda _whole: b"{")


def _the_file(path: Path) -> tuple[int, int, int, bytes]:
    """*path*'s inode, mode, last write and, where this gateway can read it, its bytes."""
    seen = path.stat()
    held = path.read_bytes() if os.access(path, os.R_OK) else b""
    return seen.st_ino, seen.st_mode, seen.st_mtime_ns, held


#: A store file this gateway can't read, or can read and can't take for a store: nothing is
#: saved over it.
UNREAD = pytest.mark.parametrize(
    "unread",
    [
        _an_unreadable_store,
        _an_unparseable_store,
        _a_store_that_is_no_object,
        _a_store_whose_sessions_are_a_list,
        _a_store_whose_endings_are_a_string,
        _a_store_of_whitespace,
        _a_store_of_one_brace,
    ],
    ids=[
        "unreadable store",
        "unparseable store",
        "no JSON object",
        "sessions not an object",
        "endings not an object",
        "only whitespace",
        "one brace",
    ],
)

#: Every way an owner's store stops taking writes.
UNWRITABLE = pytest.mark.parametrize(
    "unwritable",
    [_a_read_only_store, _a_full_disk_store, _a_store_whose_folder_cannot_be_written],
    ids=["read-only store", "full disk", "a folder that takes no new file"],
)

#: The same, and a store that can't be read or parsed, for the sign-outs, which must read what
#: they end.
UNWRITABLE_OR_UNREADABLE = pytest.mark.parametrize(
    "unwritable",
    [
        _a_read_only_store,
        _a_full_disk_store,
        _a_store_whose_folder_cannot_be_written,
        _an_unreadable_store,
        _an_unparseable_store,
    ],
    ids=[
        "read-only store",
        "full disk",
        "a folder that takes no new file",
        "unreadable store",
        "unparseable store",
    ],
)

#: The same, and a disk with room for a new sign-in's row and none for the ending it brings.
UNWRITABLE_AFTER_A_MINT = pytest.mark.parametrize(
    "unwritable",
    [
        _a_read_only_store,
        _a_full_disk_store,
        _a_store_whose_folder_cannot_be_written,
        _a_disk_that_fills_after_the_next_mint,
    ],
    ids=[
        "read-only store",
        "full disk",
        "a folder that takes no new file",
        "a disk that fills after the mint",
    ],
)


def _a_restart() -> None:
    """What a new gateway process starts with: no session in memory, only what the store holds."""
    token_auth._state.clear_all()


def _cookie_token(device: Device) -> str:
    held = [c.value for c in device.http.cookie_jar if c.key == COOKIE and c.value]
    assert held, "the device holds no session cookie"
    return held[0]


def _logged_none_of(caplog: pytest.LogCaptureFixture, *values: str) -> None:
    """No log record names any of *values* (nonces, tokens), in its message or its traceback."""
    assert caplog.records, "nothing was logged, so there is nothing to check"
    said = caplog.text
    named = [v for v in values if v and v in said]
    assert not named, f"a log line names a session's nonce or token: {len(named)} of them"


_ANOTHER_PROCESS = """
from personalclaw.dashboard.token_auth import TokenStateManager

admitted, why = TokenStateManager(max_cached_sessions=8).is_nonce_valid(VALUES["nonce"])
print(json.dumps({"admitted": admitted, "why": why}))
"""


def _another_gateway_admits(nonce: str) -> tuple[bool, str]:
    """What a second gateway in this process says of *nonce*, made new for each question so that
    it has seen nothing but the store: ``(admitted, why not)``."""
    return token_auth.TokenStateManager(max_cached_sessions=8).is_nonce_valid(nonce)


def _another_process_admits(nonce: str) -> tuple[bool, str]:
    """What a process of its own over this home, which shares nothing with this one but the
    store, says of *nonce*: ``(admitted, why not)``."""
    home = ss.config_dir()
    with pytest.MonkeyPatch.context() as env:
        env.setenv("PERSONALCLAW_HOME", str(home))
        found = measure(_ANOTHER_PROCESS, home, nonce=nonce)
    return bool(found["admitted"]), str(found["why"])


async def _firefox(browser: Device) -> str:
    """The second browser's id in *browser*'s list, read while the store can be read."""
    rows = (await (await browser.get("/api/devices")).json())["devices"]
    firefox = next((r for r in rows if r["name"] == "Firefox on Mac"), None)
    assert firefox is not None, f"the second browser is not listed: {rows}"
    return str(firefox["id"])


async def _sign_firefox_out(browser: Device, firefox: str) -> aiohttp.ClientResponse:
    return await browser.post(f"/api/devices/{firefox}/revoke")


async def _sign_the_others_out(browser: Device, _unused_id: str) -> aiohttp.ClientResponse:
    return await browser.post("/api/devices/revoke-others", CONFIRM)


async def _sign_everyone_out(browser: Device, _unused_id: str) -> aiohttp.ClientResponse:
    """What ``personalclaw logout`` and ``auth revoke --all`` send *browser*'s gateway: the local
    secret, from this computer, with no sign-in of its own."""
    async with aiohttp.ClientSession(headers={"User-Agent": CURL}) as http:
        resp = await http.post(
            browser.server.make_url("/api/logout"), json={}, headers={"X-Local-Secret": SECRET}
        )
        await resp.read()
        return resp


async def _said_nobody_was_signed_out(resp: aiohttp.ClientResponse) -> None:
    """The answer, asked inside the store's block: a store that can't be read or parsed is named
    as PersonalClaw's own file with the error class, one that can't be written isn't, and the
    store's path never is, since a remote browser gets this (the log has it)."""
    assert resp.status == 503, "a sign-out the store did not save was answered as done"
    error = (await resp.json())["error"]
    assert error["code"] == "sign_out_unsaved"
    message = error["message"]
    assert str(ss.sessions_path().parent) not in message, "the answer named the store's path"
    why = ss.unread_store()
    assert (f"sessions.json in its home folder ({why})" in message) == bool(why), message


async def _said_the_link_couldnt_finish(resp: aiohttp.ClientResponse) -> None:
    """The page a link whose sign-in couldn't be finished answers: a refusal, and its sentence."""
    from personalclaw.dashboard import link_exchange

    assert resp.status == 403, f"expected the link's refusal, got {resp.status}"
    assert resp.headers.get("X-Auth-Required") == "true"
    assert token_auth.notice_html(link_exchange.LINK_NOT_FINISHED) in await resp.text()


def _paired_rows() -> int:
    """How many live rows count against the paired devices' limit."""
    return sum(1 for r in ss.load_session_records().values() if ss.pool_of(r) == ss.POOL_DEVICE)


# closest: test_signing_one_device_out_ends_exactly_that_one; not extended because that sign-out is saved and answered 200, and this one can't be saved  # noqa: E501
@pytest.mark.asyncio
@UNWRITABLE_OR_UNREADABLE
@pytest.mark.parametrize(
    "sign_out",
    [_sign_firefox_out, _sign_the_others_out, _sign_everyone_out],
    ids=["one device", "all other devices", "every device"],
)
async def test_a_sign_out_the_store_cannot_save_signs_nobody_out(
    sign_out, unwritable, caplog
) -> None:
    caplog.set_level(logging.WARNING)
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        link_a = await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        link_b = await gw.sign_in_with_link(browser_b)
        firefox = await _firefox(browser_a)
        stored = ss.sessions_path().read_bytes()
        held = [_cookie_token(browser_a), _cookie_token(browser_b), link_a, link_b]

        caplog.clear()
        with unwritable():
            before = _the_file(ss.sessions_path())
            await _said_nobody_was_signed_out(await sign_out(browser_a, firefox))
            assert await browser_b.signed_in(), "this gateway ended what the store kept"
            assert await browser_a.signed_in()
            assert _the_file(ss.sessions_path()) == before, "the file was written over or moved"
        assert ss.sessions_path().read_bytes() == stored, "the store was written after all"
        _logged_none_of(caplog, *held, *(token_auth.token_nonce(t) for t in held))
        _a_restart()

        assert await browser_b.signed_in(), "the next start disagrees with the answer"
        assert await browser_a.signed_in()
        rows = (await (await browser_a.get("/api/devices")).json())["devices"]
        assert "Firefox on Mac" in {r["name"] for r in rows}, rows
        assert ss.ended_session(_cookie_nonce(browser_b)) is None


# closest: test_a_sign_out_the_store_cannot_save_signs_nobody_out; not extended because that one asks this gateway, and this one asks another that shares nothing with it but the store  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "admits",
    [_another_gateway_admits, _another_process_admits],
    ids=["a second gateway here", "a second process"],
)
async def test_another_gateway_on_the_store_agrees_with_each_sign_out_answer(admits) -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        nonce = _cookie_nonce(browser_b)
        assert admits(nonce) == (True, ""), "the other gateway never saw the sign-in"
        firefox = await _firefox(browser_a)
        stored = ss.sessions_path().read_bytes()

        with _a_read_only_store():
            await _said_nobody_was_signed_out(await _sign_firefox_out(browser_a, firefox))
        assert ss.sessions_path().read_bytes() == stored, "the store was written after all"
        assert admits(nonce) == (True, ""), "the other gateway refused a device still signed in"
        assert await browser_b.signed_in()

        assert (await _sign_firefox_out(browser_a, firefox)).status == 200
        assert ss.sessions_path().read_bytes() != stored, "the saved sign-out wrote nothing"
        assert admits(nonce) == (False, "signed out"), "the other gateway let a signed-out one in"
        assert not await browser_b.signed_in()
        ended = ss.ended_session(nonce)
        assert ended is not None and ended.reason == "signed_out_elsewhere"


# closest: test_revoke_cli_falls_back_when_no_gateway_is_running (tests/test_auth_exposure.py); not extended because that one stands in for the store, and this one runs the real one on a store it cannot write  # noqa: E501
@UNWRITABLE
def test_a_revoke_with_no_gateway_on_a_store_it_cannot_write_says_nothing_was_revoked(
    unwritable, unset_env, capsys
) -> None:
    from personalclaw.auth import cli as auth_cli

    unset_env("PERSONALCLAW_PORT")
    nonce = token_auth.token_nonce(_startup_link())
    stored = ss.sessions_path().read_bytes()

    class _Args:
        all = True
        port = None

    with unwritable():
        _a_restart()
        assert auth_cli._revoke_cmd(_Args()) == 1
    assert "Nothing was revoked" in capsys.readouterr().err
    assert ss.sessions_path().read_bytes() == stored, "the store was written after all"
    assert _another_gateway_admits(nonce) == (True, ""), "a revoke said to end nothing ended it"


# closest: test_a_sign_out_the_store_cannot_save_signs_nobody_out; not extended because there one device signs another out, and here a device signs itself out  # noqa: E501
@pytest.mark.asyncio
@UNWRITABLE_OR_UNREADABLE
async def test_signing_this_device_out_on_a_store_it_cannot_write_keeps_it_signed_in(
    unwritable,
) -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        nonce = _cookie_nonce(browser_b)

        with unwritable():
            before = _the_file(ss.sessions_path())
            await _said_nobody_was_signed_out(await browser_b.post("/api/auth/logout"))
            assert await browser_b.signed_in(), "the answer says it is still signed in"
            assert await browser_a.signed_in()
            assert _the_file(ss.sessions_path()) == before, "the file was written over or moved"
        assert _cookie_nonce(browser_b) == nonce, "its cookie was cleared all the same"
        assert _another_gateway_admits(nonce) == (True, ""), "ended once the store read again"
        _a_restart()

        assert await browser_b.signed_in() and await browser_a.signed_in()
        assert ss.ended_session(nonce) is None


# closest: test_each_kind_stays_bounded_and_the_idle_token_goes_first; not extended because there each sign-in past the limit is saved, and here the store can't take it  # noqa: E501
@pytest.mark.asyncio
@UNWRITABLE
async def test_a_sign_in_past_the_limit_the_store_cannot_save_signs_nobody_out(
    unwritable,
) -> None:
    async with Gateway() as gw:
        minted = [await gw.mint_token() for _ in range(LIMIT)]

        with unwritable():
            await gw.mint_token()
            assert await gw.bearer_status(minted[0]) == 200, "this gateway ended what was kept"
        _a_restart()

        assert await gw.bearer_status(minted[0]) == 200, "the next start disagrees"


# closest: test_a_browser_that_opens_a_new_link_is_still_one_sign_in; not extended because there the sign-in the link replaces ends, and here the store can't take that ending  # noqa: E501
@pytest.mark.asyncio
@UNWRITABLE_AFTER_A_MINT
@pytest.mark.parametrize("startup", [True, False], ids=["startup link", "token link"])
async def test_a_link_opened_on_a_store_it_cannot_write_is_refused_and_opens_later(
    unwritable, startup
) -> None:
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser, _startup_link())
        nonce = _cookie_nonce(browser)
        link = _startup_link() if startup else await gw.mint_token()

        with unwritable():
            await _said_the_link_couldnt_finish(await browser.get(f"/?token={link}"))
            assert _cookie_nonce(browser) == nonce, "a sign-in it couldn't save was handed out"
            assert await browser.signed_in()

        await gw.sign_in_with_link(browser, link)
        assert _cookie_nonce(browser) != nonce, "the link didn't open once the store was mended"
        assert await browser.signed_in()


# closest: test_a_link_opened_on_a_store_it_cannot_write_is_refused_and_opens_later; not extended because there the browser holds a sign-in and the store can't be written, and here a browser with none opens the link on a store that can't be read  # noqa: E501
@pytest.mark.asyncio
@UNREAD
@pytest.mark.parametrize("startup", [True, False], ids=["startup link", "token link"])
async def test_a_link_opened_on_a_store_it_cannot_read_is_refused_and_not_spent(
    unread, startup
) -> None:
    async with Gateway() as gw:
        await gw.sign_in_with_link(gw.device(CHROME), _startup_link())
        link = _startup_link() if startup else await gw.mint_token()
        browser = gw.device(FIREFOX)
        store = ss.sessions_path()
        stored = store.read_bytes()

        with unread():
            before = _the_file(store)
            await _said_the_link_couldnt_finish(await browser.get(f"/?token={link}"))
            assert not any(c.key == COOKIE and c.value for c in browser.http.cookie_jar)
            assert _the_file(store) == before, "the file was written over, moved or replaced"
        assert store.read_bytes() == stored
        assert ss.ended_session(token_auth.token_nonce(link)) is None, "the link was spent"

        await gw.sign_in_with_link(browser, link)
        assert await browser.signed_in(), "the link didn't open once the store was mended"


# closest: test_a_sign_out_the_store_cannot_save_signs_nobody_out; not extended because that one signs a device out, and this one asks for a new key, whose sign-outs the store can't take  # noqa: E501
@pytest.mark.asyncio
@UNWRITABLE_OR_UNREADABLE
async def test_a_key_that_cannot_be_replaced_signs_nobody_out(unwritable) -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)

        with unwritable():
            before = _the_file(ss.sessions_path())
            await _said_nobody_was_signed_out(await browser_a.post("/api/auth/rotate-key", CONFIRM))
            assert await browser_a.signed_in() and await browser_b.signed_in()
            assert _the_file(ss.sessions_path()) == before, "the file was written over or moved"
        _a_restart()

        rows = (await (await browser_a.get("/api/devices")).json())["devices"]
        assert {"Chrome on Mac", "Firefox on Mac"} <= {r["name"] for r in rows}, rows
        assert await browser_a.signed_in() and await browser_b.signed_in()


# closest: test_a_key_that_cannot_be_replaced_signs_nobody_out; not extended because there the store file and its folder are both read-only, and here only the folder is, and the key is replaced in-process with no gateway asked  # noqa: E501
@pytest.mark.asyncio
async def test_a_new_key_its_folder_cant_take_signs_nobody_out() -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        store = ss.sessions_path()
        stored = store.read_bytes()

        store.parent.chmod(0o500)
        try:
            _cannot_write_into(store.parent)
            _a_restart()
            with pytest.raises(OSError):
                token_auth.rotate_signing_key(actor="owner")
            assert store.read_bytes() == stored, "the store ended every session all the same"
        finally:
            store.parent.chmod(0o700)

        rows = (await (await browser_a.get("/api/devices")).json())["devices"]
        assert {"Chrome on Mac", "Firefox on Mac"} <= {r["name"] for r in rows}, rows
        assert await browser_a.signed_in() and await browser_b.signed_in()


# closest: test_a_key_that_cannot_be_replaced_signs_nobody_out; not extended because there the store can't take the sign-outs, and here it takes them and the new key can't be written  # noqa: E501
@pytest.mark.asyncio
async def test_a_new_key_that_cannot_be_written_signs_everyone_out_and_says_the_old_one_stays(
    monkeypatch,
) -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        monkeypatch.setattr(ss, "write_new_key", _a_full_disk)

        resp = await browser_a.post("/api/auth/rotate-key", CONFIRM)
        assert resp.status == 503, await resp.text()
        answer = await resp.json()
        assert answer["error"]["code"] == "key_not_replaced"
        assert answer["signed_out"] >= 2, answer
        assert not await browser_a.signed_in() and not await browser_b.signed_in()
        _a_restart()

        assert not await browser_b.signed_in(), "the next start signed it back in"
        assert not await browser_a.signed_in()
        ended = ss.ended_session(_cookie_nonce(browser_b))
        assert ended is not None and ended.reason == "key_replaced"


# closest: test_a_browser_opening_a_newer_link_replaces_its_own_sign_in_and_keeps_its_pushes (tests/test_a_link_signs_a_browser_in_with_its_own_sign_in.py); not extended because there the store takes the ending and the pushes move, and here it can't, so neither the new sign-in nor the move stands  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("unwritable", "left_unheld"),
    [(_a_read_only_store, 0), (_a_disk_that_fills_after_the_next_mint, 1)],
    ids=["read-only store", "a disk that fills after the mint"],
)
async def test_a_confirmed_sign_in_the_store_cant_end_keeps_the_old_one_and_its_pushes(
    unwritable, left_unheld, monkeypatch
) -> None:
    from personalclaw import push

    pushes: list[str] = []  # each device whose pushes moved or ended
    monkeypatch.setattr(push, "move_to_session", lambda old, _new, **_kw: pushes.append(old))
    monkeypatch.setattr(push, "revoke_for_sessions", lambda rows, **_kw: pushes.extend(rows))
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        previous = _cookie_nonce(browser)
        listed = set(ss.load_session_records())
        confirm = make_mocked_request("POST", "/api/auth/confirm", headers={"User-Agent": CHROME})
        in_memory = set(token_auth._state._nonces)

        with unwritable(), pytest.raises(OSError):
            token_auth.renew_sign_in(confirm, previous, 3600, owner="owner")
        assert set(token_auth._state._nonces) == in_memory, "the new sign-in stayed in memory"
        assert pushes == [], "the pushes moved, or ended, though the old sign-in didn't"
        # A row the take-back couldn't end stays listed, held by nobody, until the store next saves.
        assert len(set(ss.load_session_records()) - listed) == left_unheld
        assert previous in ss.load_session_records()
        assert _another_gateway_admits(previous) == (True, "")
        assert await browser.signed_in()

        assert (await browser.get("/api/devices")).status == 200
        assert set(ss.load_session_records()) - listed == set(), "an owed ending was never saved"


# closest: test_a_link_opened_on_a_store_it_cannot_write_is_refused_and_opens_later; not extended because there a link replaces the browser's sign-in, and here a pairing does  # noqa: E501
@pytest.mark.asyncio
async def test_a_pairing_whose_replaced_sign_in_cant_be_ended_is_refused_and_keeps_it(
    caplog,
) -> None:
    caplog.set_level(logging.WARNING)
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        nonce = _cookie_nonce(browser_b)
        held = _cookie_token(browser_b)
        start = await browser_a.post("/api/devices/pair/start")
        assert start.status == 200, await start.text()
        code = (await start.json())["code"]

        caplog.clear()
        with _a_disk_that_fills_after_the_next_mint():
            done = await browser_b.post("/api/devices/pair/complete", {"code": code})
            await _said_nobody_was_signed_out(done)
        assert (await done.json())["error"]["message"] == devices_h.PAIRING_NOT_FINISHED
        _logged_none_of(caplog, held, nonce, code)
        assert _cookie_nonce(browser_b) == nonce, "the pairing's sign-in was handed out"
        assert _another_gateway_admits(nonce) == (True, "")
        assert await browser_b.signed_in()
        assert ss.ended_session(nonce) is None
        assert _paired_rows() == 1, "the failed pairing's mint was never saved"

        assert (await browser_a.get("/api/devices")).status == 200
        assert _paired_rows() == 0, "the failed pairing still counts against the devices' limit"


# closest: test_a_sign_out_the_store_cannot_save_signs_nobody_out; not extended because there a device asks for the sign-out, and here a start retires the links of the starts before it  # noqa: E501
@pytest.mark.asyncio
@UNWRITABLE
async def test_earlier_startup_links_the_store_cant_retire_stay_live_and_retire_later(
    unwritable, caplog
) -> None:
    caplog.set_level(logging.WARNING)
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        earlier = _startup_link()
        nonce = token_auth.token_nonce(earlier)
        stored = ss.sessions_path().read_bytes()

        caplog.clear()
        with unwritable():
            assert token_auth.retire_startup_links() == 0
            assert ss.sessions_path().read_bytes() == stored, "the store was written after all"
            assert token_auth._state.is_nonce_valid(nonce) == (True, ""), "ended here alone"
        _logged_none_of(caplog, earlier, nonce)
        assert _another_gateway_admits(nonce) == (True, "")

        assert (await browser.get("/api/devices")).status == 200
        assert _another_gateway_admits(nonce) == (False, "signed out"), "never retired"
        ended = ss.ended_session(nonce)
        assert ended is not None and ended.reason == ss.END_SUPERSEDED
        assert token_auth.retry_owed_endings() == 0


# closest: test_earlier_startup_links_the_store_cant_retire_stay_live_and_retire_later; not extended because there the devices list retires the links, and here a browser opens one first  # noqa: E501
@pytest.mark.asyncio
async def test_an_earlier_start_s_link_opened_once_the_store_mends_is_refused() -> None:
    async with Gateway() as gw:
        earlier = _startup_link()
        nonce = token_auth.token_nonce(earlier)
        with _a_read_only_store():
            assert token_auth.retire_startup_links() == 0
        assert token_auth.owes_an_ending(nonce)

        browser = gw.device(CHROME)
        refused = await browser.get(f"/?token={earlier}")
        assert refused.status == 403, "an earlier start's link signed a browser in"
        assert not await browser.signed_in()
        assert _another_gateway_admits(nonce) == (False, "signed out")
        ended = ss.ended_session(nonce)
        assert ended is not None and ended.reason == ss.END_SUPERSEDED
        assert not token_auth.owes_an_ending(nonce)


# closest: test_a_link_opened_on_a_store_it_cannot_write_is_refused_and_opens_later; not extended because there the link's own ending fails, and here it is saved and the one after it isn't  # noqa: E501
@pytest.mark.asyncio
async def test_a_link_whose_replaced_sign_in_cant_be_ended_is_spent_and_the_old_one_stays() -> None:
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser, _startup_link())
        nonce = _cookie_nonce(browser)
        link = _startup_link()
        link_nonce = token_auth.token_nonce(link)
        listed = set(ss.load_session_records())

        with _a_disk_that_fills_after_the_link_ends():
            await _said_the_link_couldnt_finish(await browser.get(f"/?token={link}"))
        assert _cookie_nonce(browser) == nonce, "a sign-in it couldn't save was handed out"
        assert await browser.signed_in()
        assert _another_gateway_admits(nonce) == (True, "")
        ended = ss.ended_session(link_nonce)
        assert ended is not None and ended.reason == ss.END_LINK_OPENED, "the link wasn't spent"

        assert (await browser.get("/api/devices")).status == 200
        assert set(ss.load_session_records()) - listed == set(), "the taken-back sign-in stayed"


def _a_sign_in() -> Any:
    return token_auth.mint_session("owner", 3600, issuer=ss.ISSUER_LOGIN, bound=True)


# closest: test_a_sign_out_the_store_cannot_save_signs_nobody_out; not extended because there a sign-out is refused whole, and here a sign-in is kept in memory and the file left alone  # noqa: E501
@UNREAD
def test_a_sign_in_on_a_store_it_cannot_read_lives_in_memory_and_leaves_the_file(
    unread, caplog
) -> None:
    caplog.set_level(logging.WARNING)
    held, gone = _a_sign_in(), _a_sign_in()
    assert token_auth.sign_out([gone.nonce], ss.END_SIGNED_OUT, actor="owner") == 1
    store = ss.sessions_path()
    stored, listed = store.read_bytes(), set(ss.load_session_records())

    caplog.clear()
    with unread():
        before = _the_file(store)
        # What `personalclaw token` is given (handlers/core.py `api_token_local`).
        minted = token_auth.mint_session("local-app", 3600, issuer=ss.ISSUER_TOKEN)
        assert _the_file(store) == before, "the file was written over, moved or replaced"
    assert f"session store {store} couldn't be read" in caplog.text
    _logged_none_of(caplog, held.token, held.nonce, minted.token, minted.nonce)
    assert minted.nonce in token_auth._state._nonces, "the sign-in wasn't kept in memory"

    assert store.read_bytes() == stored
    assert set(ss.load_session_records()) == listed, "a sign-in the file held was lost"
    assert ss.ended_session(gone.nonce) is not None, "an ending the file held was lost"
    assert _another_gateway_admits(held.nonce) == (True, "")
    assert not _another_gateway_admits(minted.nonce)[0], "the store took the sign-in after all"


# closest: test_a_sign_in_on_a_store_it_cannot_read_lives_in_memory_and_leaves_the_file; not extended because there nothing may be written, and here the first sign-in must be  # noqa: E501
@pytest.mark.parametrize(
    "held", ["no file", "zero bytes", "an empty object", "no entries", "only an ending"]
)
def test_a_sign_in_saves_where_the_store_holds_no_sign_in(held, caplog) -> None:
    """No file is a first run, a file of zero bytes holds nothing to lose, and a store
    that parses and holds no entries is present but empty: each is an empty store, which the
    first sign-in saves. Zero bytes alone says so in the log, by the store's path. A store with
    only an ending keeps it. A file holding anything that isn't a store, whitespace and a lone
    brace included, is never taken for empty (the test above)."""
    caplog.set_level(logging.WARNING)
    store = ss.sessions_path()
    gone = ""
    if held == "only an ending":
        gone = _a_sign_in().nonce
        assert token_auth.sign_out([gone], ss.END_SIGNED_OUT, actor="owner") == 1
        assert ss.load_session_records() == {}
    elif held == "zero bytes":
        store.write_bytes(b"")
    elif held == "an empty object":
        store.write_bytes(b"{}\n")
    elif held == "no entries":
        store.write_text(json.dumps({"sessions": {}, "ended": {}}), encoding="utf-8")
    else:
        store.unlink(missing_ok=True)
    assert store.exists() == (held != "no file")

    minted = _a_sign_in()
    assert set(ss.load_session_records()) == {minted.nonce}, "the first sign-in wasn't saved"
    assert _another_gateway_admits(minted.nonce) == (True, "")
    assert not gone or ss.ended_session(gone) is not None, "the ending the store held was lost"
    said = [r.getMessage() for r in caplog.records if "zero-byte store" in r.getMessage()]
    assert bool(said) == (held == "zero bytes"), "zero bytes, and only zero bytes, is logged"
    assert all(m == f"session store {store}: zero-byte store treated as empty" for m in said)


# closest: test_a_sign_in_on_a_store_it_cannot_read_lives_in_memory_and_leaves_the_file; not extended because there a door keeps the sign-in in memory, and here the CLI's token door refuses it  # noqa: E501
@pytest.mark.asyncio
@UNREAD
async def test_the_cli_s_token_on_a_store_it_cannot_read_is_refused_and_names_the_file(
    unread,
) -> None:
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        store = ss.sessions_path()
        stored, in_memory = store.read_bytes(), set(token_auth._state._nonces)

        with unread():
            before = _the_file(store)
            why = ss.unread_store()
            async with aiohttp.ClientSession(headers={"User-Agent": CURL}) as http:
                resp = await http.get(
                    browser.server.make_url("/api/token/local"),
                    headers={"X-Local-Secret": SECRET},
                )
                body = await resp.json()
            assert _the_file(store) == before, "the file was written over, moved or replaced"
        assert resp.status == 503, f"a token was issued: {resp.status}"
        assert body["error"]["code"] == core_h.ERR_STORE_UNREAD
        said = body["error"]["message"]
        assert why and str(store) in said and why in said, said
        assert "token" not in body, "a token came with the refusal"
        assert set(token_auth._state._nonces) == in_memory, "a sign-in was made in memory"
        assert store.read_bytes() == stored
        assert await browser.signed_in()


# closest: test_a_session_that_cannot_be_attributed_is_retracted; not extended because there the store can't be written, and here it can't be read, and a device that isn't paired is told nothing of it  # noqa: E501
@pytest.mark.asyncio
@UNREAD
async def test_a_pairing_on_a_store_it_cannot_read_is_refused_and_names_no_path(unread) -> None:
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        start = await browser.post("/api/devices/pair/start")
        assert start.status == 200, await start.text()
        code = (await start.json())["code"]
        phone = gw.device(IPHONE)
        store = ss.sessions_path()

        with unread():
            before = _the_file(store)
            done = await phone.post("/api/devices/pair/complete", {"code": code})
            error = (await done.json())["error"]
            assert _the_file(store) == before, "the file was written over or moved"
        assert done.status == 503, f"the device was paired: {done.status}"
        assert (error["code"], error["message"]) == (
            devices_h.ERR_PAIRING_UNSAVED,
            devices_h.PAIRING_NOT_SAVED,
        ), "the answer isn't the code's one sentence"
        assert str(store.parent) not in error["message"], "the answer named the store's path"


# closest: test_a_key_that_cannot_be_replaced_signs_nobody_out; not extended because there the store refuses the endings, and here the replacement fails some other way, whose text names a path  # noqa: E501
@pytest.mark.asyncio
async def test_a_key_replacement_that_fails_otherwise_names_the_error_class_only(
    monkeypatch,
) -> None:
    where = str(ss.key_path())

    def fails(*_args: object, **_kwargs: object) -> list[tuple[str, ss.SessionRecord]]:
        raise PermissionError(13, "Permission denied", where)

    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        monkeypatch.setattr(ss, "retire_key", fails)
        resp = await browser.post("/api/auth/rotate-key", CONFIRM)
        error = (await resp.json())["error"]
        assert (resp.status, error["code"]) == (503, "service_unavailable")
        assert "PermissionError" in error["message"], error["message"]
        assert str(ss.sessions_path().parent) not in error["message"], "the answer named a path"
        assert await browser.signed_in(), "a failed replacement signed the browser out"


# closest: test_a_key_replacement_that_fails_otherwise_names_the_error_class_only; not extended because that is the key's route, and here the integrations' record fails, whose own sentence names its path  # noqa: E501
@pytest.mark.asyncio
async def test_an_integration_record_that_fails_names_no_path(monkeypatch) -> None:
    from personalclaw.inbound import tokens

    where = str(ss.config_dir() / "inbound_tokens.json")

    def unread(**_kwargs: object) -> tuple[list[dict[str, Any]], str]:
        return [], f"The record can't be read: {where} cannot be read: [Errno 13] Permission denied"

    def unsaved(*_args: object, **_kwargs: object) -> bool:
        raise tokens.RegistryUnavailable(f"{where} cannot be written: [Errno 28] No space left")

    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        monkeypatch.setattr(tokens, "integration_rows", unread)
        monkeypatch.setattr(tokens, "end_integration", unsaved)
        listed = await browser.get("/api/devices/integrations")
        assert listed.status == 200, await listed.text()
        assert (await listed.json())["problem"] == devices_h.INTEGRATIONS_UNREAD
        revoked = await browser.post("/api/devices/integrations/surface-mcp/revoke")
        error = (await revoked.json())["error"]
        assert (revoked.status, error["code"], error["message"]) == (
            503,
            "service_unavailable",
            devices_h.INTEGRATIONS_UNSAVED,
        )


# closest: test_the_cli_s_token_on_a_store_it_cannot_read_is_refused_and_names_the_file; not extended because that is this machine asking, and here a caller without the secret or off this machine  # noqa: E501
@pytest.mark.asyncio
@UNREAD
async def test_the_token_door_names_the_store_to_this_machine_only(unread, monkeypatch) -> None:
    import personalclaw.dashboard.handlers as handlers

    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        home = str(ss.sessions_path().parent)
        url = browser.server.make_url("/api/token/local")
        with unread():
            async with aiohttp.ClientSession(headers={"User-Agent": CURL}) as http:
                no_secret = await http.get(url)
                no_secret_said = await no_secret.text()
                with monkeypatch.context() as patched:
                    patched.setattr(handlers, "is_loopback", lambda _host: False)
                    remote = await http.get(url, headers={"X-Local-Secret": SECRET})
                    remote_said = await remote.text()
        assert no_secret.status in (401, 403), no_secret_said
        assert home not in no_secret_said, "a loopback caller without the secret got the path"
        assert remote.status in (401, 403), remote_said
        assert home not in remote_said, "a caller off this machine got the path"


# closest: test_an_integration_record_that_fails_names_no_path; not extended because that is a route's answer, and here the rail's own list  # noqa: E501
def test_the_rail_lets_three_answers_name_the_home_and_no_more() -> None:
    assert _MAY_NAME_THE_HOME == {
        "the microphone's unavailable answer": (
            "/api/stt/transcribe",
            503,
            "stt_unavailable",
            _RELAYED_WORDS,
        ),
        "the microphone's provider failure": (
            "/api/stt/transcribe",
            502,
            "",
            _RELAYED_WORDS,
        ),
        "the token door's unread store": (
            "/api/token/local",
            503,
            "session_store_unread",
            _LOCAL_BY_DESIGN,
        ),
    }


#: Every save the store makes, each one that writes on a store that reads, and what it must say
#: on one it can't read: a raise for the two that end sign-ins, never a silent nothing.
_EVERY_SAVE = pytest.mark.parametrize(
    ("save", "said"),
    [
        (lambda _n: ss.remember_session("another", time.time() + 3600).persisted, False),
        (
            lambda n: ss.note_client(
                n, ip="10.0.0.9", user_agent="curl/8", browser_carrier=False
            ).wrote,
            False,
        ),
        (lambda n: ss.note_link_opened(n, by="Chrome on Mac"), False),
        (lambda n: ss.touch_device_last_seen(n, now=time.time() + 3600), False),
        # It returns nothing by its signature: the file's own check below is what it says.
        (lambda _n: ss.save_session_records({}), None),
        (lambda n: ss.end_sessions([n], ss.END_SIGNED_OUT), OSError),
        (lambda _n: ss.retire_key(b"k" * ss.KEY_BYTES), OSError),
    ],
    ids=[
        "a sign-in",
        "a client's note",
        "a link's note",
        "a last-seen stamp",
        "the live set",
        "a sign-out",
        "a key's replacement",
    ],
)


# closest: test_a_sign_in_on_a_store_it_cannot_read_lives_in_memory_and_leaves_the_file; not extended because there one door saves, and here every save the store makes does  # noqa: E501
@UNREAD
@_EVERY_SAVE
def test_no_save_writes_over_a_store_it_cannot_read(unread, save, said) -> None:
    nonce = _a_sign_in().nonce
    store = ss.sessions_path()
    stored = store.read_bytes()

    with unread():
        before = _the_file(store)
        if said is OSError:
            with pytest.raises(OSError):
                save(nonce)
        else:
            assert save(nonce) is said, "it doesn't say it saved nothing"
        assert _the_file(store) == before, "the file was written over, moved or replaced"
    assert store.read_bytes() == stored
    assert _another_gateway_admits(nonce) == (True, "")


# closest: test_each_kind_stays_bounded_and_the_idle_token_goes_first; not extended because there the store takes each ending, and here an idle sweep's and a refused client's can't be saved  # noqa: E501
@UNWRITABLE
def test_an_idle_or_refused_client_the_store_cant_end_stays_signed_in_everywhere(
    unwritable, monkeypatch, caplog
) -> None:
    from personalclaw.dashboard import scoped_sessions

    caplog.set_level(logging.WARNING)
    link = _startup_link()
    nonce = token_auth.token_nonce(link)
    monkeypatch.setattr(ss, "idle_sessions", lambda **_kw: [nonce])
    stored = ss.sessions_path().read_bytes()

    caplog.clear()
    with unwritable():
        assert scoped_sessions.end_idle_sessions() == 0
        assert scoped_sessions.end_refused(nonce, scoped_sessions.REASON_IDLE) == ""
        assert ss.sessions_path().read_bytes() == stored, "the store was written after all"
        assert token_auth._state.is_nonce_valid(nonce) == (True, ""), "ended here alone"
    _logged_none_of(caplog, link, nonce)
    assert _another_gateway_admits(nonce) == (True, "")
    assert ss.ended_session(nonce) is None


# closest: test_a_sign_out_the_store_cannot_save_signs_nobody_out; not extended because there a device asks for the sign-out, and here an update's first start ends an older build's sign-ins  # noqa: E501
@pytest.mark.asyncio
@UNWRITABLE
async def test_an_update_the_store_cant_save_stops_the_start_and_signs_nobody_out(
    unwritable,
) -> None:
    import dataclasses

    from personalclaw import gateway_base
    from personalclaw.dashboard import sign_in_update

    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser)
        nonce = _cookie_nonce(phone)
        records = ss.load_session_records()
        records[nonce] = dataclasses.replace(records[nonce], pairing=False)
        ss.save_session_records(records)
        assert sign_in_update.older(records[nonce]) and not sign_in_update.spared(records[nonce])
        stored = ss.sessions_path().read_bytes()

        with unwritable(), pytest.raises(gateway_base.HomeNotClaimed, match="couldn't be saved"):
            sign_in_update.pair_sign_ins(ss.config_dir())
        assert ss.sessions_path().read_bytes() == stored, "the store was written after all"
        _a_restart()
        assert _another_gateway_admits(nonce) == (True, "")
        assert ss.ended_session(nonce) is None


@pytest.mark.asyncio
async def test_sign_out_all_other_devices_keeps_only_this_one() -> None:
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser_a)
        browser_b = gw.device(FIREFOX)
        await gw.sign_in_with_link(browser_b)
        script = await gw.mint_token()

        resp = await browser_a.post("/api/devices/revoke-others", CONFIRM)
        assert resp.status == 200
        # The phone, the second browser, the script's token, and the two links the browsers
        # opened, which are tokens still.
        assert (await resp.json())["revoked"] == 5

        assert await browser_a.signed_in()
        for device in (phone, browser_b):
            error = await _refusal(device)
            assert error["detail"]["reason"] == "signed_out_others"
        assert await gw.bearer_status(script) == 403
        rows = (await (await browser_a.get("/api/devices")).json())["devices"]
        assert [r["name"] for r in rows] == ["Chrome on Mac"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{}, {"confirm": "true"}, {"confirm": False}])
async def test_sign_out_all_other_devices_without_consent_signs_nobody_out(body) -> None:
    """It reaches every paired phone, and each must be paired again — so a bare POST (a
    script's, an agent's, a stray one) is refused, and only the JSON literal `true` consents."""
    async with Gateway() as gw:
        browser_a = gw.device(CHROME)
        await gw.sign_in_with_link(browser_a)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser_a)

        resp = await browser_a.post("/api/devices/revoke-others", body)
        assert resp.status == 400
        assert (await resp.json())["error"]["code"] == "confirmation_required"
        assert await phone.signed_in() and await browser_a.signed_in()


@pytest.mark.asyncio
async def test_a_browser_that_opens_a_new_link_is_still_one_sign_in() -> None:
    """Each gateway start opens a fresh link in the default browser. Without this, every
    restart left the previous one behind as a live session no browser held — a list of
    identical "Chrome on Mac" rows, and a live credential nobody would ever sign out."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        first = await gw.sign_in_with_link(browser, _startup_link())
        replaced = _cookie_nonce(browser)
        await gw.sign_in_with_link(browser, _startup_link())

        rows = (await (await browser.get("/api/devices")).json())["devices"]
        assert [r["name"] for r in rows] == ["Chrome on Mac"], rows
        assert replaced not in ss.load_session_records(), "the replaced sign-in is still live"
        assert await gw.bearer_status(first) == 403, "the startup link it opened is still live"


@pytest.mark.asyncio
async def test_a_browser_session_is_not_a_paired_device() -> None:
    """Listing every session must not widen what only a PAIRED device may do: the origin-less
    websocket upgrade and the browser connector both still require a pairing."""
    from personalclaw.dashboard import ws as ws_mod
    from personalclaw.dashboard.handlers import browse_connector

    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        phone = gw.device(IPHONE)
        await gw.pair(phone, using=browser)

    records = ss.load_session_records()
    browser_request = {
        "session_nonce": next(n for n, r in records.items() if r.issuer != ss.ISSUER_PAIR)
    }
    phone_request = {
        "session_nonce": next(n for n, r in records.items() if r.issuer == ss.ISSUER_PAIR)
    }
    assert ws_mod._paired_device_session(browser_request) == ""
    assert browse_connector._paired_device(browser_request) is None
    assert ws_mod._paired_device_session(phone_request) != ""
    assert browse_connector._paired_device(phone_request) is not None


# ── Every sign-in and sign-out is in the security log ───────────────────


@pytest.mark.asyncio
async def test_every_sign_in_and_sign_out_is_in_the_security_log(sel_events) -> None:
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        link = await gw.sign_in_with_link(browser)
        phone = gw.device(IPHONE)
        device_id = await gw.pair(phone, using=browser)
        second = gw.device(FIREFOX)
        await gw.sign_in_with_link(second)
        nonces = set(ss.load_session_records())
        await browser.post(f"/api/devices/{device_id}/revoke")
        await browser.post("/api/devices/revoke-others", CONFIRM)
        await browser.post("/api/auth/logout")

    signed_in = [e for e in sel_events if e["operation"] == "session_signed_in"]
    signed_out = [e for e in sel_events if e["operation"] == "session_signed_out"]
    assert {e["metadata"]["issuer"] for e in signed_in} >= {"token", "pair"}
    assert all(e["metadata"]["lifetime_secs"] > 0 for e in signed_in)
    reasons = [e["metadata"]["reason"] for e in signed_out]
    assert reasons.count("signed_out_elsewhere") == 1, reasons
    assert "signed_out_others" in reasons and "signed_out" in reasons, reasons
    dumped = json.dumps(sel_events, default=str)
    assert link not in dumped, "a token in the security log is a token in every log shipper"
    # Two links, each still a token, the two browsers' own sign-ins, and the phone.
    assert len(nonces) == 5
    for nonce in nonces:
        assert nonce not in dumped, "the eviction row used to carry the whole nonce"


# ── Lifetimes: what a token is, and how long it lasts ──────────────────


@pytest.mark.asyncio
async def test_a_token_asked_for_without_a_lifetime_lasts_twenty_hours_not_a_year() -> None:
    """A token asked for without a lifetime lasts 20 hours, `personalclaw token`'s default. The
    route used to hand a YEAR to any caller that did not say."""
    async with Gateway() as gw:
        body = await gw.token_response()
    assert body["expires_in"] == 20 * 3600
    payload = json.loads(token_auth._b64url_decode(body["token"].split(".")[0]))
    assert payload["session_exp"] - payload["iat"] == pytest.approx(20 * 3600, abs=5)


@pytest.mark.asyncio
async def test_the_token_route_says_when_it_stops_working() -> None:
    async with Gateway() as gw:
        short = await gw.token_response("?ttl=2h")
        long = await gw.token_response("?ttl=720h")
    now = time.time()
    assert short["expires_at"] == pytest.approx(now + 2 * 3600, abs=10)
    assert short["open_within"] == 2 * 3600, "a 2-hour link cannot be opened for 24"
    assert long["expires_at"] == pytest.approx(now + 720 * 3600, abs=10)
    assert long["open_within"] == token_auth.LINK_WINDOW_SECS


@pytest.mark.asyncio
async def test_a_link_cannot_sign_a_browser_in_once_its_session_has_ended() -> None:
    """The `?token=` path checked only the 24-hour click window, so a 1-hour token opened as a
    link after its hour still signed a browser in (for as long as this process remembered it)."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        token = token_auth.generate_token("owner", ttl_seconds=1)
        await asyncio.sleep(1.5)
        resp = await browser.get(f"/?token={token}")
        assert resp.status == 403


@web.middleware
async def _from_another_device(request: web.Request, handler: Any) -> web.StreamResponse:
    """The address a request came from, as the test names it: a phone on the LAN."""
    peer = request.headers.get("X-Test-Peer", "")
    return await handler(request.clone(remote=peer) if peer else request)  # type: ignore[operator]


#: `dashboard.url` in the cases that set one: the address other devices open.
REMOTE = "https://pc.example.com"
HERE = "run `personalclaw token` on the computer running PersonalClaw"
THERE = "run `personalclaw token --remote` on the computer running PersonalClaw"
#: A phone on the home network.
PHONE = "192.168.1.5"


def _dashboard(
    home: Any, *, url: str = "", proxies: tuple[str, ...] = (), auth: Any = None
) -> None:
    """This home's config: *url* as `dashboard.url` and *proxies* as its trusted proxies."""
    dashboard: dict[str, Any] = {"url": url} if url else {}
    if proxies:
        dashboard["trusted_proxies"] = list(proxies)
    config = {"auth": auth or {}, "dashboard": dashboard}
    (home / "config.json").write_text(json.dumps(config), encoding="utf-8")


async def _from(headers: dict[str, str], path: str = "/api/status", **kw: Any) -> Any:
    """What a device not signed in reads at *path*, sending *headers*: the refusal's sentence, or
    the page's HTML. The middleware is built after the config is written, as the gateway's is."""
    app = _gateway_app()
    app.middlewares.insert(0, _from_another_device)
    app.router.add_post("/api/auth/confirm", auth_h.api_auth_confirm)
    server = TestServer(app)
    await server.start_server()
    device = Device(server, CHROME)
    try:
        if kw.get("signed_in"):
            minted = token_auth.mint_session(
                "owner", 3600, issuer=token_auth.ISSUER_LOGIN, device=_a_phone(), bound=True
            )
            device.pair = minted.pair
            sent = {"Cookie": f"{COOKIE}={minted.token}", "Origin": f"http://localhost:{PORT}"}
            resp = await device.post(path, {"password": PASSWORD}, headers={**sent, **headers})
        else:
            resp = await device.get(path, headers=headers)
        if resp.content_type == "text/html":
            return await resp.text()
        return (await resp.json())["error"]["message"]
    finally:
        await device.http.close()
        await server.close()


def _a_phone() -> ss.DeviceInfo:
    return ss.DeviceInfo(id=ss.new_device_id(), name="Safari on iPhone", kind="mobile")


@pytest.mark.parametrize(
    ("url", "proxies", "headers", "names"),
    [
        pytest.param(REMOTE, (), {"X-Test-Peer": PHONE}, THERE, id="a phone"),
        pytest.param(REMOTE, (), {}, HERE, id="this computer"),
        pytest.param("", (), {"X-Test-Peer": PHONE}, HERE, id="a phone, no dashboard.url"),
        pytest.param(
            "", (), {"X-Test-Peer": "172.17.0.1"}, HERE, id="a container's host, no dashboard.url"
        ),
        pytest.param(
            REMOTE,
            (),
            {
                "X-Test-Peer": PHONE,
                "Host": "127.0.0.1",
                "Origin": "http://127.0.0.1",
                "X-Forwarded-For": "127.0.0.1",
                "X-Real-IP": "127.0.0.1",
            },
            THERE,
            id="a phone whose headers name this computer",
        ),
        pytest.param(
            REMOTE,
            ("127.0.0.1",),
            {"X-Real-IP": "100.64.1.2"},
            THERE,
            id="a phone behind a trusted proxy on this computer",
        ),
        pytest.param(
            REMOTE,
            (),
            {"X-Real-IP": "100.64.1.2"},
            HERE,
            id="X-Real-IP from a proxy that is not trusted",
        ),
    ],
)
@pytest.mark.asyncio
async def test_another_device_is_told_the_command_that_prints_a_link_it_can_open(
    tmp_path, url: str, proxies: tuple[str, ...], headers: dict[str, str], names: str
) -> None:
    """`personalclaw token` prints this computer's 127.0.0.1 link, which a phone cannot open: a
    sentence to another device names `personalclaw token --remote`, the link at `dashboard.url`,
    where there is one. Another device is a peer that is not loopback, or a loopback proxy whose
    `X-Real-IP` it is a listed trusted proxy for; no header from anything else moves it."""
    _dashboard(tmp_path, url=url, proxies=proxies)
    message = await _from(headers)
    assert names in message, message


@pytest.mark.asyncio
async def test_the_login_page_tells_a_phone_the_command_that_prints_a_link_it_can_open(
    tmp_path,
) -> None:
    """/login's hint names the command too: a phone on the home network cannot open the
    127.0.0.1 link `personalclaw token` prints, and /login has no box to paste it into."""
    creds.set_password("owner", PASSWORD)
    _dashboard(tmp_path, url=REMOTE, auth={"login_enabled": True})
    there = await _from({"X-Test-Peer": PHONE}, "/login")
    assert "you can still use <code>personalclaw token --remote</code>." in there, there[-900:]
    here = await _from({}, "/login")
    assert "you can still use <code>personalclaw token</code>." in here, here[-900:]


@pytest.mark.asyncio
async def test_signing_in_again_without_password_sign_in_tells_a_phone_its_command(
    tmp_path,
) -> None:
    """A sign-in confirmed with a password while password sign-in is off is told to sign in with
    a new link, through the command that prints one the device it answers can open."""
    _dashboard(tmp_path, url=REMOTE)
    there = await _from({"X-Test-Peer": PHONE}, "/api/auth/confirm", signed_in=True)
    assert there == (
        "Password sign-in isn’t on here, so sign in again with a new link: run "
        "`personalclaw token --remote` on the computer running PersonalClaw."
    )
    here = await _from({}, "/api/auth/confirm", signed_in=True)
    assert here == (
        "Password sign-in isn’t on here, so sign in again with a new link: run "
        "`personalclaw token` on the computer running PersonalClaw."
    )


# closest: test_an_integration_record_that_fails_names_no_path; not extended because that row reads the route's answer, and here the security log's rows the Audit panel reads  # noqa: E501
@pytest.mark.asyncio
async def test_the_audit_page_shows_the_class_only_of_a_key_or_an_integration_that_fails(
    monkeypatch,
) -> None:
    """The security log's rows for a new key that can't be written and an integration that
    can't be revoked carry the error's class, and neither the rows as stored nor
    /api/security/audit, which the Audit panel reads, nor /api/investigate and the chat's first
    turn it opens, name the home for them."""
    import personalclaw.sel as sel_mod
    from personalclaw.dashboard.handlers import security_audit
    from personalclaw.inbound import tokens

    home = str(ss.sessions_path().parent)
    key = str(ss.key_path())

    def unsaved(*_args: object, **_kwargs: object) -> bool:
        raise tokens.RegistryUnavailable(f"{home}/inbound_tokens.json cannot be written")

    def no_room(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device", key)

    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        monkeypatch.setattr(tokens, "end_integration", unsaved)
        revoked = await browser.post("/api/devices/integrations/surface-mcp/revoke")
        assert revoked.status == 503, await revoked.text()
        monkeypatch.setattr(ss, "write_new_key", no_room)
        replaced = await browser.post("/api/auth/rotate-key", CONFIRM)
        assert replaced.status == 503, await replaced.text()

    marker = Path(home).name
    rows: dict[str, set[tuple[str, str]]] = {}
    for operation in ("integration_revoked", "session_key_replaced"):
        request = make_mocked_request("GET", f"/api/security/audit?operation={operation}")
        page = await security_audit.api_security_audit(request)
        text = page.text or ""
        assert page.status == 200, text
        assert marker not in text, f"the audit page named the home for {operation}"
        events = json.loads(text)["events"]
        rows[operation] = {(e["outcome"], e["error"]) for e in events}
        for event in events:
            status, answer, staged, first_turn = await _investigated(event["event_id"])
            assert status == 200, answer
            assert marker not in answer + staged + first_turn, f"Investigate named it: {operation}"
    assert ("error", "RegistryUnavailable") in rows["integration_revoked"], rows
    assert ("partial", "OSError") in rows["session_key_replaced"], rows
    stored = [r for r in sel_mod.sel()._stored_rows(200) if str(r.get("operation")) in rows]
    assert stored and marker not in json.dumps(stored), "a stored row named the home"


def _boundary_app(home: Path) -> web.Application:
    """The request boundary behind the rail, in front of two routes that meet the home's own
    refusals, each made by its real producer: a lock that is a link, and a file that can't be
    read."""
    from personalclaw import record_files
    from personalclaw.dashboard.request_boundary import request_boundary_middleware
    from personalclaw.durability.home_paths import open_lock

    async def lock(_request: web.Request) -> web.Response:
        with open_lock(home / ".probe.lock"):
            return web.json_response({"ok": True})

    async def read(_request: web.Request) -> web.Response:
        return web.json_response({"held": record_files.read(home / "probe.json")})

    app = web.Application(middlewares=[_keep_answers, request_boundary_middleware()])
    app["local_secret"] = SECRET
    app.router.add_post("/api/probe/lock", lock)
    app.router.add_post("/api/probe/store", read)
    return app


# closest: test_the_token_door_names_the_store_to_this_machine_only; not extended because that is one route's own refusal, and here the request boundary's answer for every route  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "loopback", "secret"),
    [
        ("from elsewhere", False, SECRET),
        ("through a tunnel", True, ""),
        ("from this machine", True, SECRET),
    ],
)
async def test_the_request_boundary_names_a_link_or_a_file_to_this_machine_only(
    tmp_path, monkeypatch, caplog, caller, loopback, secret
) -> None:
    """A tunnel's connector hands a request from anywhere to the gateway on loopback, so only
    loopback AND the local secret is told the link or the file; any other request gets the fixed
    sentence, which names neither, while the boundary's log names each once. The rail checks every
    answer."""
    import personalclaw.dashboard.handlers as handlers
    from personalclaw.dashboard import origin
    from personalclaw.dashboard import request_boundary as boundary

    (tmp_path / ".probe.lock").symlink_to(tmp_path / "nowhere")
    (tmp_path / "probe.json").write_text("{not json", encoding="utf-8")
    if not loopback:
        monkeypatch.setattr(handlers, "is_loopback", lambda _host: False)
        monkeypatch.setattr(origin, "is_loopback", lambda _host: False)
    here = caller == "from this machine"
    # To this machine the file's answer names it by design, and the rail has no entry for that,
    # so that answer is checked in tests/test_an_unreadable_store_file_is_never_written_over.py.
    asked = ("lock",) if here else ("lock", "store")
    said: dict[str, tuple[int, str, str]] = {}
    sent = {"X-Local-Secret": secret} if secret else {}
    caplog.set_level(logging.WARNING)
    async with TestServer(_boundary_app(tmp_path)) as server:
        async with aiohttp.ClientSession(headers=sent) as http:
            for name in asked:
                resp = await http.post(server.make_url(f"/api/probe/{name}"))
                error = (await resp.json())["error"]
                said[name] = (resp.status, error["code"], error["message"])
    if here:
        status, code, message = said["lock"]
        assert (status, code) == (409, "link_in_the_way"), said
        assert message.startswith("Stopped at .probe.lock ("), message
        return
    assert said == {
        "lock": (409, "link_in_the_way", boundary.LINK_STOPPED),
        "store": (409, "store_unreadable", boundary.STORE_UNREAD),
    }, f"a request {caller} was told a path"
    for named in (".probe.lock", "probe.json"):
        assert all(named not in message for _, _, message in said.values()), said
        # The boundary's own line: the producers log the refusal too, under their own names.
        logged = [
            record
            for record in caplog.records
            if record.name == boundary.__name__
            and record.levelno == logging.WARNING
            and named in record.getMessage()
        ]
        assert len(logged) == 1, f"the boundary's log names {named} once, so the cause is kept"


#: A sign-in record holding bytes that aren't UTF-8 text.
_NOT_TEXT = b'{"username": "\xff\xfe"}'


def _password_app() -> web.Application:
    """The password set behind the rail, asked from this machine with no Origin, as the origin
    check trusts. The sign-in in front of it is not what the row reads."""
    app = web.Application(middlewares=[_keep_answers])
    app["local_secret"] = SECRET
    app["allowed_origins"] = {f"http://localhost:{PORT}"}
    app.router.add_post("/api/auth/password", auth_h.api_auth_set_password)
    return app


# closest: test_with_password_sign_in_the_sign_in_page_says_why; not extended because that row signs in with a record that reads, and here a password set meets one that isn't text  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("read", ["the first read", "the write's own read"])
async def test_a_sign_in_record_that_isnt_text_is_answered_without_the_codecs_words(
    monkeypatch, read
) -> None:
    """``load_credentials`` reads the record as UTF-8 text, so a byte that isn't raises the codec's
    error, a ``ValueError``, and a password set used to answer that error's text. Now it answers a
    fixed sentence, whichever read meets it, and the record stays as it was."""
    record = creds.credentials_path()
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_bytes(_NOT_TEXT)
    if read == "the write's own read":
        monkeypatch.setattr(creds, "has_credentials", lambda: False)
        monkeypatch.setattr(creds, "status", lambda: {"username": ""})
        monkeypatch.setattr(auth_h, "require_owner_presence", lambda *_args, **_kwargs: None)
    async with TestServer(_password_app()) as server:
        async with aiohttp.ClientSession() as http:
            sent = {"password": PASSWORD}
            resp = await http.post(server.make_url("/api/auth/password"), json=sent)
            text = await resp.text()
    assert resp.status == 500, text
    assert json.loads(text) == {"error": auth_h.CREDENTIAL_RECORD_UNREAD}, text
    assert "codec" not in text and "byte" not in text, f"{read} answered the codec's words"
    assert record.read_bytes() == _NOT_TEXT, "the record was written over"


# closest: test_the_cli_s_token_on_a_store_it_cannot_read_is_refused_and_names_the_file; not extended because there the CLI's token is refused, and here the desktop's window, which has no other way in, is signed in  # noqa: E501
@pytest.mark.asyncio
@UNREAD
async def test_the_desktop_window_on_a_store_it_cannot_read_is_signed_in_and_nothing_is_written(
    unread,
) -> None:
    """The desktop app's own windows sign in only through ``?for=window``, so a store that can't be
    read or parsed doesn't refuse them: the window's sign-in lives in memory only, and the file and
    the sign-ins it holds stay as they were."""
    async with Gateway() as gw:
        browser = gw.device(CHROME)
        await gw.sign_in_with_link(browser)
        store = ss.sessions_path()
        stored, listed = store.read_bytes(), set(ss.load_session_records())

        with unread():
            before = _the_file(store)
            async with aiohttp.ClientSession() as http:
                resp = await http.get(
                    browser.server.make_url("/api/token/local?for=window"),
                    headers={"X-Local-Secret": SECRET},
                )
                body = await resp.json()
            assert _the_file(store) == before, "the file was written over, moved or replaced"
        assert resp.status == 200, body
        nonce = token_auth.token_nonce(body["token"])
        assert nonce in token_auth._state._nonces, "the window wasn't signed in"
        assert store.read_bytes() == stored
        assert set(ss.load_session_records()) == listed, "the store's sign-ins changed"


async def _investigated(event_id: str) -> tuple[int, str, str, str]:
    """POST /api/investigate for one audit row, as the Audit panel's Investigate sends it, behind
    the rail, then the chat's first turn it opens: the status, the answer's text, the envelope it
    staged for that turn and the model-bound message."""
    from types import SimpleNamespace

    from personalclaw.dashboard.handlers.investigate import register_investigate_routes
    from personalclaw.dashboard.referenced_content import _inject_investigate_context

    session = SimpleNamespace(key="investigation", messages=[])
    state = SimpleNamespace(
        get_or_create_session=lambda: session,
        sessions=SimpleNamespace(set_task_mode=lambda *_args: None),
    )
    app = web.Application(middlewares=[_keep_answers])
    app["state"] = state
    register_investigate_routes(app)
    async with TestServer(app) as server:
        async with aiohttp.ClientSession() as http:
            sent = {"kind": "audit_event", "id": event_id}
            resp = await http.post(server.make_url("/api/investigate"), json=sent)
            answer = await resp.text()
    staged = json.dumps(getattr(session, "_investigate_ctx", None))
    inject: Callable[..., str] = _inject_investigate_context
    first_turn = inject(state, session, "What happened here?")
    return resp.status, answer, staged, first_turn


# closest: test_the_audit_page_shows_the_class_only_of_a_key_or_an_integration_that_fails; not extended because those rows carry what the devices routes write, and here a row carries what its writer was handed  # noqa: E501
@pytest.mark.asyncio
async def test_an_investigated_audit_row_reads_as_the_audit_page_shows_it() -> None:
    """A row's Resources, Error and Metadata reach the Audit page, Investigate's answer, the
    envelope it stages and the chat's first turn masked as the Audit page shows them, the home
    folder as ``~``, whatever the row's writer was handed: a key of a known shape, and a web
    address's login and each value in its query and its fragment, while its host, path and
    parameter names stay."""
    import uuid

    from personalclaw.dashboard.handlers import security_audit
    from personalclaw.sel import redact_event, sel

    keys = {
        "resources": "ghp_" + uuid.uuid4().hex,
        "error": "AKIA" + uuid.uuid4().hex[:16].upper(),
        "metadata": "xoxb-" + uuid.uuid4().hex,
    }
    # Values of no known shape, each too short for the exfiltration check's blob rule.
    sizes = {"token": 32, "key": 24, "code": 20, "sig": 16, "auth_token": 16, "id_token": 16}
    values = {name: uuid.uuid4().hex[:size] for name, size in {**sizes, "fragment": 16}.items()}
    password = uuid.uuid4().hex[:12]
    notes = Path.home() / "notes" / uuid.uuid4().hex[:12]
    # Two addresses, so each query is under the 200 characters the exfiltration check masks whole.
    linked = (
        f"https://search.example.com/find?token={values['token']}&key={values['key']}"
        f"&code={values['code']}&sig={values['sig']}"
    )
    back = (
        f"https://login.example.com/cb?auth_token={values['auth_token']}"
        f"&id_token={values['id_token']}#token={values['fragment']}"
    )
    sel().log_api_access(
        caller="dashboard:main",
        operation="page.opened",
        outcome="denied",
        resources=(
            f"url=https://example.com/?key={keys['resources']} file={notes} next={linked}"
            f" login=https://ada:{password}@intranet.example.com/wiki"
        ),
        error=f"refused with {keys['error']} back={back}",
        metadata={"header": f"Authorization: token {keys['metadata']}"},
    )
    hidden = (*keys.values(), *values.values(), password)
    stored = [r for r in sel()._stored_rows(20) if r.get("operation") == "page.opened"]
    assert len(stored) == 1, stored
    planted = json.dumps(stored[0])
    assert all(secret in planted for secret in hidden) and str(notes) in planted, planted
    # The credential masking alone keeps each value in the query and the fragment.
    masked_alone = json.dumps(redact_event(stored[0]))
    assert all(value in masked_alone for value in values.values()), masked_alone

    page = await security_audit.api_security_audit(
        make_mocked_request("GET", "/api/security/audit?operation=page.opened")
    )
    listed = page.text or ""
    assert page.status == 200, listed
    status, answer, staged, first_turn = await _investigated(stored[0]["event_id"])
    assert status == 200, answer
    kept = (
        "search.example.com/find?token=",
        "&key=",
        "&code=",
        "&sig=",
        "login.example.com/cb?auth_token=",
        "&id_token=",
        "@intranet.example.com/",
    )
    for said in (listed, answer, staged, first_turn):
        assert not [secret for secret in hidden if secret in said], said
        assert all(name in said for name in kept), said
        assert str(Path.home()) not in said and f"~/notes/{notes.name}" in said, said


#: Each route that answers a file it couldn't read itself: its method, path, body, status, code,
#: and the file, which the answer names to this machine only.
_UNREAD_ROUTES: dict[str, tuple[str, str, dict[str, Any] | None, int, str, str]] = {
    "the routing table": (
        "GET",
        "/api/models/routing-policy",
        None,
        500,
        "routing_policy_unreadable",
        "routing_policy.json",
    ),
    "a price reset": (
        "DELETE",
        "/api/models/rates?key=gpt",
        None,
        409,
        "model_rates_unreadable",
        "config.json",
    ),
    "a price set": (
        "PUT",
        "/api/models/rates",
        {"key": "gpt", "in_per_mtok": 1, "out_per_mtok": 1},
        409,
        "model_rates_unreadable",
        "config.json",
    ),
    "the seen marks": ("POST", "/api/chat/seen", {}, 409, "seen_unreadable", "chat_seen.json"),
    "a chat's seen mark": (
        "POST",
        "/api/chat/sessions/c1/seen",
        {},
        409,
        "seen_unreadable",
        "chat_seen.json",
    ),
}


def _unread_route_app(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str, *, rail: bool
) -> web.Application:
    """*route*'s own handler, in front of its file in *home* left as text that isn't JSON."""
    from types import SimpleNamespace

    import personalclaw.config as config_package
    import personalclaw.config.loader as loader
    import personalclaw.dashboard.chat_persistence as chats
    from personalclaw import approval_answer
    from personalclaw.dashboard.chat_seen_routes import api_chat_seen_all, api_chat_session_seen
    from personalclaw.dashboard.handlers.model_rates import register_model_rates_routes
    from personalclaw.dashboard.handlers.model_telemetry import register_model_telemetry_routes

    app = web.Application(middlewares=[_keep_answers] if rail else [])
    app["local_secret"] = SECRET
    (home / _UNREAD_ROUTES[route][5]).write_text("{not json", encoding="utf-8")
    if route == "the routing table":
        monkeypatch.setattr(config_package, "config_dir", lambda: home)
        register_model_telemetry_routes(app)
    elif route.startswith("a price"):
        monkeypatch.setattr(loader, "resolve_config_dir", lambda: home)
        register_model_rates_routes(app)
    else:
        owner = SimpleNamespace(kind=approval_answer.OWNER)
        monkeypatch.setattr(approval_answer, "of_request", lambda _request: owner)
        monkeypatch.setattr(chats, "session_key_exists", lambda _state, _chat: True)
        app["state"] = SimpleNamespace(broadcast_ws=lambda *_args: None)
        app.router.add_post("/api/chat/seen", api_chat_seen_all)
        app.router.add_post("/api/chat/sessions/{session}/seen", api_chat_session_seen)
    return app


# closest: test_the_request_boundary_names_a_link_or_a_file_to_this_machine_only; not extended because those refusals reach the boundary, and these routes answer their own  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("route", sorted(_UNREAD_ROUTES))
@pytest.mark.parametrize(
    ("caller", "loopback", "secret"),
    [
        ("from elsewhere", False, SECRET),
        ("through a tunnel", True, ""),
        ("from this machine", True, SECRET),
    ],
)
async def test_a_route_that_cannot_read_its_own_file_names_it_to_this_machine_only(
    tmp_path, monkeypatch, caplog, route, caller, loopback, secret
) -> None:
    """Only loopback AND the local secret is told the route's own sentence, which names the file;
    any other request is told the fixed one, which names no file and no path, and the log keeps
    the file and the error's kind. The rail checks every answer but this machine's."""
    import personalclaw.dashboard.handlers as handlers
    from personalclaw.dashboard import origin
    from personalclaw.dashboard import request_boundary as boundary

    method, path, body, status, code, file = _UNREAD_ROUTES[route]
    here = caller == "from this machine"
    if not loopback:
        monkeypatch.setattr(handlers, "is_loopback", lambda _host: False)
        monkeypatch.setattr(origin, "is_loopback", lambda _host: False)
    caplog.set_level(logging.WARNING)
    sent = {"X-Local-Secret": secret} if secret else {}
    async with TestServer(_unread_route_app(tmp_path, monkeypatch, route, rail=not here)) as server:
        async with aiohttp.ClientSession(headers=sent) as http:
            resp = await http.request(method, server.make_url(path), json=body)
            error = (await resp.json())["error"]
    assert (resp.status, error["code"]) == (status, code), error
    logged = [
        record.getMessage()
        for record in caplog.records
        if record.name == boundary.__name__ and record.levelno == logging.WARNING
    ]
    assert len(logged) == 1 and f"{file} could not be read" in logged[0], logged
    message = error["message"]
    if here:
        assert file in message and not message.startswith(boundary.FILE_UNREAD), message
        return
    assert message.startswith(boundary.FILE_UNREAD), message
    assert file not in message and tmp_path.name not in message, f"a request {caller} was told"


# closest: test_a_route_that_cannot_read_its_own_file_names_it_to_this_machine_only; not extended because the speech route's refusal names no file to anyone, this machine included  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("caller", "loopback", "secret"),
    [
        ("from elsewhere", False, SECRET),
        ("through a tunnel", True, ""),
        ("from this machine", True, SECRET),
    ],
)
async def test_the_speech_route_names_no_file_when_the_spend_ceiling_cannot_be_read(
    tmp_path, monkeypatch, caller, loopback, secret
) -> None:
    """A spend ceiling that can't be read refuses the speech with the ceiling's own sentence,
    which says only that it could not be verified and the error's class, to every caller."""
    from types import SimpleNamespace

    import personalclaw.dashboard.handlers as handlers
    from personalclaw.dashboard import chat_voice, origin
    from personalclaw.guardrails.budgets import BudgetConfigUnreadable

    if not loopback:
        monkeypatch.setattr(handlers, "is_loopback", lambda _host: False)
        monkeypatch.setattr(origin, "is_loopback", lambda _host: False)
    params = {"enabled": True, "provider": "piper", "voice": "v", "speed": 1.0, "speech_voice": ""}

    async def ready(_provider: str, _voice: str) -> bool:
        return True

    class SpendUnknown:
        """The synthesis, refused by the spend check before its first sentence."""

        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __aiter__(self) -> SpendUnknown:
            return self

        async def __anext__(self) -> tuple[int, str, bytes]:
            raise BudgetConfigUnreadable(OSError(f"cannot open {tmp_path / 'config.json'}"))

    monkeypatch.setattr(chat_voice, "active_voice_params", lambda **_kwargs: params)
    monkeypatch.setattr(chat_voice, "can_speak", ready)
    monkeypatch.setattr(chat_voice, "streaming_voice_reply", SpendUnknown)
    app = web.Application(middlewares=[_keep_answers])
    app["local_secret"] = SECRET
    app["state"] = SimpleNamespace(
        record_spoken=lambda *_args: None, broadcast_ws=lambda *_args: None
    )
    app.router.add_post("/api/voice/synthesize", chat_voice.api_voice_synthesize)
    sent = {"X-Local-Secret": secret} if secret else {}
    async with TestServer(app) as server:
        async with aiohttp.ClientSession(headers=sent) as http:
            resp = await http.post(server.make_url("/api/voice/synthesize"), json={"text": "Hi."})
            error = (await resp.json())["error"]
    assert (resp.status, error["code"]) == (503, "tts_spend_refused"), error
    assert error["message"] == (
        "the spend ceiling could not be verified (OSError), so nothing was spoken."
    ), error
    assert tmp_path.name not in error["message"], f"a request {caller} was told"
