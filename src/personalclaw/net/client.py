"""Egress enforcement plane — the ONE sanctioned outbound HTTP path.

``fetch(url, policy=...)`` is the single function tools/connectors/actions call. It:
  1. evaluates the URL (deny → uniform error + SEL audit, never silent),
  2. connects to the PINNED resolved IP so the name cannot rebind to a private IP
     between check and connect (closes the validate-then-reconnect TOCTOU window),
  3. re-evaluates EVERY redirect hop (a redirect to 169.254.169.254 is re-checked),
  4. enforces the byte cap (streamed) + timeout + scheme,
  5. emits a SEL audit event on allow + deny.

A blocked fetch raises :class:`EgressBlocked`, carrying the guard's reason +
recovery hints so callers surface it through the uniform tool-result contract rather
than as an opaque stall.

``fetch`` buffers the body under the policy's byte cap, which a model download is not: a
synchronous caller that streams a large file opens it with :func:`open_url` instead, which asks
the guard about every request it sends (each redirect hop too) through :func:`check`, under the
connector policy with the owner's Network egress settings on it, and audits each answer.
"""

import http.client
import logging
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from personalclaw.net.guard import GuardDecision, dialled_url, evaluate, refusal_for
from personalclaw.net.header_limits import RESPONSE_HEADER_LINE_MAX
from personalclaw.net.policy import CONNECTOR, STRICT, EgressPolicy, egress_policy_for

logger = logging.getLogger(__name__)


class EgressBlocked(Exception):
    """A fetch was denied by the egress guard (pre-flight or a redirect hop)."""

    def __init__(self, decision: GuardDecision) -> None:
        super().__init__(decision.reason or "egress blocked")
        self.decision = decision
        self.recovery_hints = decision.recovery_hints
        self.risk_level = decision.risk_level


def refusal_in(exc: BaseException | None) -> EgressBlocked | None:
    """The egress guard's refusal that *exc* is or was raised over, or ``None``.

    A client library that cannot send a request wraps the failure in an error of its own and keeps
    the refusal as its cause, so the chain is read, ``__cause__`` and ``__context__`` alike."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, EgressBlocked):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


@dataclass
class FetchResponse:
    """A completed, guarded fetch."""

    url: str  # final URL (after redirects)
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    truncated: bool = False  # body hit max_bytes

    @property
    def text(self) -> str:
        charset = "utf-8"
        ctype = self.headers.get("Content-Type", "")
        if "charset=" in ctype:
            charset = ctype.split("charset=", 1)[1].split(";", 1)[0].strip() or "utf-8"
        return self.body.decode(charset, errors="replace")


def audit(
    url: str, policy: EgressPolicy, *, outcome: str, reason: str = "", door: str = "net.fetch"
) -> None:
    """Emit a SEL audit event for an egress allow/deny (best-effort), named for the *door* that
    asked the guard: ``net.fetch`` for this module's own requests, ``web.render`` for the
    headless render's pre-flight. The URL is masked of each value the work asking was handed
    (``filled_secrets.masked_here``) before it is cut: a request's key can ride in its query."""
    try:
        from personalclaw.filled_secrets import masked_here
        from personalclaw.sel import sel

        sel().log_api_access(
            caller=f"{door}:{policy.name}",
            operation="egress_fetch",
            outcome=outcome,
            source="net",
            resources=masked_here(url)[:200],
            error=reason[:200],
        )
    except Exception:
        logger.debug("egress SEL audit failed", exc_info=True)


def _pinned_resolver(host_to_ips: dict[str, list[str]]):
    """An aiohttp AbstractResolver that returns ONLY the pre-validated pinned IPs for
    a host — so the connector dials those exact IPs (no second DNS lookup = no rebind).
    A name it holds no checked address for is refused, never looked up: each hop of a fetch
    pins its own host, so the connector asking for any other name is a mismatch, and failing it
    is the only way to keep every address dialled one the egress guard checked."""
    from aiohttp.abc import AbstractResolver

    class _PinnedResolver(AbstractResolver):
        async def resolve(self, host, port=0, family=0):
            import socket as _s

            hosts = []
            for ip in host_to_ips.get(host, []):
                fam = _s.AF_INET6 if ":" in ip else _s.AF_INET
                if family in (0, fam):
                    hosts.append(
                        {
                            "hostname": host,
                            "host": ip,
                            "port": port,
                            "family": fam,
                            "proto": 0,
                            "flags": 0,
                        }
                    )
            if not hosts:
                raise OSError(f"{host!r} has no address the egress guard checked; not dialled")
            return hosts

        async def close(self) -> None:
            return None

    return _PinnedResolver()


