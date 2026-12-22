"""This home's running gateway, as a command run for the home reaches it, and nothing else.

``personalclaw token``, ``status``, ``logout``, ``auth revoke`` and ``auth rotate-key``, ``chat``,
``run``, ``spawn``, ``cron trigger`` and ``doctor`` each talk to a running gateway, and all but
``status`` hand it one of this home's secrets: the local secret (``.local_secret``), the
credential that signs the owner in, or the internal one (``.internal_secret``) for an internal
route. They found the gateway by a port: the ``--port`` typed, ``PERSONALCLAW_PORT``, the port
in ``dashboard.url``, else 10000, and never asked who answered there. Nothing a gateway started
with ``--port`` or ``--port auto`` writes is any of those, so for a home whose gateway listened
anywhere else the command sent the secret to whatever listened on 10000: another home's gateway,
or any other program holding that port.

So a command asks here, once, and gets a :class:`HomeGateway` or a sentence that says why not:

* **Where.** The port the home's gateway recorded once it listened: ``gateway_base``'s runtime
  record, kept inside the home, whose pid must still be alive. ``--port`` and
  ``PERSONALCLAW_PORT`` may name a port explicitly instead. Nothing else is a source and no port
  is assumed, so with neither there is no gateway of this home to talk to, and
  :class:`NoGatewayRunning` says so with the command that starts one.
* **Whose.** Before anything that carries a credential is sent, the gateway at that port is asked
  which home it serves. ``GET /api/healthz`` answers without a sign-in and carries ``home_id``,
  a fingerprint of the gateway's resolved home (:func:`home_id`); this side computes the same
  for its own home and compares. A fingerprint of a path can be guessed, so the read also
  carries a fresh nonce, and a gateway proves it holds this home's local secret by answering
  with :func:`gateway_proof` of it, the nonce, and the address and port it was asked at; this
  side checks it, at ``127.0.0.1`` and the port it asked, before the secret goes anywhere.
  Another home's gateway, a program that is not a gateway, one that cannot prove it holds the
  secret, or a port that does not answer is :class:`NotThisHomesGateway`, and nothing more is
  sent to it.
* **How.** Every request goes to ``127.0.0.1``, the address the identity was read at, never to a
  name that may resolve to another socket. None goes through a proxy from the environment: urllib
  hands even a loopback request to ``HTTP_PROXY``, its headers included. And none follows a
  redirect, which would carry the same headers on to wherever the redirect points
  (:func:`open_loopback`).

A child of the gateway (the ``mcp-core`` server an agent CLI runs, the MCP servers' tool-policy
read) is handed the port its gateway listens on and sends the home's internal secret there
(``.internal_secret``: another file, with another value, that opens the internal routes and
nothing else; a sandbox shows a child that one alone), and may outlive that gateway. It asks the
same question before every call, at :func:`child_base`, and the gateway proves it holds each
secret the child reads (``proof``, ``internal_proof``).

Only :func:`reach` makes a :class:`HomeGateway`, and only a :class:`HomeGateway` reads the
home's secret to send it: ``tests/test_a_command_reaches_only_its_own_homes_gateway.py`` holds
the tree to both, and drives every command against another home's gateway.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from personalclaw import gateway_base
from personalclaw.config import loader as config_loader
from personalclaw.owner_only import INTERNAL_SECRET, LOCAL_SECRET

#: The one address a command reaches its gateway at. The identity read and every request after it
#: go to the same socket: ``localhost`` can resolve to ``::1``, where another program may listen.
LOOPBACK_HOST = "127.0.0.1"

#: How long one identity read waits for an answer, and how many reads are made.
#:
#: Both numbers were MEASURED, not chosen. At a 2 s single read, a gateway that was alive and
#: serving answered ``/api/healthz`` in more than 2 s while it was busy: three reads came back
#: empty, and the fourth answered in 0.67 s. Misreading a live gateway as absent is not cosmetic:
#: ``personalclaw run`` then starts a second gateway on the same home, whose fresh
#: ``.local_secret`` replaces the first one's, and the home's running gateway can no longer sign
#: anything in. So a timeout is read again; a refused connection, which is unambiguous, is not.
ANSWER_TIMEOUT_SECS = 10.0
ANSWER_ATTEMPTS = 3

#: The most of an identity answer that is read: a gateway's is about 150 bytes.
_ANSWER_LIMIT = 64 * 1024

#: What :func:`_healthz` says of a port where nothing listens, and of one that does not answer.
_NOTHING = "nothing listens"
_SILENT = "no answer"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect is the gateway's answer, never followed: following one would carry the request's
    headers, a secret among them, to wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201
        return None


#: Every request a command sends its gateway: no proxy from the environment, no redirects.
_LOOPBACK = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirects())


class GatewayError(Exception):
    """A request to this home's gateway was not sent, or was not answered. The message is the
    sentence a command prints: what happened, and what to do about it."""


class NoGatewayRunning(GatewayError):
    """No gateway of this home is running, so nothing was sent anywhere.

    The one refusal a command may act on by itself, for what it can do without a gateway: ``run``
    starts one for its turn, ``auth revoke`` and ``auth rotate-key`` change the home directly,
    ``doctor`` measures in its own process, ``status`` reports it.
    """


class NotThisHomesGateway(GatewayError):
    """The port named is not where this home's gateway answers, so no credential was sent there.

    A gateway of this home may still be running somewhere, so a command does nothing by itself on
    this one: changing the home behind a running gateway's back is what it must not do.
    """


def home_id(home: str | os.PathLike[str] | None = None) -> str:
    """A short, stable, non-reversible id for a home: the ``home_id`` a gateway's ``/api/healthz``
    answers with, and what a command compares it with.

    A fingerprint and not the path: ``/api/healthz`` answers without a sign-in and the gateway can
    bind ``0.0.0.0``, so a path there would hand every unauthenticated client on the network the
    owner's username and folder layout. A caller does not need the path, only to compare. *home*
    is the active home when none is named, and it is resolved first, so a home named through a
    link or by a relative path has the id of the folder it is.

    Reproduce it for the home you expect, then compare::

        python3 -c 'import hashlib,pathlib,os; \\
            p=pathlib.Path(os.environ["PERSONALCLAW_HOME"]).expanduser().resolve(); \\
            print(hashlib.sha256(str(p).encode()).hexdigest()[:16])'
    """
    path = Path(home) if home is not None else config_loader.resolve_config_dir()
    return hashlib.sha256(str(path.expanduser().resolve()).encode("utf-8")).hexdigest()[:16]


def open_loopback(request: urllib.request.Request, *, timeout: float) -> Any:
    """Send *request* to a gateway on this machine, and return the response urllib gives.

    Never through a proxy from the environment, and never on to where a redirect points (an error
    status, a redirect among them, raises ``HTTPError`` as ``urlopen`` does). Refuses a URL whose
    host is not this machine's loopback: this is the transport for a command's own gateway, and
    nothing else may borrow it.
    """
    host = urlsplit(request.full_url).hostname or ""
    if host not in {LOOPBACK_HOST, "localhost", "::1"}:
        raise ValueError(f"{request.full_url} is not a gateway on this machine")
    return _LOOPBACK.open(request, timeout=timeout)


def timed_out(exc: BaseException) -> bool:
    """Whether a failed :func:`open_loopback` call is a gateway too slow to answer in time, not one
    that is gone: a read timeout raises ``TimeoutError``, a connect timeout a ``URLError`` whose
    reason is one. A refused or reset connection is neither (``_healthz`` tells them apart so)."""
    return isinstance(exc, TimeoutError) or (
        isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError)
    )


def _decoded(raw: bytes) -> dict[str, Any]:
    """A JSON object from *raw*, or ``{}`` for anything else."""
    try:
        value = json.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


#: What a gateway's proof that it holds its home's local secret is made over, besides the nonce the
#: caller sent and the address and port it was asked at (:func:`gateway_proof`).
PROOF_CONTEXT = "personalclaw-gateway-proof"

#: The same for its proof that it holds the home's internal secret (``internal_proof``), so a
#: proof under one secret never passes for the other.
INTERNAL_PROOF_CONTEXT = "personalclaw-gateway-internal-proof"

#: Each secret a command sends, by the header it goes in: the file its gateway writes it to at
#: each start (``owner_only``), the field of the identity answer that proves the gateway holds it,
#: and the context that proof is made in. The local secret signs the owner in or out; the
#: internal one opens the internal routes alone. They are two files with two values, and a
#: command reads only the one its header names.
_SECRETS: dict[str, tuple[str, str, str]] = {
    "X-Local-Secret": (LOCAL_SECRET, "proof", PROOF_CONTEXT),
    "X-Internal-Secret": (INTERNAL_SECRET, "internal_proof", INTERNAL_PROOF_CONTEXT),
}


def new_nonce() -> str:
    """A fresh nonce for one identity read: 32 hex characters, never sent twice."""
    return secrets.token_hex(16)


def is_nonce(value: str) -> bool:
    """Whether *value* is a nonce as :func:`new_nonce` makes one."""
    return len(value) == 32 and all(c in "0123456789abcdef" for c in value)


def proof_address(address: str) -> str:
    """*address*, as a socket reports it, the way a proof names it: an IPv4 address mapped into
    IPv6 as itself, an IPv6 address without its zone and compressed. Anything else as it came."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return address
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return str(ip.ipv4_mapped)
    return str(ip)


