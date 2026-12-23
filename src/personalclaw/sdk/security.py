"""SDK: the security helpers an app applies to untrusted content + inbound requests.

``fence_untrusted`` wraps free-text an app surfaces from an external source (scraped
web results, third-party API payloads) in ``<untrusted_content>`` fences so a
prompt-injection in that data is treated as data, not instructions — the same fencing
core applies. An app that ingests external text uses this rather than reimplementing it.

``mask_child_output`` is how a child process's output goes into a log line or an error: what a
program an app runs prints can carry a credential it read, and a log outlives the run. It is
masked the way every view masks, cut after masking (so no half of a key is left at the cut), and
written on one line with control characters as visible escapes, so the child cannot start a line
of the log's own.

``require_proxy_signature`` is the INBOUND authentication an app backend applies to
every request. An app backend binds on loopback with no auth of its own — the port is
a *network* boundary, not an *authorization* one (see ``docs/architecture/app-platform.md``
§"Inbound authentication"). The gateway reverse-proxy signs every
request it forwards with an HMAC over a per-app secret; this middleware verifies that
signature **fail-closed** so a local process that finds the port cannot bypass the
gateway proxy (and therefore session auth + the app-permission middleware). The signer
side lives in the gateway (``apps.app_secret.proxy_signature``); both sides build the message
with :func:`build_signing_string` (``personalclaw.proxy_signature``, re-exported here) so the wire
contract has exactly one definition.

The signed message is::

    <ts>:<METHOD>:<raw_path?query>:<sha256_hex(body)>

with ``ts`` an integer unix second and a ±60s acceptance window. The secret reaches the
backend on the descriptor ``PERSONALCLAW_APP_SECRET_FD`` names (its standard input): the
supervisor mints a new one in memory each time it starts the backend and writes it there once,
and the middleware reads it once. ``/health`` is exempt because the gateway watchdog probes it
directly, not through the signing proxy.
"""

from __future__ import annotations

import contextlib
import hmac
import os
import stat
import sys
import threading
import time
from collections.abc import Awaitable, Callable, Iterable

from aiohttp import web

from personalclaw.proxy_signature import (  # noqa: F401
    PROXY_SIGNATURE_HEADER,
    SECRET_FD_ENV,
    build_signing_string,
    hmac_hex,
    sign_proxy_request,
)
from personalclaw.security import fence_untrusted, mask_child_output  # noqa: F401

__all__ = [
    "fence_untrusted",
    "mask_child_output",
    "require_proxy_signature",
    "sign_proxy_request",
    "build_signing_string",
    "PROXY_SIGNATURE_HEADER",
    "PROXY_SIGNATURE_WINDOW_SECS",
    "APP_SECRET_ENV",
]

# Acceptance window in seconds either side of ``now`` — a captured signature replayed
# after this many seconds is refused.
PROXY_SIGNATURE_WINDOW_SECS = 60
# Environment variable an explicitly set per-app secret is read from.
APP_SECRET_ENV = "PERSONALCLAW_APP_SECRET"
# Path(s) exempt from signature: the gateway watchdog probes the backend's health
# endpoint directly (not through the signing proxy), so it must not require a signature.
_DEFAULT_EXEMPT: frozenset[str] = frozenset({"/health"})
#: The most of the handed descriptor read: a secret is 65 bytes.
_HANDED_MAX = 4096
#: What the handed descriptor gave: the secret, or ``""`` and why it gave none. ``None`` until
#: the descriptor is read.
_handed: tuple[str, str] | None = None
_handed_lock = threading.Lock()


def _handed_secret() -> str:
    """The secret the supervisor wrote to the descriptor :data:`SECRET_FD_ENV` names, read to
    its end at the first call and kept; the name then leaves ``os.environ``. ``""`` when no
    descriptor is named.

    Raises :class:`RuntimeError` when one is named and gives no secret, so a backend never
    starts with nothing to check its requests against. The message names the descriptor and
    what it was, never what it held.
    """
    global _handed
    with _handed_lock:
        if _handed is None:
            named = os.environ.pop(SECRET_FD_ENV, None)
            if named is None:
                return ""
            _handed = _read_handed(named)
        secret, refused = _handed
    if refused:
        raise RuntimeError(f"personalclaw.sdk: no proxy secret was handed: {refused}")
    return secret


def _read_handed(named: str) -> tuple[str, str]:
    """The secret on the descriptor numbered *named*, and ``""``; or ``""`` and why none was
    read. Only a pipe or a socket is read: a terminal, a device or a file is left unread."""
    if not named.isdigit():
        return "", f"{SECRET_FD_ENV} is not a descriptor number"
    fd = int(named)
    try:
        mode = os.fstat(fd).st_mode
    except OSError:
        return "", f"descriptor {fd} is not open"
    if not (stat.S_ISFIFO(mode) or stat.S_ISSOCK(mode)):
        return "", f"descriptor {fd} is not a pipe or a socket"
    secret = _read_to_end(fd)
    return (secret, "") if secret else ("", f"descriptor {fd} held no secret")


