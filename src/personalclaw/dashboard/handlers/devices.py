"""Device pairing + Settings → Devices, the list of everything signed in.

Seven routes. Five are about sessions, the one credential a device holds:

* ``POST /api/devices/pair/start``      — owner-authenticated; mints a code + QR payload
* ``POST /api/devices/pair/complete``   — auth-EXEMPT; the device redeems the code for a session
* ``GET  /api/devices``                 — owner-authenticated; every signed-in device and token
* ``POST /api/devices/{id}/revoke``     — owner-authenticated; signs one of them out
* ``POST /api/devices/revoke-others``   — owner-authenticated, ``{"confirm": true}``; signs out
  all but the caller

Two are about the tokens an external agent reaches an inbound surface with, which
are not sessions and never were — but the owner asking "what can reach this gateway?" asks it
here, so they are listed here too, each with when it stops working and a revoke:

* ``GET  /api/devices/integrations``              — owner-authenticated; every integration token
* ``POST /api/devices/integrations/{id}/revoke``  — owner-authenticated; revokes one of them

**There is no device token.** A paired device gets an ordinary session cookie from the same
:func:`token_auth.mint_session` every door uses; pairing names its door (``issuer="pair"``)
and its device. That is the load-bearing decision: a second credential type would need its own
expiry, its own revocation list, its own middleware branch and its own bugs, and the first time
the two disagreed the device would be authenticated by one and unknown to the other. The list
is therefore a VIEW over `sessions.json`, which is why "sign out" and "the session is gone"
cannot drift apart — they are the same write.

**The list is every sign-in, not only the paired ones.** It used to show paired
phones alone, so the owner's own browsers, the desktop app and every token a script minted —
the sessions a sixth mint silently signed out — could not be seen, let alone signed out. An
app-scoped token is left out on purpose: it is not a device, it only narrows a signed-in
session to one app, and it is re-minted as that app needs it.

``pair/complete`` is exempt from token auth for exactly the reason ``/api/auth/login`` and
``/api/auth/enroll/complete`` are: the caller has no session yet, and gating the route behind
the session it exists to mint would be circular. It carries the same compensating guards —
origin check, per-IP lockout, single-use hashed code with a short TTL — and it shares the
lockout counters and the cookie writer with the login path rather than reimplementing them,
because two cookie writers means two security postures for one session model.

Every route emits a SEL event, INCLUDING the denials. A rejected pairing attempt is the event
an owner most wants to see afterwards; a rejection that leaves no trace is indistinguishable
from an attempt that never happened.
"""

from __future__ import annotations

import logging
import secrets
import time
from typing import Any

from aiohttp import web

from personalclaw.dashboard import device_scopes
from personalclaw.dashboard.handlers.page_shell import page_document
from personalclaw.dashboard.origin import check_origin, extension_origin
from personalclaw.dashboard.owner_presence import ACTION_PAIR_DEVICE, require_owner_presence
from personalclaw.dashboard.owner_token_url import script_source as owner_token_script_source
from personalclaw.dashboard.session_store import (
    CONNECTOR_KIND,
    POOL_CAPS,
    DeviceInfo,
    SignOutNotSaved,
    describe_user_agent,
    nonces_for_session,
    pool_of,
    sanitize_device_kind,
    sanitize_device_name,
    sign_out_unread,
    signed_in_sessions,
)
from personalclaw.dashboard.token_auth import (
    END_REPLACED,
    END_SIGNED_OUT,
    END_SIGNED_OUT_ELSEWHERE,
    END_SIGNED_OUT_OTHERS,
    ISSUER_PAIR,
    KeyNotReplaced,
    browser_session_ttl,
    mint_session,
    retry_owed_endings,
    revoke_nonce,
    sign_out,
    take_back,
)
from personalclaw.http_errors import json_error
from personalclaw.request_validation import json_object_body
from personalclaw.safety_flags import confirm_granted

logger = logging.getLogger(__name__)

# The asymmetry (`_code_invalid` but `_expired`) is deliberate, not a slip here: the pairing
# page maps these exact strings to copy, so guessing a tidier pair would mean the frontend
# showing a raw code to the user.
ERR_CODE_INVALID = "device_pair_code_invalid"
ERR_CODE_EXPIRED = "device_pair_expired"
ERR_ORIGIN = "device_pair_origin_rejected"
ERR_LOCKED_OUT = "device_pair_locked_out"
ERR_UNKNOWN_DEVICE = "device_unknown"
ERR_UNKNOWN_INTEGRATION = "integration_unknown"
#: The store couldn't take a sign-out, so nobody was signed out (``token_auth.sign_out``).
ERR_SIGN_OUT_UNSAVED = "sign_out_unsaved"
#: Its sentence for a pairing, whose code was spent before the sign-in it replaces couldn't end.
PAIRING_NOT_FINISHED = (
    "This device couldn't be paired: PersonalClaw couldn't save the end of the sign-in this "
    "browser had, so it's still signed in as before, and the pairing code is used up. Fix: check "
    "that the disk has space and that PersonalClaw's home folder can be written, then start a new "
    "pairing code on a device that's signed in."
)
#: The store couldn't take a paired device's own sign-in, so nothing was paired (the code was
#: spent first). It answered `device_pair_code_invalid` before, which the redeem page shows as
#: a code that didn't verify; the page has this code's own copy (`_PAIR_SCRIPT`). One fixed
#: sentence, whatever the store's state: a device that isn't paired is told nothing of it.
ERR_PAIRING_UNSAVED = "device_pair_unsaved"
PAIRING_NOT_SAVED = (
    "This device couldn't be paired: PersonalClaw couldn't save its sign-in, so it isn't paired, "
    "and the pairing code is used up. Fix: on the PersonalClaw machine, check that the disk has "
    "space and that its session store, sessions.json in its home folder, can be read and written, "
    "then start a new pairing code on a device that's signed in."
)
#: A scoped pairing code asked for a scope it can't be made for, a lifetime out of range, or
#: on a gateway where nothing would hold the session to its scope.
ERR_SCOPE_INVALID = "device_pair_scope_invalid"
ERR_LIFETIME_INVALID = "device_pair_lifetime_invalid"
ERR_SCOPE_UNBINDABLE = "device_pair_scope_unbindable"
#: A code made for an automation client, redeemed from a browser extension's own origin.
ERR_CONNECTOR_CODE_SCOPED = "device_pair_connector_code_scoped"

