"""Opening a sign-in link (``?token=``): where it signs a browser in, and what it does elsewhere.

A link signs a browser in at exactly two places (:func:`exchange_point`):

* **a shell navigation** (``/?token=…``, or any page the shell answers): the shell is served
  ``no-store`` with the new sign-in's pair on the first-in-``<head>`` scrub script
  (``owner_token_url.inject_scrub``), which keeps it in the page's storage before any other script
  runs;
* **the dashboard's own fetch** of ``/api/auth/session?token=…`` (``freshSignIn.withLink``).

Both answers carry the pair in their ``X-PersonalClaw-Pair`` header too, which is what a fetch
reads, and what the web build's development server reads off the shell exchange it makes for its
own origin (``web/vite.config.ts``).

The exchange mints a NEW, bound session for the browser (:mod:`sign_in_pair`); it never hands the
link itself to the browser as its cookie. Its lifetime is what's left of the link's, so a channel's
one-hour link gives a one-hour sign-in. In order:

1. every refusal: an app's link (it only narrows), a link with nothing left of its life, an
   earlier start's link this gateway owed its ending and has now saved it
   (``token_auth.retry_owed_endings``), and a startup link another browser already opened
   (``try_consume``);
2. the mint, which doesn't count the sign-in it replaces against the browser limit;
3. the answer;
4. only once the answer stands: a startup link's own session ends (``END_LINK_OPENED``), then the
   replaced sign-in ends and its pushes move to the minted one, so one exchange leaves one live
   session. An ending the store can't take ends nothing: the minted sign-in is taken back, and
   the browser is refused (:data:`LINK_NOT_FINISHED`), as it is before any of this when the
   store can't say what kind of link it is.

A failed answer delivered nothing, so it ends only the minted sign-in: the browser keeps the
sign-in and the pushes it had, and a startup link it spent can be opened again.

Anywhere else, and in the desktop app's window, whose own sign-in a link never replaces, a link
authorizes that one request, sets no cookie and gives its row no browser kind. A ``personalclaw
token`` or ready-line link stays a token either way, so it still works as a Bearer and a browser
counts once.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Any

from aiohttp import web

from personalclaw.dashboard import token_auth as ta
from personalclaw.dashboard.pair_refusals import link_opened_notice
from personalclaw.dashboard.sign_in_pair import PAIR_HEADER, bound, serves_the_shell

logger = logging.getLogger(__name__)

#: Where the dashboard's own fetch exchanges a link (``web/src/lib/freshSignIn.ts``).
FETCH_EXCHANGE_PATH = "/api/auth/session"

Adopt = Callable[[web.Request, Any], None]
Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

#: What a browser is told when an ending its sign-in needed couldn't be saved (``ta.sign_out``).
LINK_NOT_FINISHED = (
    "This link couldn’t finish signing you in: PersonalClaw couldn’t save the change, so nothing "
    "changed for this browser. Fix: check that the disk has space and that PersonalClaw’s home "
    "folder can be written, then open the link again, or get a new one."
)
REFUSED_NOT_FINISHED = "sign_in_not_finished"


def exchange_point(request: web.Request) -> str:
    """``"shell"`` or ``"fetch"`` where *request* exchanges its link for a browser's sign-in, or
    ``""`` where the link only authorizes this one request. Only a GET exchanges: a HEAD, which
    the router answers like a GET, spends nothing and sets no cookie."""
    if request.method == "GET" and serves_the_shell(request):
        return "shell"
    if request.method == "GET" and request.path == FETCH_EXCHANGE_PATH:
        return "fetch"
    return ""


def _live_bound_cookie(request: web.Request, port: int) -> Any:
    """The credentials of a live bound sign-in in *request*'s cookie, or ``None``."""
    cookie = request.cookies.get(ta.session_cookie_name(request, port), "")
    if not cookie or not bound(cookie):
        return None
    valid, user, _reason, app = ta.validate_token_with_app(cookie, use_session_exp=True)
    if not valid or app:
        return None
    return ta._Credentials(token=cookie, source="cookie", user_id=user)


def keeps_its_cookie(request: web.Request, port: int, credentials: Any) -> Any:
    """A refused link on a shell navigation, beside a live bound cookie, answers as if the query
    weren't there: the shell, its URL scrubbed. The same browser reopening the printed link isn't
    signed out by it, and the shell holds no data, so this opens nothing."""
    if credentials.source != "query" or credentials.valid or not serves_the_shell(request):
        return credentials
    return _live_bound_cookie(request, port) or credentials