def _read_to_end(fd: int) -> str:
    """What *fd* holds up to its end (at most :data:`_HANDED_MAX` bytes), stripped; ``""`` on an
    error. *fd* is then left reading nothing."""
    data = b""
    try:
        while len(data) <= _HANDED_MAX and (chunk := os.read(fd, _HANDED_MAX)):
            data += chunk
    except OSError:
        data = b""
    with contextlib.suppress(OSError):
        null = os.open(os.devnull, os.O_RDONLY)
        try:
            os.dup2(null, fd)
        finally:
            os.close(null)
    return data.decode("ascii", "replace").strip() if len(data) <= _HANDED_MAX else ""


def _verify(
    secret: str, method: str, path_qs: str, body: bytes, provided: str, window_secs: int
) -> tuple[bool, str]:
    """Constant-time verify. Returns ``(ok, reason)``; ``reason`` is set only on failure."""
    if not provided or ":" not in provided:
        return False, "absent or malformed signature"
    ts_str, mac = provided.split(":", 1)
    try:
        ts = int(ts_str)
    except ValueError:
        return False, "malformed timestamp"
    if abs(int(time.time()) - ts) > window_secs:
        return False, "stale signature (outside window)"
    expected = hmac_hex(secret, build_signing_string(ts, method, path_qs, body))
    if not hmac.compare_digest(expected, mac):
        return False, "signature mismatch"
    return True, ""


def _deny(request: web.Request, reason: str) -> None:
    """Record a denial without leaking the secret or the presented signature.

    An app backend is a separate process without core's ``sel()`` (the SecurityEventLog
    is a gateway singleton), so the honest equivalent of logging denials to the SEL
    is a structured stderr warning in the app process. Neither the secret nor the
    signature value is logged — only the method + path + a category reason.
    """
    print(
        f"[personalclaw.sdk.security] proxy-signature denied: {reason} "
        f"method={request.method} path={request.path}",
        file=sys.stderr,
        flush=True,
    )


def require_proxy_signature(
    secret: str | None = None,
    *,
    exempt_paths: Iterable[str] = _DEFAULT_EXEMPT,
    window_secs: int = PROXY_SIGNATURE_WINDOW_SECS,
) -> Callable[
    [web.Request, Callable[[web.Request], Awaitable[web.StreamResponse]]],
    Awaitable[web.StreamResponse],
]:
    """An aiohttp middleware that verifies the gateway proxy signature, **fail-closed**.

    Install it on the app backend's ``web.Application(middlewares=[require_proxy_signature()])``.

    Behavior:

    - The secret is read at construction from the descriptor ``PERSONALCLAW_APP_SECRET_FD``
      names, once per process, else from ``PERSONALCLAW_APP_SECRET`` (override via
      ``secret`` for tests). A named descriptor that gives no secret (not a pipe or a socket,
      closed, or empty) raises :class:`RuntimeError` here, so the backend does not start. If no
      secret is present otherwise, EVERY non-exempt request is refused (a backend with no
      verifiable caller serves nothing).
    - The raw request body is read once and stashed on ``request["body_bytes"]`` so a
      route handler reads it from there rather than consuming the single-read stream a
      second time — the ONE body-read mechanism shared with the app's ``_json`` helper.
    - Exempt paths (default ``/health``) skip the signature check — the watchdog probes
      health directly, not through the signing proxy.
    - For every other request: an absent, malformed, stale (outside ±``window_secs``), or
      mismatched signature returns ``401`` and the route body never runs. The compare is
      constant-time (:func:`hmac.compare_digest`).
    """
    resolved_secret = (
        secret if secret is not None else _handed_secret() or os.environ.get(APP_SECRET_ENV, "")
    )
    exempt = frozenset(exempt_paths)

    @web.middleware
    async def _middleware(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        # Read the body exactly once and stash it — the single body-read mechanism the
        # backend's own body parsing reuses (so the stream is never consumed twice).
        body = await request.read()
        request["body_bytes"] = body

        if request.path in exempt:
            return await handler(request)

        if not resolved_secret:
            _deny(request, "no app secret")
            return web.json_response({"error": "unauthorized"}, status=401)

        provided = request.headers.get(PROXY_SIGNATURE_HEADER, "")
        ok, reason = _verify(
            resolved_secret, request.method, request.raw_path, body, provided, window_secs
        )
        if not ok:
            _deny(request, reason)
            return web.json_response({"error": "unauthorized"}, status=401)

        return await handler(request)

    return _middleware
