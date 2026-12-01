"""PersonalClaw's one OAuth 2.0 client: PKCE, the code exchange, the tokens a grant holds, a sign-in
in progress, and renewing a grant under a lock. Every sign-in PersonalClaw makes to a service runs
through it, so none of these has a second copy.

What a caller has that another does not comes in from the caller: how a request reaches the
network (always the egress guard; :data:`Request`), where a grant's tokens are kept and how it ends
(:class:`Grant`), and the words the owner reads. This module imports nothing of PersonalClaw's,
so it sits below everything that signs in and no change there can reach into it.

**The code flow** (RFC 6749 §4.1) with PKCE, S256 only (RFC 7636): :func:`pkce` and
:func:`new_state` (256 bits) for :func:`authorization_url`; :func:`answer_problem` refuses an answer
another authorization server sent (RFC 9207's ``iss``); :func:`token_request` exchanges the code.
``resource`` (RFC 8707) is sent where the caller's grant is for one resource.

**A sign-in in progress** lives in this process only (:class:`PendingStore`): its PKCE verifier
and a client secret typed for it are never written anywhere, and one not finished within ten
minutes is dropped.

**Renewal** (:func:`usable`, :func:`renew`): a token known to have expired is renewed before it is
sent, one renewal at a time per grant. A renewal the authorization server refuses ENDS the sign-in:
the grant's :attr:`Grant.end` deletes the tokens and says so, and the caller gets
:class:`SignInRequired`. Anything else a renewal meets (the network, a 5xx) is the world's
condition and leaves the tokens where they are.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
import weakref
from collections.abc import Awaitable, Callable, Hashable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Generic, Protocol, TypeVar
from urllib.parse import quote, urlencode, urlsplit, urlunsplit

#: How long a started sign-in may take: the owner signs in and consents in another tab.
PENDING_TTL_SECS = 600.0
#: At most this many sign-ins in progress at once; starting one more drops the oldest.
PENDING_CAP = 16
#: A token this close to its expiry is renewed before it is sent rather than after it is refused.
EXPIRY_SKEW_SECS = 60.0
#: Token-endpoint answers that mean the grant itself is no longer good.
GRANT_ENDED_STATUSES = frozenset({400, 401})
#: The token endpoint's error for a client it does not know (RFC 6749 §5.2): a registration it has
#: forgotten, or a client ID it no longer accepts.
CLIENT_UNKNOWN = "invalid_client"


class SignInRequired(Exception):
    """The owner must sign in, or sign in again, before the service can be used. The message is the
    sentence the owner and an agent whose call failed read."""


class SignInFailed(Exception):
    """Starting or finishing a sign-in failed. ``code`` is the wire code the route answers with,
    ``status`` its HTTP status, ``extra`` keys for the error object, and the message the sentence
    the owner reads. A caller with codes of its own subclasses it with its own default."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "sign_in_failed",
        status: int = 502,
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status = status
        self.extra = dict(extra or {})


class TokenRefused(Exception):
    """The token endpoint answered, and not with a token."""

    def __init__(self, status: int, error: str, description: str) -> None:
        detail = description or error or f"HTTP {status}"
        super().__init__(detail)
        self.status = status
        self.error = error


# ── addresses ───────────────────────────────────────────────────────────────


def canonical_resource(url: str) -> str:
    """A resource identifier (RFC 8707): the URL with the scheme and host lower-cased and no
    fragment."""
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def covers(resource: str, url: str) -> bool:
    """Whether a token issued for ``resource`` may be sent to ``url``: the same origin, and the
    URL's path at or under the resource's."""
    have, want = urlsplit(canonical_resource(resource)), urlsplit(canonical_resource(url))
    if not have.scheme or (have.scheme, have.netloc) != (want.scheme, want.netloc):
        return False
    base = have.path.rstrip("/")
    path = want.path.rstrip("/")
    return path == base or path.startswith(base + "/")


def is_loopback_host(host: str) -> bool:
    host = (host or "").lower().strip("[]")
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def host_of(url: str) -> str:
    return urlsplit(url).hostname or url


def endpoint_problem(url: str, owner_url: str, what: str) -> str | None:
    """Why ``url`` (``what`` names it) cannot take part in a sign-in for ``owner_url``, or ``None``.
    HTTPS — unless the owner is itself plain HTTP on this machine, where an authorization server
    beside it is one under development, and a loopback address never leaves the machine."""
    parts = urlsplit(url)
    if parts.scheme == "https" and parts.hostname:
        return None
    owner = urlsplit(owner_url)
    if (
        parts.scheme == "http"
        and is_loopback_host(parts.hostname or "")
        and owner.scheme == "http"
        and is_loopback_host(owner.hostname or "")
    ):
        return None
    return f"its {what} ({url}) is not an HTTPS address, and a sign-in is sent only over HTTPS"


