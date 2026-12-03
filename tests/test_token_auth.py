"""Property tests for dashboard token authentication."""

import json
import logging
import string
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from browser_sign_in import browser_token, pair_of
from yarl import URL

from personalclaw.dashboard.session_store import POOL_CAPS, POOL_TOKEN
from personalclaw.dashboard.sign_in_pair import PAIR_HEADER, bound
from personalclaw.dashboard.token_auth import (
    LINK_WINDOW_SECS,
    MAX_SESSION_TTL_SECS,
    bind_token_ip,
    check_token_ip,
    generate_token,
    is_consumed,
    mark_consumed,
    parse_duration,
    revoke_all_sessions,
    token_auth_middleware,
    try_consume,
    validate_token,
)

pytestmark = pytest.mark.deep


@pytest.fixture(autouse=True)
def clear_nonces():
    """Clear nonces before each test to ensure isolation."""
    revoke_all_sessions()
    yield
    revoke_all_sessions()


URL_SAFE_B64_CHARS = set(string.ascii_letters + string.digits + "-_.")


# -- Token generation round-trip --


@pytest.mark.parametrize("user_id", ["alice", "bob@corp", "user-123", "a", "x" * 200])
def test_generate_then_validate_roundtrip(user_id: str) -> None:
    token = generate_token(user_id, ttl_seconds=60)
    valid, returned_id, reason = validate_token(token)
    assert valid is True
    assert returned_id == user_id
    assert reason == ""


# -- Token URL safety --


@pytest.mark.parametrize("user_id", ["alice", "user/with/slashes", "emoji-☺", "a" * 300])
def test_token_url_safe_chars(user_id: str) -> None:
    token = generate_token(user_id)
    assert all(c in URL_SAFE_B64_CHARS for c in token)


# -- Valid duration parsing --


# Returned as asked, never clamped to MAX_SESSION_TTL_SECS: a longer lifetime is the caller's to
# refuse. Zero is not a lifetime.
@pytest.mark.parametrize("n", [0, 1, 5, 24, 100, 9999])
def test_parse_duration_hours(n: int) -> None:
    assert parse_duration(f"{n}h") == (n * 3600 if n else None)


@pytest.mark.parametrize("n", [0, 1, 5, 30, 60, 9999])
def test_parse_duration_minutes(n: int) -> None:
    assert parse_duration(f"{n}m") == (n * 60 if n else None)


@pytest.mark.parametrize("n", [1, 30, 90, 365])
def test_parse_duration_days(n: int) -> None:
    assert parse_duration(f"{n}d") == n * 86400


def test_a_lifetime_over_the_limit_is_not_minted() -> None:
    with pytest.raises(ValueError, match="at most 90 days"):
        generate_token("user", ttl_seconds=MAX_SESSION_TTL_SECS + 1)


# -- Invalid duration strings rejected --


@pytest.mark.parametrize(
    "s",
    [
        "",
        "h",
        "m",
        "10",
        "10s",
        "10y",
        "abc",
        "-1h",
        "1.5h",
        "1H",
        "1M",
        " 1h",
        "1h ",
        "10hm",
        "h1",
        "m1",
    ],
)
def test_parse_duration_invalid(s: str) -> None:
    assert parse_duration(s) is None


# -- IP binding enforcement --


def test_ip_binding_accepts_same_ip() -> None:
    token = generate_token("user1")
    bind_token_ip(token, "10.0.0.1")
    assert check_token_ip(token, "10.0.0.1") is True


def test_ip_binding_rejects_different_ip() -> None:
    token = generate_token("user2")
    bind_token_ip(token, "10.0.0.1")
    assert check_token_ip(token, "192.168.1.1") is False


def test_unbound_token_accepts_any_ip() -> None:
    token = generate_token("user3")
    assert check_token_ip(token, "10.0.0.1") is True
    assert check_token_ip(token, "192.168.1.1") is True


# -- Token consumption --


def test_consumed_token_returns_true() -> None:
    token = generate_token("user4")
    assert is_consumed(token) is False
    mark_consumed(token)
    assert is_consumed(token) is True


def test_unconsumed_token_returns_false() -> None:
    token = generate_token("user5")
    assert is_consumed(token) is False


def test_try_consume_returns_true_once_then_false() -> None:
    """Verify try_consume atomicity: first call consumes, subsequent calls return False."""
    token = generate_token("user_try_consume")
    assert try_consume(token) is True, "first call should consume the token"
    assert try_consume(token) is False, "second call should report already consumed"
    assert is_consumed(token), "token should be marked consumed"


# -- Additional validation edge cases --


def test_expired_token_rejected() -> None:
    """Token link click window expires — URL no longer valid."""
    with patch("personalclaw.dashboard.token_auth.time") as mock_time:
        mock_time.time.return_value = 1000.0
        token = generate_token("user6", ttl_seconds=3600)
    # Advance past the link click window (LINK_WINDOW_SECS)
    with patch("personalclaw.dashboard.token_auth.time") as mock_time:
        mock_time.time.return_value = 1000.0 + LINK_WINDOW_SECS + 1
        valid, _, reason = validate_token(token)
    assert valid is False
    assert "expired" in reason