def gateway_proof(
    secret: str, nonce: str, port: int, *, address: str, context: str = PROOF_CONTEXT
) -> str:
    """What a gateway holding the local secret *secret* answers an identity read carrying *nonce*
    with, asked at *address* and *port*: HMAC-SHA256 under the secret, over *context*
    (:data:`PROOF_CONTEXT`, or :data:`INTERNAL_PROOF_CONTEXT` for the internal secret), the
    nonce, the address (:func:`proof_address`) and the port. The nonce makes each proof good for
    one read only, and the address and port bind it to the socket the caller reached: a program
    at one address or port cannot ask the real gateway at another for a proof and pass it on."""
    message = f"{context}\n{nonce}\n{proof_address(address)}\n{port}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def _proved(
    said: dict[str, Any],
    secret: str,
    nonce: str,
    port: int,
    *,
    field: str = "proof",
    context: str = PROOF_CONTEXT,
) -> bool:
    """Whether *said*, the answer to an identity read carrying *nonce* at ``127.0.0.1``:*port*,
    proves in its *field* that its gateway holds *secret*, and was asked there."""
    proof = said.get(field)
    if not isinstance(proof, str):
        return False
    expected = gateway_proof(secret, nonce, port, address=LOOPBACK_HOST, context=context)
    return hmac.compare_digest(proof.encode(), expected.encode())


