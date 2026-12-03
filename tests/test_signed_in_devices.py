"""A multi-device owner is never silently signed out, and every sign-in is listed.

Measured on main before this change: the gateway kept FIVE live sessions in total and minted every
token into the same pool — the startup link, the harness token, a password sign-in, a paired
phone, every ``personalclaw token``, every ``personalclaw run``, and an app-scoped token for every
request an app's backend proxied. The sixth mint silently signed out the least recently used
session, wherever it was: three ``personalclaw token`` calls signed the owner's browser AND her
paired phone out, and both then read ``403 {"error": "token superseded"}`` — no sentence, and a
Settings → Devices that listed only paired phones, so the evicted browser was never even visible.

These tests drive the real middleware and routes with one cookie jar per device, the way the
persona uses the gateway: a desktop browser, a second browser, a paired phone, the CLI and a
script that mints tokens. They assert what each device SEES, not how the store is laid out.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any
from unittest.mock import MagicMock

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from browser_sign_in import handed_pair, shell

from personalclaw.auth import credentials as creds
from personalclaw.auth import pairing
from personalclaw.dashboard import session_store as ss
from personalclaw.dashboard import token_auth
from personalclaw.dashboard.handlers import auth as auth_h
from personalclaw.dashboard.handlers import core as core_h
from personalclaw.dashboard.handlers import devices as devices_h
from personalclaw.dashboard.pair_refusals import MIN_DESKTOP_VERSION
from personalclaw.dashboard.sign_in_pair import PAIR_HEADER

pytestmark = pytest.mark.deep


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
    (tmp_path / "config.json").write_text(json.dumps({"auth": {}}), encoding="utf-8")
    token_auth.use_persistent_secret()
    token_auth.revoke_all_sessions()
    auth_h.reset_lockouts()
    yield tmp_path
    token_auth.revoke_all_sessions()
    auth_h.reset_lockouts()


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


def _gateway_app(port: int = PORT) -> web.Application:
    """The real token middleware in front of the real sign-in, token and device routes, on a
    gateway started on *port* (0: a port the system picks, as ``--port auto`` starts one)."""
    app = web.Application(middlewares=[token_auth.token_auth_middleware(port=port)])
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