def test_session_exp_still_valid_after_link_window() -> None:
    """Cookie-based access uses session_exp, not the link window."""
    with patch("personalclaw.dashboard.token_auth.time") as mock_time:
        mock_time.time.return_value = 1000.0
        token = generate_token("user6b", ttl_seconds=3600)
    # Past link window but within session TTL
    with patch("personalclaw.dashboard.token_auth.time") as mock_time:
        mock_time.time.return_value = 1000.0 + 301
        valid, uid, _ = validate_token(token, use_session_exp=True)
    assert valid is True
    assert uid == "user6b"


def test_tampered_token_rejected() -> None:
    token = generate_token("user7")
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")
    valid, _, reason = validate_token(tampered)
    assert valid is False
    assert reason in ("invalid signature", "invalid encoding")


def test_malformed_token_rejected() -> None:
    valid, _, reason = validate_token("no-dot-here")
    assert valid is False
    assert reason == "malformed token"


# -- Middleware helpers --


async def _ok_handler(request: web.Request) -> web.Response:
    return web.Response(text="ok")


def _make_request(
    path: str = "/",
    query: dict | None = None,
    cookies: dict | None = None,
    remote: str = "127.0.0.1",
    headers: dict | None = None,
    method: str = "GET",
) -> MagicMock:
    """Build a mock aiohttp request."""
    req = MagicMock(spec=web.Request)
    req.path = path
    req.rel_url = URL(path)
    req.query = query or {}
    req.cookies = cookies or {}
    req.remote = remote
    req.headers = headers or {}
    req.method = method
    return req


# -- Middleware accepts valid tokens via query param or cookie --


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["query", "cookie"])
async def test_middleware_accepts_valid_token(via: str) -> None:
    mw = token_auth_middleware()

    if via == "cookie":
        # A browser's sign-in, as its page sends it: the cookie and the pair.
        token = browser_token("testuser", 300)
        req = _make_request(
            cookies={"pc_token_10000": token}, headers={PAIR_HEADER: pair_of(token)}
        )
    else:
        req = _make_request(query={"token": generate_token("testuser", ttl_seconds=300)})

    resp = await mw(req, _ok_handler)
    assert resp.status == 200
    assert resp.text == "ok"


# -- Cookie set with correct attributes on query-param auth --


@pytest.mark.asyncio
async def test_cookie_set_on_query_param_auth() -> None:
    mw = token_auth_middleware()
    token = generate_token("cookieuser", ttl_seconds=300)
    req = _make_request(query={"token": token}, remote="10.0.0.1")

    resp = await mw(req, _ok_handler)
    assert resp.status == 200

    cookie_header = resp.cookies.get("pc_token_10000")
    assert cookie_header is not None
    # The browser's own sign-in, bound to its pair, never the link itself.
    assert cookie_header.value != token
    assert bound(cookie_header.value)
    assert resp.headers["Cache-Control"] == "no-store"
    assert cookie_header["httponly"] is True or "httponly" in str(cookie_header).lower()
    assert cookie_header["samesite"] == "Lax"
    assert cookie_header["path"] == "/"


# -- Cookie not re-set when already matching --


@pytest.mark.asyncio
async def test_cookie_not_reset_when_present() -> None:
    mw = token_auth_middleware()
    token = browser_token("existing", 300)
    # Simulate prior query-param auth
    bind_token_ip(token, "127.0.0.1")
    mark_consumed(token)

    req = _make_request(cookies={"pc_token_10000": token}, headers={PAIR_HEADER: pair_of(token)})
    resp = await mw(req, _ok_handler)
    assert resp.status == 200
    # Cookie should NOT be re-set on cookie-based auth
    assert "pc_token_10000" not in resp.cookies


# -- Static asset paths bypass token validation --


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/assets/style.css",
        "/fonts/dm-sans.woff2",
        "/claw.svg",
    ],
)
async def test_static_assets_bypass_auth(path: str) -> None:
    mw = token_auth_middleware()
    req = _make_request(path=path)  # No token at all
    resp = await mw(req, _ok_handler)
    assert resp.status == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/logo.png",  # retired branding endpoint — must NOT bypass auth anymore
        "/manifest.json",
        "/sw.js",
        "/icon-192.png",
        "/static/app.js",  # retired /static route (dir only holds the dist symlink)
    ],
)
async def test_retired_pwa_paths_require_auth(path: str) -> None:
    mw = token_auth_middleware()
    req = _make_request(path=path)  # No token at all
    resp = await mw(req, _ok_handler)
    assert resp.status in (302, 403)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        "/manifest.webmanifest",
        "/sw.js",
        "/icons/icon.svg",
        "/icons/icon-192.png",
        "/icons/icon-512.png",
    ],
)
async def test_live_pwa_paths_require_auth(path: str) -> None:
    """The phone companion's PWA stays BEHIND the session.

    These paths are live (not retired like the ones above), and none of them is in
    ``_BYPASS_PREFIXES``/``_BYPASS_EXACT`` — deliberately. The companion is
    installable only by the authenticated owner. The cost of that choice is that a
    manifest, which browsers fetch with credentials omitted by default, would 403;
    ``web/index.html`` pays it by declaring the link with
    ``crossorigin="use-credentials"``, which is asserted in
    ``web/src/app/manifest.test.ts``.

    Anyone tempted to add these to a bypass set to "fix installability" should note
    what would then be readable without a session.

    A service worker this gateway didn't serve removes itself
    (``test_a_service_worker_this_gateway_did_not_serve_removes_itself``).
    """
    mw = token_auth_middleware()
    req = _make_request(path=path)  # No token at all
    resp = await mw(req, _ok_handler)
    assert resp.status in (302, 403)
    checked = await mw(_make_request(path=path, headers={"Service-Worker": "script"}), _ok_handler)
    assert checked.status == 200
    assert "registration.unregister()" in checked.text, "an update check got the real worker"