def _home_secret(home: Path, name: str = LOCAL_SECRET) -> str:
    """This home's secret *name* (:data:`_SECRETS`), which its gateway writes as it starts, or
    ``""`` for none, or for one this process cannot read."""
    try:
        return (home / name).read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _shown_none(home: Path, name: str) -> bool:
    """Whether this home's secret *name* is there and this process is shown none of it, as a
    sandbox shows it (``sandbox``): macOS refuses its read (EPERM), and the Linux launcher binds
    an empty file over it. A secret that is not there was hidden by no sandbox: a process on the
    host reads none before its gateway writes it."""
    try:
        return not (home / name).read_text(encoding="utf-8").strip()
    except PermissionError as exc:
        return exc.errno == errno.EPERM
    except OSError:
        return False


def _unproved_secret(said: dict[str, Any], home: Path, nonce: str, port: int) -> str:
    """The field of *said* that fails to prove its gateway holds one of this home's secrets that
    this process reads, or ``""`` when every such proof holds. A secret this process cannot read
    (the local one, in a sandbox) is not one it would send, so it asks for no proof of it."""
    for name, field, context in _SECRETS.values():
        secret = _home_secret(home, name)
        if secret and not _proved(said, secret, nonce, port, field=field, context=context):
            return field
    return ""