#: The user id a paired device authenticates as. Distinct from `enrolled-device` so the auth
#: log says which door was used.
PAIRED_DEVICE_USER = "paired-device"


def _sel() -> Any:
    from personalclaw.sel import sel

    return sel()


def _audit(
    operation: str,
    outcome: str,
    *,
    caller: str = "owner",
    error: str = "",
    resources: str = "",
) -> None:
    """One SEL event per route outcome. Never raises: an audit failure must not eat the reply.

    Never carries a code, a nonce, or a token — a pairing code in the security log is a
    pairing code in every log shipper downstream of it.
    """
    try:
        _sel().log_api_access(
            caller=caller,
            operation=operation,
            outcome=outcome,
            source="devices",
            error=error,
            resources=resources,
        )
    except Exception:  # noqa: BLE001
        logger.debug("SEL audit failed for %s", operation, exc_info=True)


#: Why a pairing names no address, said on the panel in place of a QR code no phone could use.
PAIR_LOOPBACK_ONLY = (
    "PersonalClaw listens only on this computer, so a phone on your network can't reach it. To "
    "pair a phone, restart the gateway with PERSONALCLAW_BIND_HOST=0.0.0.0 and sign-in on, then "
    "pair again."
)
PAIR_NO_ADDRESS = (
    "PersonalClaw listens on your network, but this computer has no network address a phone could "
    "use. Connect it to your network, then pair again. Or type the code instead."
)


def _pair_base_url(request: web.Request) -> tuple[str, str]:
    """The origin a device should be pointed at, and ``""`` with the reason when there is none.

    Prefers the configured public URL (a tunnelled instance must not hand out a LAN address).
    A request that came in on loopback, the dashboard open on this computer as it usually is, is
    pointed at the network address the gateway listens on (``origin.lan_address``, of the bind the
    server recorded): echoing its host would hand the phone ``127.0.0.1``, which on a phone is the
    phone. A gateway on loopback only gets no address, and the reason says what to turn on. What it
    listens on is never changed here. Any other request falls back to the Host the OWNER's own
    authenticated request arrived on, which on a LAN install is exactly the address a phone needs.
    `Host` is caller-controlled in general, but this caller is the authenticated owner reading their
    own dashboard, so echoing it back tells them nothing they did not type; it is still bounded and
    screened for control characters so it cannot smuggle anything into a rendered QR payload.
    """
    try:
        from personalclaw.dashboard.exposure import public_url

        configured = public_url()
        if configured:
            return configured.rstrip("/"), ""
    except Exception:  # noqa: BLE001
        logger.debug("could not resolve the configured public URL", exc_info=True)

    host = str(request.host or "")[:255]
    if not host or any(ch.isspace() or not ch.isprintable() for ch in host):
        return "", ""
    from personalclaw.dashboard.origin import is_loopback, lan_address, url_host

    if is_loopback(_host_name(host)):
        bind_host = str(request.app.get("bind_host", "") or "")
        lan = lan_address(bind_host)
        if not lan:
            beyond = bool(bind_host) and not is_loopback(bind_host)
            return "", PAIR_NO_ADDRESS if beyond else PAIR_LOOPBACK_ONLY
        return f"{request.scheme}://{url_host(lan)}:{request.app['port']}", ""
    return f"{request.scheme}://{host}", ""


def _host_name(host: str) -> str:
    """*host* (a ``Host`` header) without its port: ``[::1]:10000`` is ``::1``."""
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


# ── pair/start ──────────────────────────────────────────────────────────