def issuers_match(a: str, b: str) -> bool:
    """RFC 8414 §3.3's simple string comparison, with one tolerance: a root issuer written with
    and without its trailing slash names the same server."""
    if a == b:
        return True
    return a.rstrip("/") == b.rstrip("/") and urlsplit(a).path in ("", "/")


def redirect_uri_for(origin: str, callback_path: str) -> str | None:
    """Where an authorization server sends the browser back to, for a dashboard served at
    ``origin`` (``scheme://host[:port]``), or ``None`` when it cannot be sent back there.

    A loopback or an HTTPS redirect. A dashboard on this machine over plain HTTP is sent back to
    ``127.0.0.1`` on the port the browser used (RFC 8252 §7.3: the literal loopback address, not
    ``localhost``), which also reaches a gateway behind a port mapping or the dev server's proxy.
    One served over HTTPS is sent back to that same address. A plain-HTTP address on another
    machine is neither, and gets ``None``."""
    parts = urlsplit(origin.strip())
    try:
        port = parts.port
    except ValueError:
        return None
    if not parts.hostname:
        return None
    if parts.scheme == "https":
        return f"https://{parts.netloc}{callback_path}"
    if parts.scheme == "http" and is_loopback_host(parts.hostname):
        return f"http://127.0.0.1:{port or 80}{callback_path}"
    return None


# ── the network, as the caller reaches it ───────────────────────────────────


@dataclass(frozen=True)
class Answer:
    status: int
    headers: Mapping[str, str]
    body: bytes

    def json(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.body or b"null")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None


class Request(Protocol):
    """One request through the caller's egress guard; a refusal or an unreachable host raises the
    caller's :class:`SignInFailed`, naming the address."""

    def __call__(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        data: bytes | None = None,
    ) -> Awaitable[Answer]: ...


# ── the client ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Client:
    id: str
    secret: str
    method: str  # none | client_secret_basic | client_secret_post
    registered: bool


def typed_client(client_id: str, client_secret: str, token_auth_methods: tuple[str, ...]) -> Client:
    """The app the owner registered themselves. With a secret, the way to send it is the first of
    Basic (RFC 6749's default) and form post the authorization server lists."""
    if not client_secret:
        return Client(client_id, "", "none", registered=False)
    listed = token_auth_methods or ("client_secret_basic",)
    method = next(
        (m for m in ("client_secret_basic", "client_secret_post") if m in listed),
        "client_secret_basic",
    )
    return Client(client_id, client_secret, method, registered=False)