# -- Loopback connections still require a token (port-forward safety) --


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/", "/api/status", "/some/page"])
async def test_loopback_requires_token(path: str) -> None:
    mw = token_auth_middleware()
    req = _make_request(path=path)  # No token, loopback
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_internal_path_trusts_loopback() -> None:
    secret = "test-secret-123"
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret=secret
    )
    req = _make_request(path="/api/spawn", headers={"X-Internal-Secret": secret})
    resp = await mw(req, _ok_handler)
    assert resp.status == 200


@pytest.mark.asyncio
async def test_internal_path_non_loopback_denied_in_local_only_mode() -> None:
    """Default local_only=True denies non-loopback even with valid secret."""
    secret = "test-secret-123"
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret=secret
    )
    req = _make_request(path="/api/spawn", remote="10.0.0.1", headers={"X-Internal-Secret": secret})
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_internal_path_non_loopback_cookie_auth_when_not_local_only() -> None:
    """When local_only=False, non-loopback with valid cookie is granted."""
    token = browser_token("testuser", 300)
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret="s", local_only=False
    )
    req = _make_request(
        path="/api/spawn",
        remote="10.0.0.1",
        cookies={"pc_token_10000": token},
        headers={PAIR_HEADER: pair_of(token)},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 200


@pytest.mark.asyncio
async def test_internal_path_non_loopback_no_cookie_denied() -> None:
    """When local_only=False, non-loopback without cookie is denied."""
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret="s", local_only=False
    )
    req = _make_request(path="/api/spawn", remote="10.0.0.1")
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_internal_path_non_loopback_wrong_secret_denied() -> None:
    """When local_only=False, wrong X-Internal-Secret is denied even with cookie."""
    token = browser_token("testuser", 300)
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret="real", local_only=False
    )
    req = _make_request(
        path="/api/spawn",
        remote="10.0.0.1",
        headers={PAIR_HEADER: pair_of(token), "X-Internal-Secret": "wrong"},
        cookies={"pc_token_10000": token},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_internal_path_non_loopback_valid_secret_and_cookie_granted() -> None:
    """Both valid secret and valid cookie on non-loopback → granted."""
    token = browser_token("testuser", 300)
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret="real", local_only=False
    )
    req = _make_request(
        path="/api/spawn",
        remote="10.0.0.1",
        headers={PAIR_HEADER: pair_of(token), "X-Internal-Secret": "real"},
        cookies={"pc_token_10000": token},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 200


@pytest.mark.asyncio
async def test_internal_path_non_loopback_valid_secret_no_cookie_denied() -> None:
    """Valid secret alone is not enough for non-loopback; cookie is still required."""
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret="real", local_only=False
    )
    req = _make_request(
        path="/api/spawn",
        remote="10.0.0.1",
        headers={"X-Internal-Secret": "real"},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_internal_path_rejects_wrong_secret() -> None:
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret="real-secret"
    )
    req = _make_request(path="/api/spawn", headers={"X-Internal-Secret": "wrong-secret"})
    resp = await mw(req, _ok_handler)
    assert resp.status == 403
    assert json.loads(resp.body)["error"]["code"] == "internal_secret_invalid"


@pytest.mark.asyncio
async def test_an_internal_route_matches_its_parameters() -> None:
    """``GET /api/spawn/{agent_id}`` admits the credential for an agent id, as routed."""
    secret = "test-secret-123"
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn/{agent_id}"}), internal_secret=secret
    )
    req = _make_request(path="/api/spawn/abc123", headers={"X-Internal-Secret": secret})
    resp = await mw(req, _ok_handler)
    assert resp.status == 200


@pytest.mark.asyncio
async def test_an_internal_route_opens_no_route_under_it() -> None:
    """🔴 An entry was a path prefix: ``/api/spawn`` opened ``/api/spawn/{agent_id}`` and every
    other route under it. It opens the one route it names, and says so to a call anywhere else."""
    secret = "test-secret-123"
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret=secret
    )
    req = _make_request(path="/api/spawn/abc123", headers={"X-Internal-Secret": secret})
    resp = await mw(req, _ok_handler)
    assert resp.status == 403
    assert json.loads(resp.body)["error"]["code"] == "internal_route_refused"


@pytest.mark.asyncio
async def test_an_internal_route_opens_no_other_method_on_it() -> None:
    """Stopping a nudge loop is one method on its route; changing the loop is another."""
    secret = "test-secret-123"
    mw = token_auth_middleware(
        mixed_internal_routes=frozenset({"DELETE /api/autonudge/{loop_id}"}), internal_secret=secret
    )
    stop = _make_request(
        path="/api/autonudge/l1", method="DELETE", headers={"X-Internal-Secret": secret}
    )
    assert (await mw(stop, _ok_handler)).status == 200
    change = _make_request(
        path="/api/autonudge/l1", method="PATCH", headers={"X-Internal-Secret": secret}
    )
    resp = await mw(change, _ok_handler)
    assert resp.status == 403
    assert json.loads(resp.body)["error"]["code"] == "internal_route_refused"