#: How every request `net.fetch` and `net.open_url` send names PersonalClaw, unless its caller sets
#: a User-Agent of its own (an integration's own name stays its own: a GitHub app's). In the form
#: sites that refuse a generic client identity accept: Wikipedia's robot policy refuses the HTTP
#: library's own ``Python/3.x aiohttp/…``, which every request without one used to send.
#: No version in it: the name and where to read about it are what such a policy asks for, and the
#: SDK publishes this value (`sdk.net.USER_AGENT`), which a version would change at every release.
USER_AGENT = "Mozilla/5.0 (compatible; PersonalClaw; +https://github.com/PersonalClaw/PersonalClaw)"


def _named(headers: dict[str, str] | None) -> dict[str, str]:
    """*headers*, with :data:`USER_AGENT` added when they carry no User-Agent (in any case)."""
    if any(k.lower() == "user-agent" for k in (headers or {})):
        return dict(headers or {})
    return {**(headers or {}), "User-Agent": USER_AGENT}


async def fetch(
    url: str,
    *,
    policy: EgressPolicy = STRICT,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    resolver=None,
) -> FetchResponse:
    """Perform a guarded outbound HTTP request. Raises :class:`EgressBlocked` if the
    URL (or any redirect hop) is denied. ``resolver`` is injectable for testing the
    guard without real DNS."""
    return await fetch_as(
        "net.fetch",
        url,
        policy=policy,
        method=method,
        headers=headers,
        data=data,
        resolver=resolver,
    )


async def fetch_as(
    door: str,
    url: str,
    *,
    policy: EgressPolicy = STRICT,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    resolver=None,
) -> FetchResponse:
    """:func:`fetch` for core's own doors, its audit rows naming *door* (:func:`audit`), as the
    headless render's do (``web.render``). The SDK re-exports :func:`fetch` alone, so an app's
    requests are always audited as ``net.fetch`` and no app can file them under another door."""
    import aiohttp
    import yarl

    # DISABLE_LIVE_WRITES: refuse a non-GET/HEAD (write) method to a
    # non-loopback host when live writes are disabled. A loopback target is the
    # local gateway itself (not an outward write), so it is exempt. Typed refusal —
    # never a silent no-op — so a test asserting a write fails loudly.
    if method.upper() not in ("GET", "HEAD"):
        from personalclaw.guardrails.writes import live_writes_disabled

        if live_writes_disabled():
            host = (urlparse(url).hostname or "").lower()
            _loopback_hosts = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
            is_loopback = host in _loopback_hosts or host.endswith(".localhost")
            if not is_loopback:
                from personalclaw.guardrails.writes import LiveWriteDisabled

                raise LiveWriteDisabled(f"{method} {url}")

    guard_kw = {"resolver": resolver} if resolver is not None else {}
    decision = evaluate(url, policy, **guard_kw)
    if not decision.allow:
        audit(url, policy, outcome="denied", reason=decision.reason, door=door)
        raise EgressBlocked(decision)
    audit(url, policy, outcome="allowed", door=door)

    timeout = aiohttp.ClientTimeout(total=policy.timeout_s)
    cur_url = url
    cur_decision = decision
    headers = _named(headers)

    for _hop in range(policy.max_redirects + 1):
        # Pin this hop's host to its validated IPs (when the policy pins), under the exact name
        # the connector will ask its resolver for.
        connector = None
        if policy.pin_resolved_ip and cur_decision.pinned_ips:
            asked = yarl.URL(cur_url).raw_host or ""
            connector = aiohttp.TCPConnector(
                resolver=_pinned_resolver({asked: cur_decision.pinned_ips})
            )
        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            max_line_size=RESPONSE_HEADER_LINE_MAX,
            max_field_size=RESPONSE_HEADER_LINE_MAX,
        ) as session:
            async with session.request(
                method,
                cur_url,
                headers=headers,
                data=data,
                allow_redirects=False,
            ) as resp:
                if resp.status in (301, 302, 303, 307, 308) and resp.headers.get("Location"):
                    # Re-evaluate the redirect target against the SAME policy — a
                    # redirect to a private IP / IMDS is blocked here, the gap an
                    # allow_redirects=True client leaves open.
                    nxt = str(resp.headers["Location"])
                    nxt = _absolutize(cur_url, nxt)
                    hop_decision = evaluate(nxt, policy, **guard_kw)
                    if not hop_decision.allow:
                        audit(
                            nxt,
                            policy,
                            outcome="denied",
                            reason=f"redirect: {hop_decision.reason}",
                            door=door,
                        )
                        raise EgressBlocked(hop_decision)
                    # 303 (and commonly 301/302 from POST) → GET; 307/308 preserve method.
                    if resp.status == 303:
                        method, data = "GET", None
                    cur_url, cur_decision = nxt, hop_decision
                    continue

                body, truncated = await _read_capped(resp, policy.max_bytes)
                return FetchResponse(
                    url=cur_url,
                    status=resp.status,
                    headers={k: v for k, v in resp.headers.items()},
                    body=body,
                    truncated=truncated,
                )

    # Exhausted the redirect budget.
    blocked = GuardDecision(
        allow=False,
        url=cur_url,
        reason=f"too many redirects (> {policy.max_redirects})",
        risk_level="caution",
        recovery_hints=["The URL redirects too many times; fetch the final URL directly."],
    )
    audit(cur_url, policy, outcome="denied", reason=blocked.reason, door=door)
    raise EgressBlocked(blocked)