# ── tokens ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Tokens:
    """One grant's tokens, as the credential store holds them (one JSON value)."""

    access_token: str
    refresh_token: str = ""
    expires_at: float | None = None
    scope: str = ""

    def expired(self, now: float | None = None) -> bool:
        if self.expires_at is None:
            return False
        return (time.time() if now is None else now) >= self.expires_at - EXPIRY_SKEW_SECS

    def to_json(self) -> str:
        return json.dumps(
            {
                "access_token": self.access_token,
                "refresh_token": self.refresh_token,
                "expires_at": self.expires_at,
                "scope": self.scope,
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, text: str) -> Tokens | None:
        try:
            data = json.loads(text)
        except ValueError:
            return None
        access = data.get("access_token") if isinstance(data, dict) else None
        if not isinstance(access, str) or not access:
            return None
        expires = data.get("expires_at")
        refresh, scope = data.get("refresh_token"), data.get("scope")
        return cls(
            access_token=access,
            refresh_token=refresh if isinstance(refresh, str) else "",
            expires_at=float(expires) if isinstance(expires, (int, float)) else None,
            scope=scope if isinstance(scope, str) else "",
        )


async def token_request(
    request: Request,
    *,
    issuer: str,
    token_endpoint: str,
    client: Client,
    form: Mapping[str, str],
    failure: type[SignInFailed] = SignInFailed,
) -> Tokens:
    """POST ``form`` to the token endpoint with the client's authentication. :class:`TokenRefused`
    when it answers with an error, ``failure`` when it cannot be asked or answers something that is
    not a bearer token."""
    body = dict(form)
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    if client.method == "client_secret_basic" and client.secret:
        pair = f"{quote(client.id, safe='')}:{quote(client.secret, safe='')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode("utf-8")).decode("ascii")
    else:
        body["client_id"] = client.id
        if client.method == "client_secret_post" and client.secret:
            body["client_secret"] = client.secret
    got = await request(
        token_endpoint, method="POST", headers=headers, data=urlencode(body).encode()
    )
    answer = got.json() or {}
    if got.status != 200:
        error, description = answer.get("error"), answer.get("error_description")
        raise TokenRefused(
            got.status,
            error if isinstance(error, str) else "",
            description if isinstance(description, str) else "",
        )
    access = answer.get("access_token")
    if not isinstance(access, str) or not access:
        raise failure(f"{issuer} answered without an access token.")
    kind = answer.get("token_type")
    if isinstance(kind, str) and kind.lower() != "bearer":
        raise failure(f"{issuer} issued a {kind} token; PersonalClaw sends bearer tokens only.")
    lifetime = answer.get("expires_in")
    refresh, scope = answer.get("refresh_token"), answer.get("scope")
    return Tokens(
        access_token=access,
        refresh_token=refresh if isinstance(refresh, str) else "",
        expires_at=(
            time.time() + float(lifetime)
            if isinstance(lifetime, (int, float)) and not isinstance(lifetime, bool)
            else None
        ),
        scope=scope if isinstance(scope, str) else "",
    )


# ── starting and finishing ──────────────────────────────────────────────────


def pkce() -> tuple[str, str]:
    """A PKCE verifier (RFC 7636: 43-128 unreserved characters; 86 here) and its S256 challenge."""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def new_state() -> str:
    """The ``state`` a sign-in's answer must carry back: 256 bits."""
    return secrets.token_urlsafe(32)


def authorization_url(
    endpoint: str,
    *,
    client_id: str,
    redirect_uri: str,
    state: str,
    challenge: str,
    resource: str | None = None,
    scope: str = "",
) -> str:
    """The authorization endpoint's URL for one sign-in: the code flow with PKCE (S256), ``state``,
    ``resource`` when the grant is for one (``None``: no resource), and ``scope`` when one is
    asked for."""
    query = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    if resource is not None:
        query["resource"] = resource
    if scope:
        query["scope"] = scope
    joiner = "&" if urlsplit(endpoint).query else "?"
    return f"{endpoint}{joiner}{urlencode(query)}"


def answer_problem(params: Mapping[str, str], issuer: str, *, iss_expected: bool) -> str | None:
    """Why the answer ``params`` must not be used because another authorization server may have
    sent it (RFC 9207), or ``None``: an ``iss`` that names a server other than ``issuer``, or none
    where the server said it sends one."""
    iss = params.get("iss")
    if (iss is not None and not issuers_match(iss, issuer)) or (iss is None and iss_expected):
        return f"answer from {iss!r}, not {issuer}"
    return None


def code_form(
    code: str, *, redirect_uri: str, verifier: str, resource: str | None = None
) -> dict[str, str]:
    """The token request that exchanges an authorization code (``resource``: as the sign-in sent
    it)."""
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    }
    if resource is not None:
        form["resource"] = resource
    return form


P = TypeVar("P")


class PendingStore(Generic[P]):
    """The sign-ins in progress, by ``state``. Each is one per *key* (one server, one account): the
    newest is the one the owner is in. At most :data:`PENDING_CAP`, each for at most
    :data:`PENDING_TTL_SECS`."""

    def __init__(self, key: Callable[[P], Hashable], started: Callable[[P], float]) -> None:
        self._key = key
        self._started = started
        self._entries: dict[str, P] = {}

    def _forget_stale(self, now: float) -> None:
        for state in [
            s for s, p in self._entries.items() if now - self._started(p) > PENDING_TTL_SECS
        ]:
            del self._entries[state]

    def remember(self, state: str, pending: P) -> None:
        self._forget_stale(self._started(pending))
        key = self._key(pending)
        for other in [s for s, p in self._entries.items() if self._key(p) == key]:
            del self._entries[other]
        while len(self._entries) >= PENDING_CAP:
            del self._entries[min(self._entries, key=lambda s: self._started(self._entries[s]))]
        self._entries[state] = pending

    def take(self, state: str) -> P | None:
        """The sign-in ``state`` names, taken out so it is answered once: a replayed answer finds
        nothing. Compared in constant time, never by a lookup that stops at the first difference."""
        self._forget_stale(time.time())
        if not state:
            return None
        wanted = state.encode("utf-8", "surrogatepass")
        for held in list(self._entries):
            if hmac.compare_digest(held.encode("utf-8", "surrogatepass"), wanted):
                return self._entries.pop(held)
        return None

    def any(self, test: Callable[[P], bool]) -> bool:
        self._forget_stale(time.time())
        return any(test(p) for p in self._entries.values())