async def api_devices_pair_start(request: web.Request) -> web.Response:
    """POST /api/devices/pair/start — mint a single-use pairing code + QR payload.

    Behind the normal middleware, so this is the "I am already in on my laptop and want my
    phone in too" path — and the code redeems for a device sign-in of its own, which outlives the
    session that asked, so it needs a recent sign-in, not just a live one (``owner_presence``).
    The code is returned ONCE; nothing can read it back, because the store holds only its hash.

    With ``scope`` (a list from ``device_scopes.GRANTABLE``) and ``days`` (1 to 90, 30 unless
    given), the code is an automation client's: it redeems for a session that reaches only that
    scope and lasts that long (:func:`_scoped_code_asked`).
    """
    if not check_origin(request):
        _audit("device_pair_started", "denied", error="origin rejected")
        return json_error(ERR_ORIGIN, status=403)
    refused = require_owner_presence(request, ACTION_PAIR_DEVICE)
    if refused is not None:
        return refused

    from personalclaw.auth import pairing

    body = await json_object_body(request)
    label = sanitize_device_name(body.get("label", ""))
    asked = _scoped_code_asked(request, body)
    if isinstance(asked, web.Response):
        return asked
    scope, lifetime_secs = asked

    code, expires_at = pairing.issue_code(label=label, scope=scope, lifetime_secs=lifetime_secs)
    formatted = pairing.format_code(code)
    base, unreachable = _pair_base_url(request)
    # The QR payload: a single URL a phone camera can act on. The code rides in it because a
    # two-step "scan this, then type that" flow is the one people abandon. Resolved HERE and
    # never composed in the browser — the dashboard may be open on loopback while the
    # scanning phone needs the LAN address, and a browser-composed URL hands it `127.0.0.1`.
    pairing_url = f"{base}/pair?code={formatted}" if base else ""

    days = lifetime_secs // 86400
    described = [f"label={label}"] if label else []
    if scope:
        described += [f"scope={','.join(scope)}", f"lifetime_days={days}"]
    _audit("device_pair_started", "ok", resources=" ".join(described))
    return web.json_response(
        {
            "code": formatted,
            "pairing_url": pairing_url,
            "expires_at": expires_at,
            "expires_in": pairing.PAIR_CODE_TTL_SECS,
            # No link a phone could use, and why, which the panel says in place of the QR code.
            **({"pairing_unreachable": unreachable} if unreachable else {}),
            # An automation client's code says what its session will hold, and for how long.
            **({"scope": list(scope), "lifetime_days": days} if scope else {}),
        }
    )


def _scoped_code_asked(
    request: web.Request, body: dict[str, Any]
) -> tuple[tuple[str, ...], int] | web.Response:
    """``(scope, lifetime_secs)`` for the code *body* asks for — ``((), 0)`` for an unscoped
    one — or the refusal to send instead.

    Refused: a scope outside :data:`device_scopes.GRANTABLE`, or not a non-empty list
    (``device_pair_scope_invalid``); a lifetime that isn't a whole number of days from 1 to 90
    (``device_pair_lifetime_invalid``); and a scope on a gateway where nothing would hold the
    session to it, with authentication off or the local-network bypass on
    (``device_pair_scope_unbindable``).
    """
    if "scope" not in body:
        if "days" not in body:
            return (), 0
        # A lifetime is a scoped pairing's: sent alone it is refused, never dropped.
        _audit("device_pair_started", "denied", error="days without a scope")
        return json_error(
            ERR_LIFETIME_INVALID, message="days applies only to a scoped pairing.", status=400
        )
    try:
        scope = device_scopes.normalize_scope(body.get("scope"))
    except ValueError:
        scope = ()
    if not scope or any(name not in device_scopes.GRANTABLE for name in scope):
        _audit("device_pair_started", "denied", error="scope outside what a code may hold")
        return json_error(ERR_SCOPE_INVALID, status=400)
    days = body.get("days", device_scopes.DEFAULT_LIFETIME_DAYS)
    if (
        not isinstance(days, int)
        or isinstance(days, bool)
        or not device_scopes.MIN_LIFETIME_DAYS <= days <= device_scopes.MAX_LIFETIME_DAYS
    ):
        _audit("device_pair_started", "denied", error="lifetime out of range")
        return json_error(ERR_LIFETIME_INVALID, status=400)
    if _scope_unbindable(request):
        _audit("device_pair_started", "denied", error="no sign-in check would hold the scope")
        return json_error(ERR_SCOPE_UNBINDABLE, status=400)
    return scope, days * 86400


def _scope_unbindable(request: web.Request) -> bool:
    """Whether this gateway admits requests without checking their session, so a scoped
    session's scope would hold nothing: authentication off, or the local-network bypass armed."""
    from personalclaw.dashboard.origin import auth_is_off, local_network_bypass_enabled

    cfg = request.app.get("auth_cfg")
    return local_network_bypass_enabled() or (cfg is not None and auth_is_off(cfg))


#: The phone's own surface: approvals first, then what is running, its tasks and its inbox, with
#: the full dashboard one tap away in its footer. The dashboard is a desktop layout, and a phone
#: that paired used to land on it with no way to the companion but typing its address.
COMPANION_HOME = "/#/companion"


def landing_for(kind: str, *, scoped: bool = False) -> str:
    """Where a device that has just signed in by pairing lands: an automation client on the
    loops, a phone on the companion, any other device on the dashboard.

    Chosen from the code's scope and the device kind the gateway derived and clamped
    (`session_store.DEVICE_KINDS`), never from anything the request names, so a pairing can send
    the browser nowhere else.
    """
    if scoped:
        return device_scopes.LANDING
    return COMPANION_HOME if kind == "mobile" else "/"


def _described(request: web.Request) -> tuple[str, str]:
    """``(name, kind)`` for a device that did not name or declare itself.

    The ONE derivation every sign-in uses (``session_store.describe_user_agent``), so a
    paired phone and a signed-in browser are described alike. Both still go through the
    sanitizers, so a match here cannot widen the vocabulary.
    """
    name, kind = describe_user_agent(str(request.headers.get("User-Agent") or ""))
    return sanitize_device_name(name) or "Paired device", sanitize_device_kind(kind)


# ── pair/complete ───────────────────────────────────────────────────────