def _healthz(
    port: int, *, attempts: int = ANSWER_ATTEMPTS, nonce: str = ""
) -> dict[str, Any] | str:
    """What answers ``GET /api/healthz`` on loopback *port*: the JSON object it answered with
    (``{}`` for an answer that is not one), else :data:`_NOTHING` or :data:`_SILENT`.

    The read carries nothing: no secret, no token, no cookie; with *nonce*, the nonce a gateway
    answers its proof for (:func:`gateway_proof`).
    """
    query = f"?nonce={nonce}" if nonce else ""
    request = urllib.request.Request(f"http://{LOOPBACK_HOST}:{port}/api/healthz{query}")
    for attempt in range(max(1, attempts)):
        try:
            with open_loopback(request, timeout=ANSWER_TIMEOUT_SECS) as resp:
                return _decoded(resp.read(_ANSWER_LIMIT)) if resp.status == 200 else {}
        except urllib.error.HTTPError:
            return {}  # something answered, and not as a gateway's healthz does
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, TimeoutError):
                return _NOTHING  # refused, or no route to it: nothing listens there
        except TimeoutError:
            pass  # it took the connection and said nothing in time: ambiguous, so asked again
        except (http.client.HTTPException, OSError):
            return {}  # it took the connection and did not speak HTTP
        if attempt == attempts - 1:
            return _SILENT
    return _SILENT  # pragma: no cover - the loop always returns


def _start_command() -> str:
    """The command that starts this home's gateway: ``personalclaw restart`` when a service is
    installed for this home (its service manager runs the gateway), else ``personalclaw gateway``.
    """
    try:
        from personalclaw.service import controller

        installed = controller.this_homes_service() is not None
    except Exception:  # noqa: BLE001 - naming the command must not hide the refusal it ends
        installed = False
    return "personalclaw restart" if installed else "personalclaw gateway"