@pytest.mark.parametrize("entry", ["/api/spawn", "GET api/spawn", "FETCH /api/spawn", ""])
def test_an_internal_route_that_is_not_one_refuses_to_start(entry: str) -> None:
    with pytest.raises(ValueError, match="an internal route is written"):
        token_auth_middleware(internal_routes=frozenset({entry}))


@pytest.mark.asyncio
async def test_internal_path_does_not_match_sibling_prefix() -> None:
    """GET /api/spawnfoo must NOT be treated as internal via /api/spawn."""
    secret = "test-secret-123"
    mw = token_auth_middleware(
        internal_routes=frozenset({"GET /api/spawn"}), internal_secret=secret
    )
    req = _make_request(path="/api/spawnfoo", headers={"X-Internal-Secret": secret})
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


# -- Mixed internal routes (loopback MCP + non-loopback browser) --


@pytest.mark.asyncio
async def test_mixed_path_loopback_with_secret_granted() -> None:
    """MCP path: loopback + X-Internal-Secret → granted via fast-path."""
    secret = "test-secret-123"
    mw = token_auth_middleware(
        mixed_internal_routes=frozenset({"GET /api/spawn"}), internal_secret=secret
    )
    req = _make_request(path="/api/spawn", headers={"X-Internal-Secret": secret})
    resp = await mw(req, _ok_handler)
    assert resp.status == 200