def _replaced_sign_in(request: web.Request) -> str:
    """The nonce of the owner sign-in this browser's cookie holds, which a pairing here replaces,
    or ``""``. A desktop window's own sign-in is never replaced: the app signs its window in itself.
    """
    from personalclaw.dashboard.handlers.auth import _cookie_name
    from personalclaw.dashboard.session_store import ISSUER_WINDOW, load_session_records
    from personalclaw.dashboard.token_auth import token_nonce, validate_token_with_app

    cookie = request.cookies.get(_cookie_name(request), "")
    if not cookie:
        return ""
    valid, _user, _reason, app = validate_token_with_app(cookie, use_session_exp=True)
    nonce = token_nonce(cookie) if valid and not app else ""
    record = load_session_records().get(nonce) if nonce else None
    return nonce if record is not None and record.issuer != ISSUER_WINDOW else ""


async def api_devices_pair_complete(request: web.Request) -> web.Response:
    """POST /api/devices/pair/complete — redeem a code for a durable device session.

    Auth-exempt by necessity (see the module docstring), so it wears login's guards: origin
    check, per-IP lockout, and a single-use hashed code.
    """
    from personalclaw.dashboard.handlers.auth import (
        _auth_cfg,
        _clear_failures,
        _client_ip,
        _lockout_remaining,
        _record_failure,
        _set_session_cookie,
        lockout_message,
    )

    ip = _client_ip(request)
    cfg = _auth_cfg()

    # A browser extension's own origin (the browser connector) is taken here only with a valid
    # code, under the same attempt limit below, and the device it pairs is a connector: its row
    # keeps that origin and its session reaches the connector's routes alone (`connector_origin`).
    web_origin = check_origin(request)
    connector = "" if web_origin else extension_origin(request.headers.get("Origin", ""))
    if not web_origin and not connector:
        _audit("device_paired", "denied", caller=ip, error="origin rejected")
        return json_error(ERR_ORIGIN, status=403)

    remaining = _lockout_remaining(ip, cfg)
    if remaining:
        _audit("device_paired", "denied", caller=ip, error=f"locked out retry_after={remaining}s")
        return json_error(
            ERR_LOCKED_OUT,
            message=lockout_message(request),
            status=429,
            headers={"Retry-After": str(remaining)},
        )

    from personalclaw.auth import pairing

    body = await json_object_body(request)
    code = str(body.get("code") or "")
    # `device_name` is OPTIONAL: omitted, the gateway derives one, so a client with
    # nothing but a code can still pair.
    name = sanitize_device_name(body.get("device_name", ""))
    kind = sanitize_device_kind(body.get("kind", ""))

    outcome = pairing.redeem_code(code)
    if not outcome.ok:
        # A wrong code and an expired one both count toward the lockout: the difference is
        # what the user is told, not how much grinding they are allowed.
        _record_failure(ip)
        _audit("device_paired", "denied", caller=ip, error=f"code {outcome.result}")
        err = ERR_CODE_EXPIRED if outcome.result == pairing.RESULT_EXPIRED else ERR_CODE_INVALID
        return json_error(err, status=401)

    # A device session at the same TTL as a browser login (`auth.session_ttl`, 30 days by
    # default) rather than the 90-day limit: a phone in a drawer should not hold a live session
    # for the longest a credential may last. An automation client's lasts what its code says,
    # which the owner chose when making it; nothing in this body names or widens its scope.
    scope = outcome.scope
    if connector and scope:
        # An automation client's code is its own; a browser connector pairs from an unscoped one.
        _record_failure(ip)
        _audit("device_paired", "denied", caller=ip, error="an automation code from an extension")
        return json_error(ERR_CONNECTOR_CODE_SCOPED, status=400)
    ttl = outcome.lifetime_secs if scope else browser_session_ttl(cfg)
    if connector:
        scope = (device_scopes.CONNECTOR_SCOPE,)
    derived_name, derived_kind = _described(request)
    if connector:
        kind = CONNECTOR_KIND
    elif scope:
        # The gateway alone sets the kind, from the code's scope: what the client declares is
        # ignored. An unscoped redemption that declares it gets `unknown`
        # (`sanitize_device_kind`).
        kind = device_scopes.AUTOMATION_KIND
    elif kind == "unknown":
        kind = derived_kind
    label = sanitize_device_name(outcome.label)
    device = DeviceInfo(
        id=secrets.token_hex(8),
        # A phone's own name wins, then the owner's label from `pair/start`, then a derived one.
        # An automation client's is the owner's label first: its name is who the owner reads it
        # as, in the Devices list and in its sign-in's records, so a client never names itself
        # after another. None of the three is trusted text: all went through
        # `sanitize_device_name`.
        name=((label or name) if scope else (name or label)) or derived_name,
        kind=kind,
        minted_at=time.time(),
        ip=ip[:64],
        origin=connector,
    )
    # A browser connector pairs from inside the owner's own browser, whose cookie is the owner's
    # dashboard sign-in: it neither replaces that sign-in nor sets a cookie (its session is the
    # body's token).
    previous = "" if connector else _replaced_sign_in(request)
    minted = mint_session(
        PAIRED_DEVICE_USER,
        ttl,
        issuer=ISSUER_PAIR,
        device=device,
        bound=True,
        spare=previous,
        scope=scope,
    )
    token = minted.token
    if not minted.persisted:
        # The session exists but is not in the store, so it cannot be listed or revoked, and it
        # would not survive a restart. Refuse and retract it rather than leave an unrevocable
        # session behind: an un-listed device session is the exact failure the list prevents.
        revoke_nonce(minted.nonce)
        _audit("device_paired", "denied", caller=ip, error="could not persist the device session")
        return json_error(ERR_PAIRING_UNSAVED, message=PAIRING_NOT_SAVED, status=503)

    _clear_failures(ip)
    if previous:
        # This browser's earlier sign-in is the one the pairing's cookie replaces.
        try:
            sign_out([previous], END_REPLACED, actor=PAIRED_DEVICE_USER)
        except OSError:
            # It couldn't be ended, so it still works everywhere, and the new sign-in that would
            # replace it is taken back rather than handed out beside it.
            logger.warning("could not save the end a pairing makes", exc_info=True)
            take_back(minted.nonce)
            _audit("device_paired", "denied", caller=ip, error="the replaced sign-in wasn't saved")
            return json_error(ERR_SIGN_OUT_UNSAVED, message=PAIRING_NOT_FINISHED, status=503)
    granted = f"device={device.id} kind={device.kind}"
    if scope:
        granted += f" scope={','.join(scope)}"
    _audit("device_paired", "granted", caller=ip, resources=granted)

    resp = web.json_response(
        {
            "ok": True,
            "device_id": device.id,
            "name": device.name,
            "kind": device.kind,
            "expires_in": ttl,
            # Where the redeem page sends the device next (`landing_for`).
            "landing": landing_for(device.kind, scoped=bool(scope)),
            # The page keeps it (`owner_token_url.keepPair`); it is never in the cookie.
            "pair": minted.pair,
            # A browser connector's own session, sent as `Authorization: Bearer` with the pair: on
            # this request alone, the one that recorded its origin, and never logged.
            **({"token": token} if connector else {}),
        },
        headers={"Cache-Control": "no-store"} if connector else None,
    )
    if not connector:
        _set_session_cookie(request, resp, token, ttl)
    return resp