@dataclass(frozen=True)
class HomeGateway:
    """This home's running gateway, once it has shown it serves this home. Made by :func:`reach`.

    *pid* is the process that answered, as its ``/api/healthz`` said.
    """

    home: Path
    port: int
    pid: int

    @property
    def url(self) -> str:
        return f"http://{LOOPBACK_HOST}:{self.port}"

    def sign_in(self, ttl: str, *, timeout: float = 5.0) -> dict[str, Any]:
        """Trade this home's local secret for a sign-in (``GET /api/token/local``), lasting *ttl*
        in the endpoint's grammar (``30m``, ``20h``, ``7d``): the gateway's reply, its ``token``
        and how long it lasts. Raises :class:`GatewayError` when it does not sign one in."""
        status, answer = self._send(
            "GET",
            f"/api/token/local?ttl={quote(ttl, safe='')}",
            secret_header="X-Local-Secret",
            timeout=timeout,
        )
        if status != 200:
            raise GatewayError(
                f"This home's gateway on port {self.port} did not sign this command in: "
                f"{error_text(answer, status)}"
            )
        return answer

    def post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        secret_header: str,
        work: str = "",
        bearer: str = "",
        timeout: float = 5.0,
    ) -> tuple[int, dict[str, Any]]:
        """POST *body* to *path* with the home's secret *secret_header* names in it:
        ``X-Local-Secret`` (the local secret) for a route that signs the owner in or out,
        ``X-Internal-Secret`` (the internal secret, another file and value) for one of the
        internal routes, which also needs the *work* the call does, sent as
        ``X-Session-Key``. With *bearer* (a sign-in from :meth:`sign_in`), a signed-in route
        that asks for the owner's presence takes the local secret as that presence.

        Returns the status and the answer, an error status included. Raises :class:`GatewayError`
        when the gateway could not be asked at all.
        """
        return self._send(
            "POST",
            path,
            secret_header=secret_header,
            work=work,
            bearer=bearer,
            body=body,
            timeout=timeout,
        )

    def answers(self) -> bool:
        """Whether this home's gateway still answers on its port (one quick read): for a command
        that failed part way, to say whether its gateway went away."""
        said = _healthz(self.port, attempts=1)
        return isinstance(said, dict) and said.get("home_id") == home_id(self.home)

    def gone(self) -> str:
        """What a command says once this gateway has stopped answering since it was reached."""
        return (
            f"No gateway is running for this home ({self.home}) any more: it no longer answers "
            f"on port {self.port}. Start it with: {_start_command()}"
        )

    def _secret(self, header: str) -> str:
        """The home's secret that *header* carries (:data:`_SECRETS`), which its gateway writes
        each time it starts: the local secret for ``X-Local-Secret``, the internal one for
        ``X-Internal-Secret``, and no other."""
        name = _SECRETS[header][0]
        path = self.home / name
        which = "local" if name == LOCAL_SECRET else "internal"
        if (
            name == LOCAL_SECRET
            and not _home_secret(self.home)
            and _home_secret(self.home, INTERNAL_SECRET)
        ):
            # Only a sandbox shows the internal secret and not the local one (`sandbox`).
            raise GatewayError(
                "This command signs the owner in or out, which a command run inside "
                "PersonalClaw's sandbox cannot do, so run it in your own terminal instead."
            )
        if (
            name == INTERNAL_SECRET
            and _shown_none(self.home, INTERNAL_SECRET)
            and _shown_none(self.home, LOCAL_SECRET)
        ):
            # Only a sandbox shows neither secret of a gateway that answers: the sandbox of a
            # step, a hook or a schedule's command, which serves no agent CLI's tools
            # (`sandbox_writes.serving_tools`). A restart writes nothing it can read.
            raise GatewayError(
                "This command uses PersonalClaw's internal sign-in, which a step, hook or "
                "schedule run inside PersonalClaw's sandbox cannot use, so run it in your own "
                "terminal, the default dashboard terminal or an agent's shell, or set that "
                "step's sandbox to off."
            )
        try:
            secret = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise GatewayError(
                f"This home's gateway answers on port {self.port}, but its {which} secret cannot "
                f"be read ({path}: {exc.strerror or exc}), so this command cannot sign in to it."
            ) from exc
        if not secret:
            raise GatewayError(
                f"This home's gateway answers on port {self.port}, but its {which} secret "
                f"({path}) is empty. The gateway writes it as it starts: restart it with: "
                f"{_start_command()}"
            )
        return secret

    def _send(
        self,
        method: str,
        path: str,
        *,
        secret_header: str,
        timeout: float,
        work: str = "",
        bearer: str = "",
        body: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        headers = {secret_header: self._secret(secret_header)}
        if work:
            headers["X-Session-Key"] = work
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with open_loopback(request, timeout=timeout) as resp:
                return int(resp.status), _decoded(resp.read())
        except urllib.error.HTTPError as exc:
            return int(exc.code), _decoded(exc.read())
        except (urllib.error.URLError, http.client.HTTPException, OSError) as exc:
            reason = getattr(exc, "reason", None) or exc
            raise GatewayError(
                f"This home's gateway on port {self.port} could not be asked ({reason})."
            ) from exc


def error_text(answer: dict[str, Any], status: int) -> str:
    """What a gateway's error answer says: the message of its envelope (``{"error": {"code",
    "message"}}`` or ``{"error": "…"}``), else its status."""
    error = answer.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or error.get("code") or f"HTTP {status}")
    return str(error) if error else f"HTTP {status}"


def _named_port(port: int | None, *, handed: bool = False) -> tuple[int, str] | None:
    """The port named explicitly, and the words that say who named it: ``--port`` (or, for a
    child of the gateway, the port it was *handed*) first, then ``PERSONALCLAW_PORT``. ``None``
    when neither names one. Raises :class:`GatewayError` for a name that is not a port: a command
    asks nothing of a port it cannot read."""
    if port is not None:
        named, words = port, "which this process was handed" if handed else "which --port names"
    else:
        raw = os.environ.get(gateway_base.PORT_ENV, "").strip()
        if not raw:
            return None
        try:
            named = int(raw)
        except ValueError:
            raise GatewayError(
                f"{gateway_base.PORT_ENV}={raw!r} is not a port, so no gateway was asked. Unset "
                "it, or set it to the port this home's gateway listens on."
            ) from None
        words = f"which {gateway_base.PORT_ENV} names"
    if not 1 <= named <= 65535:
        raise GatewayError(f"{named} is not a port (1 to 65535), so no gateway was asked.")
    return named, words