def _in_a_window(request: web.Request, port: int) -> bool:
    """Whether *request*'s cookie holds the desktop window's own sign-in, which a link opened in
    the window never replaces: there it only authorizes the one request."""
    from personalclaw.dashboard.session_store import ISSUER_WINDOW, load_session_records

    cookie = _live_bound_cookie(request, port)
    if cookie is None:
        return False
    record = load_session_records().get(ta.token_nonce(cookie.token))
    return record is not None and record.issuer == ISSUER_WINDOW


def _previous_sign_in(request: web.Request, port: int, link_nonce: str) -> str:
    """The nonce of the owner sign-in this browser's cookie held before, or ``""``."""
    previous = request.cookies.get(ta.session_cookie_name(request, port), "")
    if not previous:
        return ""
    valid, _user, _reason, app = ta.validate_token_with_app(previous, use_session_exp=True)
    nonce = ta.token_nonce(previous) if valid and not app else ""
    return nonce if nonce and nonce != link_nonce else ""


async def _as_the_cookie(
    request: web.Request, handler: Handler, port: int, adopt: Adopt, refusal: web.Response
) -> web.StreamResponse:
    """A spent link on a shell navigation, beside a live bound cookie, is the cookie's request;
    anywhere else, *refusal*."""
    cookie = _live_bound_cookie(request, port) if serves_the_shell(request) else None
    if cookie is None:
        return refusal
    adopt(request, cookie)
    return await handler(request)


async def open_link(
    request: web.Request,
    handler: Handler,
    credentials: Any,
    *,
    port: int,
    client_ip: str,
    adopt: Adopt,
) -> web.StreamResponse:
    """Answer *request*, whose valid credential is the link *credentials* holds."""
    from personalclaw.dashboard.session_store import ISSUER_UNKNOWN, load_session_records

    token, user_id = credentials.token, credentials.user_id
    if not ta.check_token_ip(token, client_ip):
        ta._log_auth(request, user_id, "denied", "IP mismatch")
        refused = ta._deny(request, "IP mismatch", notice=ta.link_used_notice())
        return await _as_the_cookie(request, handler, port, adopt, refused)
    session_end = ta._session_end(token)
    ta.bind_token_ip(token, client_ip, session_end)
    point = "" if _in_a_window(request, port) else exchange_point(request)
    if not point:
        adopt(request, replace(credentials, source="link"))
        resp = await handler(request)
        ta._log_auth(request, user_id, "ok", "", identity=request["session_nonce"])
        return resp

    link_nonce = ta.token_nonce(token)
    left = session_end - time.time()
    remaining = max(1, int(left))
    if credentials.app or left <= 0:
        ta._log_auth(request, user_id, "denied", "a link that signs no browser in")
        return ta._deny(request, "link refused", notice=ta.not_signed_in_notice())
    try:
        # Strict: read as empty, a startup link would pass for one of no kind, which is never
        # spent and never ends.
        record = load_session_records(strict=True).get(link_nonce)
    except OSError as exc:
        logger.warning("could not read the session store to open a link (%s)", type(exc).__name__)
        return _not_finished(request, user_id)
    issuer = record.issuer if record is not None else ISSUER_UNKNOWN
    if issuer == ta.ISSUER_STARTUP and ta.owes_an_ending(link_nonce):
        # An earlier start's link this gateway couldn't retire. Retired now if the store can take
        # it, then refused as the store says; if it still can't, the link's own ending below fails.
        ta.retry_owed_endings()
        if not ta.owes_an_ending(link_nonce):
            ta._log_auth(request, user_id, "denied", "an earlier start's link")
            notice = ta.ended_notice(link_nonce) or ta.not_signed_in_notice()
            refused = ta._deny(request, "link retired", notice=notice)
            return await _as_the_cookie(request, handler, port, adopt, refused)
    if issuer == ta.ISSUER_STARTUP and not ta.try_consume(token, session_end):
        ta._log_auth(request, user_id, "denied", "startup link already opened")
        refused = ta._deny(request, "link opened", notice=link_opened_notice())
        return await _as_the_cookie(request, handler, port, adopt, refused)

    # The link was seen here, as a link: its row keeps its kind, and the browser gets a row of its
    # own, the minted one.
    ta.note_session_client(link_nonce, request, "link", ip=client_ip)
    previous = _previous_sign_in(request, port, link_nonce)
    device = ta.client_of(request)
    # The presence clock runs from the link's own sign-in, never from the exchange.
    device.minted_at = record.device.minted_at if record is not None else 0.0
    minted = ta.mint_session(
        user_id, remaining, issuer=issuer, device=device, bound=True, spare=previous
    )
    adopt(request, replace(credentials, token=minted.token, source="cookie"))
    request["sign_in_pair"] = minted.pair
    startup = issuer == ta.ISSUER_STARTUP
    try:
        resp = await handler(request)
    except BaseException:
        _take_back(minted, token if startup else "")
        raise
    if resp.status >= 400:
        _take_back(minted, token if startup else "")
        return resp
    if startup:
        # The link ends before the sign-in it replaces, so that each ending the store can't take
        # ends nothing: here the browser keeps the sign-in it had, and the link opens again later.
        try:
            ta.sign_out([link_nonce], ta.END_LINK_OPENED, actor=user_id or "owner")
        except OSError:
            logger.warning("could not save the end of the startup link opened", exc_info=True)
            _take_back(minted, token)
            return _not_finished(request, user_id)
    if previous:
        try:
            ta.sign_out(
                [previous], ta.END_REPLACED, actor=user_id or "owner", pushes_to=minted.nonce
            )
        except OSError:
            # The store couldn't take the ending, so it ended nothing: the sign-in this one
            # replaces still works everywhere and keeps its pushes. The new one isn't handed out,
            # and a startup link it opened stays ended, as the store says.
            logger.warning("could not save the end of the sign-in a link replaces", exc_info=True)
            _take_back(minted, "")
            return _not_finished(request, user_id)
    if not startup:
        # The link stays a token beside the browser's sign-in: its row says that browser opened it.
        from personalclaw.dashboard.session_store import note_link_opened

        note_link_opened(link_nonce, by=device.name)
    _deliver(request, resp, minted, port=port, remaining=remaining)
    ta._log_auth(request, user_id, "ok", "", identity=request["session_nonce"])
    return resp