@pytest.mark.asyncio
async def test_mixed_path_non_loopback_with_valid_cookie_granted() -> None:
    """DCV/SSH-forwarded browser: non-loopback + valid cookie → granted (no false banner)."""
    mw = token_auth_middleware(mixed_internal_routes=frozenset({"GET /api/spawn"}))
    token = browser_token("dcvuser", 300)
    bind_token_ip(token, "10.0.0.1")
    mark_consumed(token)
    req = _make_request(
        path="/api/spawn",
        remote="10.0.0.1",
        cookies={"pc_token_10000": token},
        headers={PAIR_HEADER: pair_of(token)},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 200


@pytest.mark.asyncio
async def test_mixed_path_non_loopback_without_cookie_denied() -> None:
    """Non-loopback + no cookie → still denied (security preserved)."""
    mw = token_auth_middleware(mixed_internal_routes=frozenset({"GET /api/spawn"}))
    req = _make_request(path="/api/spawn", remote="10.0.0.1")
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_strict_path_non_loopback_still_hard_denied() -> None:
    """Strict internal path: non-loopback → hard-denied even with valid cookie
    (invariant: machine-to-machine isolation preserved)."""
    mw = token_auth_middleware(internal_routes=frozenset({"POST /api/send-message"}))
    token = browser_token("someone_else", 300)
    bind_token_ip(token, "10.0.0.1")
    mark_consumed(token)
    req = _make_request(
        path="/api/send-message",
        method="POST",
        remote="10.0.0.1",
        cookies={"pc_token_10000": token},
        headers={PAIR_HEADER: pair_of(token)},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


# -- Nonce-based token invalidation --


TOKEN_LIMIT = POOL_CAPS[POOL_TOKEN]


def test_the_idlest_token_is_signed_out_past_the_token_limit() -> None:
    """One token beyond the TOKEN limit signs out the least recently used token — and only
    one, and only a token (the per-kind limits are tested in test_signed_in_devices.py)."""
    tokens = [generate_token("user1") for _ in range(TOKEN_LIMIT + 1)]
    valid_old, _, reason = validate_token(tokens[0])
    valid_new, _, _ = validate_token(tokens[-1])
    assert not valid_old, f"the idlest token should go after {TOKEN_LIMIT + 1} mints"
    assert reason == "signed out"
    assert valid_new, "most recently issued token should remain valid"
    # Verify second-oldest survives (only one signed out)
    valid_survivor, _, _ = validate_token(tokens[1])
    assert valid_survivor, "second-oldest token should survive when only one is signed out"


def test_concurrent_tokens_within_limit_all_valid() -> None:
    """Up to the token limit, every token stays valid."""
    tokens = [generate_token(f"user{i}") for i in range(TOKEN_LIMIT)]
    for i, token in enumerate(tokens):
        valid, uid, _ = validate_token(token)
        assert valid, f"token {i} should be valid within the limit"
        assert uid == f"user{i}"


def test_token_rejected_when_no_nonces_registered() -> None:
    """Verify deny-by-default: after signing everyone out, the token is refused — and the
    refusal knows why, so the device that held it can be told."""
    token = generate_token("user1")
    revoke_all_sessions()
    valid, _, reason = validate_token(token)
    assert not valid
    assert reason == "signed out"


def test_evict_expired_removes_old_entries() -> None:
    """Verify evict_expired removes expired IP bindings, consumed tokens, and nonces."""
    from personalclaw.dashboard.token_auth import _state

    # Generate a token and bind IP / mark consumed
    token = generate_token("evict_user")
    bind_token_ip(token, "10.0.0.1", session_exp=1000.0)  # Already expired
    mark_consumed(token, session_exp=1000.0)  # Already expired

    # Manually add an expired nonce
    with _state._lock:
        _state._nonces["expired_nonce"] = 1000.0  # Already expired

    # Evict with current time > 1000
    _state.evict_expired(2000.0)

    # Verify expired entries were removed
    with _state._lock:
        assert token not in _state._ip_bindings, "expired IP binding should be evicted"
        assert token not in _state._consumed, "expired consumed token should be evicted"
        assert "expired_nonce" not in _state._nonces, "expired nonce should be evicted"


def test_token_reusable_across_multiple_validations() -> None:
    token = generate_token("user1")
    for _ in range(5):
        valid, _, _ = validate_token(token)
        assert valid, "same token should be reusable across browsers/tabs/apps"


def test_active_nonce_survives_eviction_via_refresh() -> None:
    """Using a token marks it recently seen, so the limit signs out an idle one instead."""
    old_token = generate_token("old_user")
    # Fill remaining slots
    for i in range(TOKEN_LIMIT - 1):
        generate_token(f"filler{i}")
    # old_token is now the oldest — validate it to refresh its position
    valid, _, _ = validate_token(old_token, use_session_exp=True)
    assert valid, "old token should still be valid before overflow"
    # Generate one more to trigger eviction — old_token should survive
    generate_token("overflow")
    valid_after, _, reason = validate_token(old_token, use_session_exp=True)
    assert valid_after, f"actively-used token should survive eviction, got: {reason}"


# -- /api/* paths get JSON 403, non-API GET paths get HTML 403 --


@pytest.mark.asyncio
async def test_api_path_gets_json_403() -> None:
    mw = token_auth_middleware()
    req = _make_request(path="/api/status", remote="10.0.0.1")  # No token
    resp = await mw(req, _ok_handler)
    assert resp.status == 403
    assert resp.content_type == "application/json"


@pytest.mark.asyncio
async def test_non_api_path_gets_html_403() -> None:
    mw = token_auth_middleware()
    req = _make_request(path="/dashboard", remote="10.0.0.1")  # No token
    resp = await mw(req, _ok_handler)
    assert resp.status == 403
    assert resp.content_type == "text/html"


# -- Non-local mode forces token auth for all requests --


@pytest.mark.asyncio
async def test_query_param_token_reusable_across_requests() -> None:
    """Same token can be used from multiple browsers/tabs/apps."""
    mw = token_auth_middleware()
    token = generate_token("reuse_user", ttl_seconds=300)

    # First use: succeeds
    req1 = _make_request(query={"token": token}, remote="10.0.0.1")
    resp1 = await mw(req1, _ok_handler)
    assert resp1.status == 200

    # Second use of the same token via query param: also succeeds
    req2 = _make_request(query={"token": token}, remote="10.0.0.1")
    resp2 = await mw(req2, _ok_handler)
    assert resp2.status == 200


@pytest.mark.asyncio
async def test_non_local_requires_auth() -> None:
    """Non-loopback clients require auth."""
    mw = token_auth_middleware()
    req = _make_request(path="/", remote="10.0.0.1")  # No token
    resp = await mw(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_non_local_accepts_valid_token() -> None:
    """Non-loopback clients with valid tokens are granted access."""
    mw = token_auth_middleware()
    token = generate_token("remote_user", ttl_seconds=300)
    req = _make_request(query={"token": token}, remote="10.0.0.1")
    resp = await mw(req, _ok_handler)
    assert resp.status == 200
    assert resp.text == "ok"


# -- api_logout handler tests --


@pytest.mark.asyncio
async def test_api_logout_success_from_loopback() -> None:
    """POST /api/logout succeeds from loopback with valid secret."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from personalclaw.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "test-secret-123"
    app.router.add_post("/api/logout", api_logout)

    # Generate a token first so there's something to revoke
    generate_token("user1")

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/logout",
            json={},
            headers={"X-Local-Secret": "test-secret-123"},
        )
        assert resp.status == 200
        data = await resp.json()
        assert data["ok"] is True


@pytest.mark.asyncio
async def test_api_logout_rejects_non_loopback() -> None:
    """POST /api/logout rejects requests from non-loopback IPs."""
    from unittest.mock import patch

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from personalclaw.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "test-secret-123"
    app.router.add_post("/api/logout", api_logout)

    async with TestClient(TestServer(app)) as client:
        # Patch is_loopback to return False (simulating non-loopback request)
        with patch("personalclaw.dashboard.handlers.is_loopback", return_value=False):
            resp = await client.post(
                "/api/logout",
                json={},
                headers={"X-Local-Secret": "test-secret-123"},
            )
            assert resp.status == 403
            data = await resp.json()
            assert data["error"] == "loopback only"


@pytest.mark.asyncio
async def test_api_logout_rejects_invalid_secret() -> None:
    """POST /api/logout rejects requests with invalid secret."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from personalclaw.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "correct-secret"
    app.router.add_post("/api/logout", api_logout)

    async with TestClient(TestServer(app)) as client:
        resp = await client.post(
            "/api/logout",
            json={},
            headers={"X-Local-Secret": "wrong-secret"},
        )
        assert resp.status == 403
        data = await resp.json()
        assert data["error"] == "invalid secret"


@pytest.mark.asyncio
async def test_api_logout_rejects_missing_secret() -> None:
    """POST /api/logout rejects requests without secret header."""
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer

    from personalclaw.dashboard.handlers import api_logout

    app = web.Application()
    app["local_secret"] = "correct-secret"
    app.router.add_post("/api/logout", api_logout)

    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/logout", json={})
        assert resp.status == 403
        data = await resp.json()
        assert data["error"] == "invalid secret"


# -- Port-specific cookie names prevent multi-server collision --


@pytest.mark.asyncio
async def test_different_ports_use_different_cookie_names() -> None:
    """Two servers on different ports must not share cookies (RFC 6265 §8.5)."""
    mw_a = token_auth_middleware(port=7777)
    mw_b = token_auth_middleware(port=6777)
    token_a = generate_token("user_a", ttl_seconds=300)
    token_b = generate_token("user_b", ttl_seconds=300)

    # Server A sets pc_token_7777
    req_a = _make_request(query={"token": token_a}, remote="127.0.0.1")
    resp_a = await mw_a(req_a, _ok_handler)
    assert resp_a.status == 200
    assert "pc_token_7777" in resp_a.cookies
    assert "pc_token_6777" not in resp_a.cookies
    # Verify legacy pc_token cookie is expired on upgrade
    legacy = resp_a.cookies.get("pc_token")
    assert legacy is not None, "Legacy pc_token cookie should be set for expiration"
    assert legacy["max-age"] == "0"

    # Server B sets pc_token_6777
    req_b = _make_request(query={"token": token_b}, remote="127.0.0.1")
    resp_b = await mw_b(req_b, _ok_handler)
    assert resp_b.status == 200
    assert "pc_token_6777" in resp_b.cookies
    assert "pc_token_7777" not in resp_b.cookies


@pytest.mark.asyncio
async def test_wrong_port_cookie_rejected() -> None:
    """Server A must reject a cookie set by server B (different port suffix)."""
    mw_a = token_auth_middleware(port=7777)
    token_b = browser_token("user_b", 300)
    bind_token_ip(token_b, "127.0.0.1")
    mark_consumed(token_b)

    # Send server B's cookie to server A — wrong cookie name
    req = _make_request(
        cookies={"pc_token_6777": token_b},
        headers={PAIR_HEADER: pair_of(token_b)},
        remote="127.0.0.1",
    )
    resp = await mw_a(req, _ok_handler)
    assert resp.status == 403


@pytest.mark.asyncio
async def test_non_default_port_full_cycle() -> None:
    """Full query-param → cookie-set → cookie-read cycle on non-default port."""
    mw = token_auth_middleware(port=6777)
    token = generate_token("user_6777", ttl_seconds=300)

    # Step 1: query-param auth sets cookie
    req1 = _make_request(query={"token": token}, remote="10.0.0.1")
    resp1 = await mw(req1, _ok_handler)
    assert resp1.status == 200
    cookie = resp1.cookies.get("pc_token_6777")
    assert cookie is not None
    assert cookie.value != token and bound(cookie.value)

    # Step 2: cookie-based auth on subsequent request, with the pair the page kept
    req2 = _make_request(
        cookies={"pc_token_6777": cookie.value},
        headers={PAIR_HEADER: pair_of(cookie.value)},
        remote="10.0.0.1",
    )
    resp2 = await mw(req2, _ok_handler)
    assert resp2.status == 200


# -- Layered app identity (untrusted-app sandbox) --


def _capturing_request(**kw):
    """A mock request whose item-assignment is backed by a real dict, so a test
    can read what the middleware set for request['app']/['user']. MagicMock passes
    the mock as the first arg to an assigned attribute, so the funcs absorb it."""
    req = _make_request(**kw)
    store: dict = {}
    req.__setitem__ = lambda _self, k, v: store.__setitem__(k, v)
    req.get = lambda _self, k, default=None: store.get(k, default)
    req._store = store
    # Read via the backing store directly (the mock's .get is bound with _self).
    req.read_store = store
    return req


@pytest.mark.asyncio
async def test_app_token_bearer_sets_request_app() -> None:
    """An owner cookie + an app-scoped Bearer token → request['app'] adopts the
    app claim (owner user unchanged). This is how an app's fetch is scoped."""
    mw = token_auth_middleware()
    owner = browser_token("alice", 300)
    bind_token_ip(owner, "127.0.0.1")
    mark_consumed(owner)
    app_tok = generate_token("alice", ttl_seconds=300, app="notes")
    req = _capturing_request(
        cookies={"pc_token_10000": owner},
        headers={PAIR_HEADER: pair_of(owner), "Authorization": f"Bearer {app_tok}"},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 200
    assert req.read_store.get("user") == "alice"
    assert req.read_store.get("app") == "notes"


@pytest.mark.asyncio
async def test_app_token_via_query_param_sets_request_app() -> None:
    """The /api/ws handshake can't set headers, so the app token rides ?app_token=."""
    mw = token_auth_middleware()
    owner = browser_token("alice", 300)
    bind_token_ip(owner, "127.0.0.1")
    mark_consumed(owner)
    app_tok = generate_token("alice", ttl_seconds=300, app="notes")
    req = _capturing_request(
        cookies={"pc_token_10000": owner},
        headers={PAIR_HEADER: pair_of(owner)},
        query={"app_token": app_tok},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 200
    assert req.read_store.get("app") == "notes"


@pytest.mark.asyncio
async def test_app_token_for_other_user_is_ignored() -> None:
    """An app token minted for a DIFFERENT owner must NOT scope this session — a
    layered token can only narrow within the SAME authenticated user."""
    mw = token_auth_middleware()
    owner = browser_token("alice", 300)
    bind_token_ip(owner, "127.0.0.1")
    mark_consumed(owner)
    foreign = generate_token("mallory", ttl_seconds=300, app="notes")
    req = _capturing_request(
        cookies={"pc_token_10000": owner},
        headers={PAIR_HEADER: pair_of(owner), "Authorization": f"Bearer {foreign}"},
    )
    resp = await mw(req, _ok_handler)
    assert resp.status == 200
    assert req.read_store.get("user") == "alice"
    assert req.read_store.get("app", "") == ""  # foreign app token ignored


# -- #2948: an allow REASON on a successful auth must not land in SEL's `error` field --


def _bypass_capturing_request(**kw):
    """Like ``_capturing_request`` but also backs ``__getitem__``.

    The local-network-bypass branch does ``request["user"] = request.get("user")
    or f"local-net:{ip}"`` and then immediately reads back ``request["user"]`` (item
    syntax, not ``.get()``) to pass to ``_log_auth``. ``_capturing_request`` only
    backs ``.get()``/``__setitem__``, so a plain ``MagicMock``'s default
    ``__getitem__`` would hand ``_log_auth`` an unrelated ``MagicMock`` — which
    silently fails the SEL write with "not JSON serializable" and would let this
    regression test's assertions read a stale event from a different writer
    instead of the bypass path's own record.
    """
    req = _make_request(**kw)
    store: dict = {}
    # `__setitem__`/`__getitem__` are magic methods: MagicMock self-injects when they are
    # reassigned this way, so the lambda needs the `_self` placeholder. `.get` is a plain
    # attribute — no dunder dispatch, so no self-injection, and a leading `_self` there
    # would eat the real `k` argument.
    req.__setitem__ = lambda _self, k, v: store.__setitem__(k, v)
    req.__getitem__ = lambda _self, k: store[k]
    req.get = lambda k, default=None: store.get(k, default)
    return req


@pytest.mark.asyncio
async def test_local_network_bypass_records_reason_not_error(monkeypatch) -> None:
    """A local-network-bypass auth is a success — ``personalclaw security events``
    must not print an ``error:`` line under its ``-> ok`` row. The allow reason
    still needs to be visible, just under ``metadata.reason``, not ``error``."""
    from personalclaw.sel import sel

    monkeypatch.setenv("PERSONALCLAW_BYPASS_LOCAL_NETWORKS", "1")
    mw = token_auth_middleware()
    req = _bypass_capturing_request(path="/api/spawn", remote="192.168.1.5")

    resp = await mw(req, _ok_handler)

    assert resp.status == 200
    event = sel().recent(limit=1)[0]
    assert event["outcome"] == "ok"
    assert event["error"] == ""
    assert event["metadata"] == {"reason": "local-network bypass"}


@pytest.mark.asyncio
async def test_the_local_network_bypass_refuses_the_credential_where_every_install_does(
    monkeypatch,
) -> None:
    """🔴 The development server runs with the bypass, which admitted a tool's call before its
    credential was looked at: a call every install refused worked there, so it was never seen
    failing. It is refused there too now. A listed operation, and a request carrying no
    credential, are admitted as before."""
    monkeypatch.setenv("PERSONALCLAW_BYPASS_LOCAL_NETWORKS", "1")
    mw = token_auth_middleware(
        mixed_internal_routes=frozenset({"GET /api/lessons"}), internal_secret="s"
    )
    unlisted = _bypass_capturing_request(path="/api/status", headers={"X-Internal-Secret": "s"})
    resp = await mw(unlisted, _ok_handler)
    assert resp.status == 403
    assert json.loads(resp.body)["error"]["code"] == "internal_route_refused"

    listed = _bypass_capturing_request(path="/api/lessons", headers={"X-Internal-Secret": "s"})
    assert (await mw(listed, _ok_handler)).status == 200
    browser = _bypass_capturing_request(path="/api/status")
    assert (await mw(browser, _ok_handler)).status == 200


@pytest.mark.asyncio
async def test_internal_path_cookie_auth_no_secret_header_records_reason_not_error() -> None:
    """The no-secret-header cookie-auth branch on an internal path is also a
    success path that used to stuff its allow reason into ``error`` (#2948)."""
    from personalclaw.sel import sel

    token = browser_token("browseruser", 300)
    bind_token_ip(token, "127.0.0.1")
    mark_consumed(token)
    mw = token_auth_middleware(internal_routes=frozenset({"GET /api/spawn"}), internal_secret="s")
    req = _make_request(
        path="/api/spawn", cookies={"pc_token_10000": token}, headers={PAIR_HEADER: pair_of(token)}
    )

    resp = await mw(req, _ok_handler)

    assert resp.status == 200
    events = sel().recent(limit=10)
    internal_auth_events = [e for e in events if e["operation"] == "internal_auth"]
    assert internal_auth_events, "expected an internal_auth SEL row"
    granted = internal_auth_events[0]
    assert granted["outcome"] == "granted"
    assert granted["error"] == ""
    assert granted["metadata"] == {"reason": "cookie auth (no secret header)"}


# -- A refusal leaves a line in the gateway log --
#
# The security log held every refusal, and the gateway log none: it runs at WARNING with aiohttp's
# access log held there, so an operator reading `personalclaw logs` after a user reported a 403
# found no trace of it.


@pytest.fixture()
def refusal_lines(monkeypatch):
    """A fresh set of windows, so a refusal an earlier test made is not counted into this one's."""
    from personalclaw.dashboard import refusal_log

    lines = refusal_log.RefusalLines()
    monkeypatch.setattr(refusal_log, "REFUSALS", lines)
    return lines


def _gateway_warnings(caplog) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and r.name.startswith("personalclaw")
    ]


@pytest.mark.asyncio
async def test_a_refused_request_leaves_one_line_in_the_gateway_log(refusal_lines, caplog) -> None:
    """🔴 Red before: the 403 wrote its security log row and no log line at all."""
    mw = token_auth_middleware()
    with caplog.at_level(logging.WARNING):
        resp = await mw(_make_request(path="/api/sessions"), _ok_handler)

    assert resp.status == 403
    (line,) = _gateway_warnings(caplog)
    assert line.startswith("Refused GET /api/sessions from 127.0.0.1: ")
    assert line.endswith("Its full record: personalclaw security events.")


@pytest.mark.asyncio
async def test_a_refusal_line_never_carries_the_credential_or_the_query(
    refusal_lines, caplog
) -> None:
    presented = "pc_not-a-real-token.abc123"
    req = _make_request(path="/api/sessions", query={"token": presented})
    req.rel_url = URL(f"/api/sessions?token={presented}&q=private-words")
    mw = token_auth_middleware()
    with caplog.at_level(logging.WARNING):
        assert (await mw(req, _ok_handler)).status == 403

    (line,) = _gateway_warnings(caplog)
    assert "GET /api/sessions from" in line
    assert presented not in line and "?" not in line and "private-words" not in line


@pytest.mark.asyncio
async def test_a_burst_of_refusals_is_one_line_and_a_count(refusal_lines, caplog) -> None:
    """A scan costs one line per caller and reason in a window, then one count when it closes."""
    mw = token_auth_middleware()
    with caplog.at_level(logging.WARNING):
        for _ in range(50):
            req = _make_request(path="/api/sessions", remote="10.0.0.9")
            assert (await mw(req, _ok_handler)).status == 403
        assert len(_gateway_warnings(caplog)) == 1
        refusal_lines.flush()

    first, count = _gateway_warnings(caplog)
    assert first.startswith("Refused GET /api/sessions from 10.0.0.9: ")
    assert count.startswith("Refused 49 more request(s) from 10.0.0.9 within 60s: ")


def test_refusals_from_many_callers_are_bounded_too(caplog) -> None:
    """Past the open-window limit, further callers are counted together, so a scan from many
    addresses is bounded as one from a single address is."""
    from personalclaw.dashboard.refusal_log import RefusalLines

    lines = RefusalLines(max_open=3)
    with caplog.at_level(logging.WARNING):
        for i in range(10):
            lines.say(_make_request(path="/api/sessions", remote=f"10.0.1.{i}"), "auth_required")
        lines.flush()

    said = _gateway_warnings(caplog)
    assert len(said) == 5, said
    assert "Refusals from further callers are counted" in said[3]
    assert said[4].startswith("Refused 6 more request(s) from other callers within 60s.")


@pytest.mark.asyncio
async def test_a_file_routes_refused_path_is_said_too(refusal_lines, caplog) -> None:
    """The file routes refuse a path themselves, past token auth: the middleware just inside it
    says their 403s, with the code the body carries and without the path asked for."""
    from aiohttp.test_utils import TestClient, TestServer

    from personalclaw.dashboard.handlers import api_browse_dirs
    from personalclaw.dashboard.refusal_log import refusal_line_middleware

    app = web.Application(middlewares=[refusal_line_middleware])
    app.router.add_get("/api/browse-dirs", api_browse_dirs)
    with (
        patch("personalclaw.dashboard.handlers.sel", MagicMock()),
        caplog.at_level(logging.WARNING),
    ):
        async with TestClient(TestServer(app)) as client:
            resp = await client.get("/api/browse-dirs?path=/etc")
            assert resp.status == 403

    (line,) = _gateway_warnings(caplog)
    assert line.startswith("Refused GET /api/browse-dirs from 127.0.0.1: path_protected (")
    assert "/etc" not in line


def test_an_origin_refusal_is_said_too(refusal_lines, caplog) -> None:
    """🔴 Red before: the origin check refuses a state-changing request outside token auth, and
    outside the middleware inside it, so its 403 left no line: a proxy that drops `Origin`, or a
    sign-in from another origin."""
    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard.origin import origin_refusal

    request = make_mocked_request(
        "POST", "/api/auth/login?next=/x", headers={"Origin": "http://evil.example"}
    )
    with caplog.at_level(logging.WARNING):
        resp = origin_refusal(request)

    assert resp.status == 403
    (line,) = _gateway_warnings(caplog)
    assert line.startswith("Refused POST /api/auth/login from ")
    assert ": auth_origin_not_allowed. " in line and "next=" not in line