def reach(port: int | None = None, *, handed: bool = False) -> HomeGateway:
    """This home's running gateway: at the port it recorded, or at *port* (``--port``, or the port
    a child of the gateway was *handed*) or ``PERSONALCLAW_PORT`` when one names a port, once that
    gateway has shown it serves this home.

    Raises :class:`NoGatewayRunning` when no gateway of this home is running, and
    :class:`NotThisHomesGateway` when the port named is not where this home's gateway answers,
    or what answers there cannot prove it holds this home's local secret. Before either, the only
    request sent is the identity read, which carries a fresh nonce and no credential.
    """
    home = config_loader.resolve_config_dir()
    named = _named_port(port, handed=handed)
    recorded = gateway_base.live_gateway()
    if named is None:
        if recorded is None:
            raise NoGatewayRunning(
                f"No gateway is running for this home ({home}). Start it with: {_start_command()}"
            )
        target, words = recorded.port, "where this home's gateway said it listens"
    else:
        target, words = named
    nonce = new_nonce()
    said = _healthz(target, nonce=nonce)
    if said == _NOTHING:
        if recorded is not None and named is not None and recorded.port != target:
            raise NotThisHomesGateway(
                f"Nothing listens on port {target}, {words}, so nothing was sent there. This "
                f"home's gateway listens on port {recorded.port}."
            )
        raise NoGatewayRunning(
            f"No gateway is running for this home ({home}): nothing listens on port {target}, "
            f"{words}. Start it with: {_start_command()}"
        )
    if not isinstance(said, dict):  # it took the connection and never answered
        waited = int(ANSWER_TIMEOUT_SECS * ANSWER_ATTEMPTS)
        raise NotThisHomesGateway(
            f"Port {target}, {words}, did not answer within {waited} seconds, so this home's "
            "local secret was not sent there. If this home's gateway is starting, try again in a "
            "moment."
        )
    if said.get("home_id") == home_id(home):
        field = _unproved_secret(said, home, nonce, target)
        if field:
            raise NotThisHomesGateway(_unproved(target, words, home, said, field))
        pid = said.get("pid")
        return HomeGateway(home=home, port=target, pid=pid if isinstance(pid, int) else 0)
    whose = (
        "another PersonalClaw home's gateway"
        if said.get("status") == "ok" and isinstance(said.get("home_id"), str)
        else "a program that is not a PersonalClaw gateway"
    )
    if recorded is None:
        then = f"No gateway is running for this home. Start it with: {_start_command()}"
    elif recorded.port != target:
        then = f"This home's gateway listens on port {recorded.port}."
    else:
        then = f"This home's gateway no longer runs there. Start it with: {_start_command()}"
    raise NotThisHomesGateway(
        f"Port {target}, {words}, is answered by {whose}, not by this home's ({home}), so this "
        f"home's local secret was not sent to it. {then}"
    )


def _unproved(
    target: int, words: str, home: Path, said: dict[str, Any], field: str = "proof"
) -> str:
    """The sentence for a port answered by something that says it is this home's gateway and
    did not prove, in its *field*, it holds this home's secret: an older gateway gives no proof
    at all, and one from before the internal secret gives no ``internal_proof``."""
    which = "local secret" if field == "proof" else "internal secret"
    if field not in said:
        return (
            f"Port {target}, {words}, is answered by a gateway that says it serves this home "
            f"({home}) but did not prove it holds this home's {which}, so the secret was not "
            "sent to it. If it is this home's gateway from an older PersonalClaw, restart it: "
            f"{_start_command()}"
        )
    return (
        f"Port {target}, {words}, is answered by a program that says it serves this home ({home}) "
        f"with a proof this home's {which} did not make at {LOOPBACK_HOST}, so the secret was "
        "not sent to it. If it is this home's gateway from an older PersonalClaw, or "
        "the home's secret was replaced since it started (another gateway was started on this "
        f"home), restart it: {_start_command()}"
    )


def child_base(port: int) -> str:
    """The base a child of this home's gateway calls it at, ``http://127.0.0.1:<port>``, once the
    gateway at *port*, the port the child was handed, has proved it serves this home.

    A child can outlive the gateway that started it (an agent CLI session kept running), and its
    port may then be held by another home's gateway or by a program that is not one. So before
    every call that carries the secret the port is asked whose it is, as :func:`reach` asks for a
    command, proof included: a gateway that restarted could have lost its port to another between
    two calls that both got through. Raises :class:`GatewayError`, with the sentence that says
    why, and nothing is sent.
    """
    return reach(port, handed=True).url