def _take_back(minted: Any, startup_link: str) -> None:
    """The answer failed after the mint, so no browser received the minted sign-in: it ends, and
    a startup link it spent (*startup_link*) can be opened again, released first so that it never
    reads as spent with no sign-in to show for it. The mint changed nothing else, except at the cap
    of browser sign-ins (``session_store.POOL_CAPS``), where it ended the least recently used one,
    which stays ended."""
    if startup_link:
        ta.release_consumed(startup_link)
    ta.take_back(minted.nonce)


def _not_finished(request: web.Request, user_id: str) -> web.Response:
    """The refusal of a link whose sign-in couldn't be finished, made as every refusal here is."""
    ta._log_auth(request, user_id, "denied", "an ending the sign-in needed wasn't saved")
    notice = ta.SignedOutNotice(
        code=ta.ERR_SESSION_REQUIRED,
        reason=REFUSED_NOT_FINISHED,
        at=time.time(),
        message=LINK_NOT_FINISHED,
        heading="This link couldn’t sign you in",
    )
    return ta._deny(request, "sign-in not finished", notice=notice)


def _deliver(
    request: web.Request,
    resp: web.StreamResponse,
    minted: Any,
    *,
    port: int,
    remaining: int,
) -> None:
    """Set the minted sign-in's cookie on *resp*, and hand its pair to the page: in the answer's
    header, and on the shell's scrub script (already in the document, from
    ``request["sign_in_pair"]``). Neither answer may be kept by a cache."""
    resp.set_cookie(
        ta.session_cookie_name(request, port),
        minted.token,
        httponly=True,
        samesite="Lax",
        path="/",
        # The session's own end, plus the grace that lets its end be explained.
        max_age=min(remaining, ta.MAX_SESSION_TTL_SECS) + ta.SIGNED_OUT_NOTICE_GRACE_SECS,
        secure=ta.secure_cookies(),
    )
    # Clear the non-port-specific cookie so only the port's own is used.
    resp.set_cookie("pc_token", "", max_age=0, path="/")
    resp.headers["Cache-Control"] = "no-store"
    resp.headers[PAIR_HEADER] = minted.pair