# ── /pair — the joining device's redeem screen ──────────────────────────


async def pair_page(request: web.Request) -> web.Response:
    """GET /pair — the screen the URL from ``pair/start`` actually points at.

    Served as a standalone document rather than an SPA route, exactly like ``/login`` and for the
    identical reason: the browser opening it has **no session**, so every authenticated bundle
    fetch the SPA makes on boot would 403 before a single field rendered. The `pairing_url` the
    panel hands out was a dead end in both states without this — 403 without a token, and with
    one the SPA's hash router simply landed on the dashboard.

    **Why exempting this path from token auth opens nothing.** The document is a CONSTANT: the
    code is never interpolated into it server-side (the script reads `?code=` out of
    `location.search` in the browser), so there is no injection surface and no secret on the
    page. Every grant still happens at ``/api/devices/pair/complete``, which keeps its own
    guards — origin check, per-IP lockout, single-use hashed short-TTL code. What the exemption
    buys is that the door is reachable at all.

    A browser that ALREADY holds a signed-in page is sent home instead of being offered the form:
    redeeming a code here would replace its sign-in with a device's. The page decides that itself,
    with one authenticated read sent with the cookie and the pair it holds (``GET
    /api/auth/session``), and only that read's ``signed_in`` sends it home: with the sign-in
    switched off, or a bypassed local network, the read answers 200 with no session named, and
    the page still has to offer the form. The gateway can't decide it from the cookie alone; in
    the desktop app the main process adds its own pair. Home is
    where a pairing would have landed it (`landing_for`), the one value the page carries, chosen
    from the derived device kind: a phone that opens the link again goes to the companion.
    """
    landing = landing_for(_described(request)[1])
    return web.Response(
        text=_PAIR_HTML.replace("__LANDING__", landing),
        content_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


# The card body. Shares `/login`'s shell (handlers/page_shell.py) so the two doors into the same
# gateway are one visual language rather than two hand-written copies of the tokens.
_PAIR_BODY = """\
<h1>Pair this device</h1>
<p>This will sign this device in to the PersonalClaw dashboard on your home network.</p>
<form id='f' autocomplete='off' data-landing='__LANDING__'>
<input id='c' name='code' type='text' placeholder='XXXX-XXXX' autocomplete='one-time-code'
inputmode='latin' autocapitalize='characters' spellcheck='false' aria-label='Pairing code'>
<input id='n' name='device_name' type='text' placeholder="This device's name (optional)"
autocomplete='off' spellcheck='false' aria-label="This device's name">
<button id='b' type='submit'>Pair this device</button>
</form>
<div class='err' id='e' role='alert' aria-live='polite'></div>
<div class='hint'>The code is on the device you started from, under
<code>Settings &rarr; Devices</code>. It expires five minutes after it is created.</div>"""

# Every error code `pair/complete` can return, mapped to something a person can act on. An
# unmapped code would render as a raw identifier, so the fallback is a sentence too.
_PAIR_SCRIPT = """\
var MESSAGES = {
  device_pair_code_invalid: 'That code is not valid, or has already been used.',
  device_pair_unsaved:
    'This device was not paired: its sign-in could not be saved, and the code is used up. '
    + 'Start a new code on the other device once PersonalClaw can save again.',
  device_pair_expired: 'That code has expired. Start pairing again on the other device.',
  device_pair_locked_out: 'Too many attempts. Wait a moment and try again.',
  device_pair_origin_rejected:
    'This gateway will not accept pairing from this address. On the host, set the dashboard '
    + 'URL to the address you are using here, then try again.'
};
// Already signed in on this page? One read with the cookie and the pair this page holds says so,
// and only its `signed_in` does: a gateway that skips the sign-in answers 200 to anyone.
(function () {
  var pair = '';
  try { pair = window.localStorage.getItem('pc_pair') || ''; } catch (_) { pair = ''; }
  var headers = /^[A-Za-z0-9_-]{43}$/.test(pair) ? { 'X-PersonalClaw-Pair': pair } : {};
  fetch('/api/auth/session', { headers: headers, credentials: 'same-origin' })
    .then(function (r) { return r.status === 200 ? r.json() : null; })
    .then(function (session) {
      if (session && session.signed_in === true) {
        window.location.assign(document.getElementById('f').getAttribute('data-landing') || '/');
      }
    })
    .catch(function () { /* not signed in here: the form is the answer */ });
})();
var params = new URLSearchParams(window.location.search);
var prefilled = (params.get('code') || '').toUpperCase();
if (prefilled) { document.getElementById('c').value = prefilled; }
document.getElementById(prefilled ? 'n' : 'c').focus();
document.getElementById('f').addEventListener('submit', function (ev) {
  ev.preventDefault();
  var btn = document.getElementById('b'), err = document.getElementById('e');
  btn.disabled = true; err.textContent = '';
  fetch('/api/devices/pair/complete', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    body: JSON.stringify({
      code: document.getElementById('c').value,
      device_name: document.getElementById('n').value
    })
  }).then(function (r) {
    return r.json().catch(function () { return {}; }).then(function (d) {
      return { ok: r.ok, data: d };
    });
  }).then(function (res) {
    if (res.ok) {
      PersonalClawOwnerToken.keepPair(res.data && res.data.pair);
      // Where the gateway says this device lands; only ever a path on this same gateway.
      var to = res.data && res.data.landing;
      var local = typeof to === 'string' && to.charAt(0) === '/' && to.charAt(1) !== '/';
      window.location.href = local ? to : '/';
      return;
    }
    var code = (res.data && res.data.error && res.data.error.code)
      || 'device_pair_code_invalid';
    err.textContent = MESSAGES[code] || 'Pairing failed. Ask for a new code and try again.';
    btn.disabled = false;
  }).catch(function () {
    err.textContent = 'Could not reach the gateway.';
    btn.disabled = false;
  });
});
"""

# The owner-token helpers ride in front, as on the sign-in page: `keepPair` keeps the sign-in's
# pair a gateway that pairs its sign-ins answers the pairing with (`web/src/lib/pair.ts`).
_PAIR_HTML = page_document(
    title="Pair this device — PersonalClaw",
    body=_PAIR_BODY,
    script=owner_token_script_source() + "\n" + _PAIR_SCRIPT,
)


# ── the list: everything signed in ─────────────────────────────────────


def _row(nonce: str, record: Any, current: str) -> dict[str, Any]:
    device = record.device
    return {
        "id": device.id,
        "name": device.name,
        "kind": device.kind,
        # When it signed in. 0.0 only for a session from before this was recorded.
        "minted_at": device.minted_at,
        # 0.0 means "never made an authorized request" and the panel renders it as "never".
        # It is deliberately not coalesced to `minted_at` — see `DeviceInfo`.
        "last_seen": device.last_seen,
        # Where it was last seen from; "" until it has made an authorized request.
        "ip": device.ip,
        "issuer": record.issuer,
        # Which limit it counts against: `device`, `browser` or `token`.
        "pool": pool_of(record),
        "expires_at": record.expiry,
        "current": bool(current) and nonce == current,
        # A link's row only: the browser that opened it, by its sign-in's name, and when (0.0:
        # never).
        "opened_by": device.opened_by,
        "opened_at": device.opened_at,
    }


async def api_devices_list(request: web.Request) -> web.Response:
    """GET /api/devices — every device and token signed in to this gateway.

    Derived from `sessions.json`, so an entry disappears the moment its session is signed out
    or expires. ``current`` marks the one asking. ``limits`` is how many of each kind may be
    signed in at once. Never returns a nonce: this list is something the owner reads out loud.
    """
    from personalclaw.dashboard.scoped_sessions import end_idle_sessions

    # An automation client unused past its idle end is signed out before the list is read, so
    # the list never shows one that its next request would find ended. The endings this gateway
    # owes the store (earlier starts' links, taken-back sign-ins) are saved on the same cadence.
    end_idle_sessions()
    retry_owed_endings()
    current = str(request.get("session_nonce") or "")
    rows = [_row(nonce, record, current) for nonce, record in signed_in_sessions().items()]
    rows.sort(key=lambda r: (not r["current"], -float(r["last_seen"] or r["minted_at"] or 0.0)))
    _audit("devices_listed", "ok", resources=f"devices={len(rows)}")
    return web.json_response({"devices": rows, "limits": dict(POOL_CAPS)})


async def api_devices_revoke(request: web.Request) -> web.Response:
    """POST /api/devices/{id}/revoke — sign one device or token out.

    Ends the session in memory AND in the durable store (``token_auth.sign_out``). Both halves
    are load-bearing and for different clocks: without the in-memory drop the device keeps
    working until this process restarts, and without the durable drop it comes back TO LIFE at
    the next restart. A revoke that un-revokes on reboot is worse than no revoke, because the
    owner was told it worked. The device's next request is told it was signed out from here.
    A store that can't take it ends nothing, and the answer is ``503 sign_out_unsaved``.
    """
    if not check_origin(request):
        _audit("device_revoked", "denied", error="origin rejected")
        return json_error(ERR_ORIGIN, status=403)

    device_id = request.match_info.get("id", "")
    try:
        # Strict: a store that can't be read may still list the device, which stays signed in.
        nonces = nonces_for_session(device_id, strict=True)
    except OSError:
        logger.warning("could not read the session store to sign a device out", exc_info=True)
        _audit("device_revoked", "partial", error="not read", resources=f"device={device_id}")
        return json_error(ERR_SIGN_OUT_UNSAVED, message=sign_out_unread(), status=503)
    if not nonces:
        _audit("device_revoked", "denied", error="unknown device", resources=f"device={device_id}")
        return json_error(ERR_UNKNOWN_DEVICE, status=404)

    current = str(request.get("session_nonce") or "")
    reason = END_SIGNED_OUT if current in nonces else END_SIGNED_OUT_ELSEWHERE
    try:
        revoked = sign_out(nonces, reason, actor=str(request.get("user") or "owner"))
    except OSError:
        logger.warning("could not save a device's sign-out", exc_info=True)
        _audit("device_revoked", "partial", error="not saved", resources=f"device={device_id}")
        return json_error(ERR_SIGN_OUT_UNSAVED, message=sign_out_unread(), status=503)
    _audit("device_revoked", "ok", resources=f"device={device_id} sessions={revoked}")
    return web.json_response({"ok": True, "revoked": revoked})


async def api_devices_revoke_others(request: web.Request) -> web.Response:
    """POST /api/devices/revoke-others — sign out every device and token but the caller's own.

    The one-click answer to "a device I don't recognise is signed in" (or a lost phone): each
    device it signs out is told, on its next request, that another device chose "Sign out all
    other devices". App-scoped tokens are left alone — each is an app's narrowing of a
    session, and one belonging to a signed-out session is refused with it. A caller with no
    session of its own (a local-network bypass) keeps nothing, so this signs out everything.

    It needs ``{"confirm": true}``, unlike signing ONE device out (which must stay a single
    step: that is containment, see ``tests/test_destructive_actions_confirm.py``). This one
    reaches every paired phone, each of which then has to be paired again, so a bare POST — a
    script's, an agent's, a stray request's — signs nothing out. The panel sends it only from
    its own confirmation, which names how many devices it will sign out.
    """
    if not check_origin(request):
        _audit("devices_revoked_others", "denied", error="origin rejected")
        return json_error(ERR_ORIGIN, status=403)
    if not confirm_granted(await json_object_body(request)):
        _audit("devices_revoked_others", "denied", error="not confirmed")
        return json_error(
            "confirmation_required",
            message=(
                'send {"confirm": true} — this signs out every other device and token, '
                "and each has to sign in again"
            ),
            status=400,
        )

    current = str(request.get("session_nonce") or "")
    others = [nonce for nonce in signed_in_sessions() if nonce != current]
    try:
        revoked = sign_out(others, END_SIGNED_OUT_OTHERS, actor=str(request.get("user") or "owner"))
    except OSError:
        logger.warning("could not save the sign-out of the other devices", exc_info=True)
        _audit(
            "devices_revoked_others",
            "partial",
            error="not saved",
            resources=f"sessions={len(others)}",
        )
        return json_error(ERR_SIGN_OUT_UNSAVED, message=sign_out_unread(), status=503)
    _audit("devices_revoked_others", "ok", resources=f"sessions={revoked}")
    return web.json_response({"ok": True, "revoked": revoked})


async def api_auth_rotate_key(request: web.Request) -> web.Response:
    """POST /api/auth/rotate-key — replace the key every sign-in is signed with.

    Every browser, paired device and sign-in token is signed out at once, the caller's own
    included, and each is told on its next request that the key was replaced
    (``token_auth.rotate_signing_key``). Integration tokens, the webhook token and webhook sender
    tokens are separate and keep working.
    Settings → Security sends it, and so does ``personalclaw auth rotate-key``, signed in as the
    owner with the local secret. The internal credential is refused here.

    It needs ``{"confirm": true}``, like "Sign out all other devices" and for the same reason, one
    step further: it signs out the device asking too. Answers how many sessions it signed out and,
    for a caller that had one, ``notice`` — the sentence that device is told — so the page can
    show it at once instead of on its next refused request.
    """
    from personalclaw.dashboard.token_auth import ended_notice, rotate_signing_key

    if not check_origin(request):
        _audit("session_key_replaced", "denied", error="origin rejected")
        return json_error(ERR_ORIGIN, status=403)
    if not confirm_granted(await json_object_body(request)):
        _audit("session_key_replaced", "denied", error="not confirmed")
        return json_error(
            "confirmation_required",
            message=(
                'send {"confirm": true} — this signs out every browser, paired device and token, '
                "this one included, and each has to sign in again"
            ),
            status=400,
        )
    current = str(request.get("session_nonce") or "")
    actor = str(request.get("user") or "local process")
    try:
        signed_out = rotate_signing_key(actor=actor)
    except KeyNotReplaced as exc:
        # The class only: the Audit panel shows the security log's rows, and the OS's words name
        # the key file. The gateway log keeps them.
        logger.warning("could not write the new sign-in key", exc_info=True)
        why = type(exc.__cause__ or exc).__name__
        _audit("session_key_replaced", "partial", caller=actor, error=why)
        return json_error("key_not_replaced", status=503, signed_out=exc.signed_out)
    except SignOutNotSaved:
        # The store couldn't take the endings, or couldn't be read: the key is the old one, and
        # every sign-in it signed is still signed in.
        logger.warning("could not save the sign-outs of a key's replacement", exc_info=True)
        _audit("session_key_replaced", "partial", caller=actor, error="not saved")
        return json_error(ERR_SIGN_OUT_UNSAVED, message=sign_out_unread(), status=503)
    except OSError as exc:
        # The class only: an OSError's text can carry a path, and a remote browser gets this.
        why = type(exc).__name__
        logger.warning("could not replace the sign-in key", exc_info=True)
        _audit("session_key_replaced", "error", caller=actor, error=why)
        return json_error(
            "service_unavailable",
            message=f"The sign-in key could not be replaced, so nobody was signed out ({why}).",
            status=503,
        )
    # The key's security-log event is the rotation's own (the CLI's in-process path writes it too).
    notice = ended_notice(current)
    return web.json_response(
        {
            "ok": True,
            "signed_out": signed_out,
            "notice": (
                {"code": notice.code, "reason": notice.reason, "message": notice.message}
                if notice is not None
                else None
            ),
        }
    )


# ── integrations: the tokens an external agent reaches an inbound surface with ──────────

#: What the Devices page is told when the record of integration token lifetimes can't be read or
#: written: no path and no error text, since a remote browser gets it (the log has both).
INTEGRATIONS_UNREAD = (
    "The record of when each integration token stops working can't be read, so every surface "
    "token is refused until it can. The gateway log names the file and why."
)
INTEGRATIONS_UNSAVED = (
    "The record of when each integration token stops working can't be written, so nothing was "
    "revoked, though every surface token is refused until it can. The gateway log names the file "
    "and why."
)


async def api_devices_integrations(request: web.Request) -> web.Response:
    """GET /api/devices/integrations — every integration token that can reach this gateway.

    Each inbound surface's token and every registered client's (``inbound/tokens.py``): when it
    was issued, when it stops working, when it was last used, and whether it still works. Never
    a token or a hash. ``problem`` is the sentence to show when the record of their lifetimes
    cannot be read, because every surface token is refused until it can.
    """
    from personalclaw.inbound import tokens

    rows, problem = tokens.integration_rows()
    if problem:
        # Its sentence names the record's path and error: the log's, not the page's.
        logger.warning("%s", problem)
        problem = INTEGRATIONS_UNREAD
    rows.sort(key=lambda r: (r["kind"] != "surface", str(r["name"]).lower()))
    _audit("integrations_listed", "ok", resources=f"integrations={len(rows)}")
    return web.json_response({"integrations": rows, "problem": problem})


async def api_devices_integration_revoke(request: web.Request) -> web.Response:
    """POST /api/devices/integrations/{id}/revoke — revoke one integration's token.

    A surface token stops working at once, and stays refused for as long as it is configured —
    even when the environment sets it again at the next start. The surface stays on, so a
    registered client's own token keeps working. A client's record is deleted, which is what
    kills its token. Either way, whatever still presents it is told it was revoked, and when.

    One step, like signing out one device: a leaked token is the reason to reach for this, and
    a prompt would only delay containment.
    """
    if not check_origin(request):
        _audit("integration_revoked", "denied", error="origin rejected")
        return json_error(ERR_ORIGIN, status=403)
    from personalclaw.inbound import tokens

    row_id = request.match_info.get("id", "")
    try:
        revoked = tokens.end_integration(row_id, actor=str(request.get("user") or "owner"))
    except tokens.RegistryUnavailable as exc:
        # The class only: the Audit panel shows the security log's rows, and the error names the
        # registry's file. The warning keeps it.
        why = type(exc).__name__
        _audit("integration_revoked", "error", error=why, resources=f"integration={row_id}")
        logger.warning("could not revoke an integration's token: %s", exc)
        return json_error("service_unavailable", message=INTEGRATIONS_UNSAVED, status=503)
    if not revoked:
        _audit(
            "integration_revoked",
            "denied",
            error="unknown integration",
            resources=f"integration={row_id}",
        )
        return json_error(ERR_UNKNOWN_INTEGRATION, status=404)
    _audit("integration_revoked", "ok", resources=f"integration={row_id}")
    return web.json_response({"ok": True, "revoked": row_id})


def register_device_routes(app: web.Application, *, pairing: bool = True) -> None:
    """Wire the eight API routes plus the redeem PAGE the pairing URL points at.

    ``pairing=False`` leaves out the pairing flow (its two routes and the page), for a gateway that
    serves none of the dashboard's pages (``--headless``): its URL would open a page that is not
    there, and a device it signed in would land on a dashboard that is not there either."""
    if pairing:
        app.router.add_post("/api/devices/pair/start", api_devices_pair_start)
        app.router.add_post("/api/devices/pair/complete", api_devices_pair_complete)
    app.router.add_get("/api/devices", api_devices_list)
    app.router.add_post("/api/devices/revoke-others", api_devices_revoke_others)
    # Beside the other sign-out actions: replacing the key is signing EVERY device out.
    app.router.add_post("/api/auth/rotate-key", api_auth_rotate_key)
    app.router.add_post("/api/devices/{id}/revoke", api_devices_revoke)
    app.router.add_get("/api/devices/integrations", api_devices_integrations)
    app.router.add_post("/api/devices/integrations/{id}/revoke", api_devices_integration_revoke)
    # Registered here rather than beside the other pages in server.py: it is the entry point of
    # `pair/start`'s URL, and splitting the two across files is how the URL came to point at a
    # route that did not exist.
    if pairing:
        app.router.add_get("/pair", pair_page)