# ── renewing a grant ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Grant:
    """One stored grant, as renewing it needs it. The callables are the caller's: each runs in a
    worker thread, since each reads or writes the credential store, except :attr:`renewed`."""

    #: One renewal at a time per key.
    key: Hashable
    issuer: str
    token_endpoint: str
    #: Sent with a renewal where the grant is for one resource; ``None`` sends none.
    resource: str | None
    request: Request
    stored: Callable[[], Tokens | None]
    client: Callable[[], Client]
    keep: Callable[[Tokens], None]
    #: Ends the sign-in: ``(reason, next_step)``. Deletes the tokens, records it, tells the owner.
    end: Callable[[str, str], None]
    #: The authorization server does not know the client: stop naming it.
    client_refused: Callable[[Client], None]
    #: What the owner reads: signed out; ended for ``(reason, next_step)``; what to do once ended.
    signed_out: Callable[[], str]
    ended: Callable[[str, str], str]
    forgot_client: Callable[[str, Client], tuple[str, str]]
    sign_in_again: str
    #: Who the grant is for, in the owner's words: "the sign-in to <this>".
    name: str
    #: Records a renewal; runs where it is called.
    renewed: Callable[[], None]
    failure: type[SignInFailed] = SignInFailed


#: One renewal at a time per grant, per event loop: an asyncio lock belongs to the loop it was first
#: used on.
_RENEWAL_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[Hashable, asyncio.Lock]
] = weakref.WeakKeyDictionary()


def renewal_lock(key: Hashable) -> asyncio.Lock:
    locks = _RENEWAL_LOCKS.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault(key, asyncio.Lock())


async def end(grant: Grant, reason: str, next_step: str | None = None) -> SignInRequired:
    """End the grant's sign-in (:attr:`Grant.end`) and the error to raise for it."""
    step = grant.sign_in_again if next_step is None else next_step
    await asyncio.to_thread(grant.end, reason, step)
    return SignInRequired(grant.ended(reason, step))


async def usable(grant: Grant) -> Tokens:
    """The grant's tokens, renewed first when they are known to have expired."""
    tokens = await asyncio.to_thread(grant.stored)
    if tokens is None:
        raise SignInRequired(grant.signed_out())
    if tokens.expired():
        return await renew(grant, tokens)
    return tokens


async def renew(grant: Grant, stale: Tokens) -> Tokens:
    """Renew the grant whose tokens were ``stale``, one renewal at a time per grant: one another
    caller renewed meanwhile is used as it is."""
    async with renewal_lock(grant.key):
        current = await asyncio.to_thread(grant.stored)
        if current is not None and current.access_token != stale.access_token:
            if not current.expired():
                return current  # another connection renewed it meanwhile
        if current is None:
            raise SignInRequired(grant.signed_out())
        if not current.refresh_token:
            raise await end(
                grant, "it expired, and its authorization server gave no way to renew it"
            )
        client = await asyncio.to_thread(grant.client)
        form = {"grant_type": "refresh_token", "refresh_token": current.refresh_token}
        if grant.resource is not None:
            form["resource"] = grant.resource
        try:
            fresh = await token_request(
                grant.request,
                issuer=grant.issuer,
                token_endpoint=grant.token_endpoint,
                client=client,
                form=form,
                failure=grant.failure,
            )
        except TokenRefused as exc:
            if exc.status not in GRANT_ENDED_STATUSES:
                raise RuntimeError(
                    f"{host_of(grant.issuer)} could not renew the sign-in to {grant.name} right "
                    f"now ({exc}); PersonalClaw will try again on the next call."
                ) from exc
            if exc.error == CLIENT_UNKNOWN:
                await asyncio.to_thread(grant.client_refused, client)
                reason, next_step = grant.forgot_client(grant.issuer, client)
            else:
                reason = f"{host_of(grant.issuer)} refused to renew it ({exc.error or exc})"
                next_step = grant.sign_in_again
            raise await end(grant, reason, next_step) from exc
        except SignInFailed as exc:
            raise RuntimeError(
                f"PersonalClaw could not renew the sign-in to {grant.name} right now: {exc}"
            ) from exc
        if not fresh.refresh_token:
            fresh = replace(fresh, refresh_token=current.refresh_token)
        await asyncio.to_thread(grant.keep, fresh)
        grant.renewed()
        return fresh