async def _read_capped(resp, max_bytes: int) -> tuple[bytes, bool]:
    """Stream the body up to ``max_bytes``; returns (body, truncated)."""
    chunks: list[bytes] = []
    total = 0
    truncated = False
    async for chunk in resp.content.iter_chunked(65536):
        chunks.append(chunk)
        total += len(chunk)
        if total >= max_bytes:
            truncated = True
            break
    body = b"".join(chunks)[:max_bytes]
    return body, truncated


def _absolutize(base: str, location: str) -> str:
    """Resolve a (possibly relative) redirect Location against the current URL."""
    from urllib.parse import urljoin

    return urljoin(base, location)


#: How a refused download's sentence ends: the owner's next step once the host is allowed.
DOWNLOAD_AGAIN = "then start the download again"


def check(url: str, *, then: str = DOWNLOAD_AGAIN) -> None:
    """Ask the egress guard about one request a client is about to send, under the connector
    policy with the owner's Network egress settings on it, and audit the answer.

    A refusal raises :class:`EgressBlocked`, its message the sentence the owner reads: what was
    refused and the setting that allows it, ending in *then*."""
    policy = egress_policy_for(CONNECTOR)
    decision = evaluate(url, policy)
    if decision.allow:
        audit(url, policy, outcome="allowed")
        return
    audit(url, policy, outcome="denied", reason=decision.reason)
    refused = EgressBlocked(decision)
    refused.args = (refusal_for(url, decision, then=then),)
    raise refused


class _AskTheGuardFirst(urllib.request.BaseHandler):
    """Asks the guard about each request before any handler opens it.

    ``default_open`` is the hook the standard library's opener calls for every request it
    sends, of any scheme, the requests it sends to follow a redirect included, before the
    handler for the scheme. Returning nothing lets that handler open the request."""

    def __init__(self, then: str) -> None:
        self._then = then

    def default_open(self, req: urllib.request.Request) -> None:
        # The request goes out under the host's ASCII form, the name the guard checks, so
        # urllib's own encoding (IDNA 2003) never picks another (a redirect's included).
        req.full_url = dialled_url(req.full_url)
        check(req.full_url, then=self._then)
        return None


def open_url(url: str, *, timeout_s: float, then: str = DOWNLOAD_AGAIN) -> http.client.HTTPResponse:
    """Open *url* with the standard library's client, every request it sends asked of the
    egress guard first (:func:`check`), each redirect hop included: a refused host is never
    contacted. For a synchronous caller streaming a large body, which :func:`fetch` is not for.

    Raises :class:`EgressBlocked` for a refused request, before it is sent, and otherwise what
    ``urllib.request.urlopen`` raises. *timeout_s* bounds each socket operation, as
    ``urlopen``'s does. The proxy settings in the environment apply, read on each call.

    What it cannot do that :func:`fetch` does: the guard checks the address the name resolves to
    when it is asked, and the client then resolves the name again for itself, so the connection
    is not held to the address the guard checked."""
    opener = urllib.request.build_opener(_AskTheGuardFirst(then))
    # Named as every request `net.fetch` sends is (`USER_AGENT`), not as urllib's `Python-urllib/…`.
    opener.addheaders = [("User-Agent", USER_AGENT)]
    response: http.client.HTTPResponse = opener.open(dialled_url(url), timeout=timeout_s)
    return response
