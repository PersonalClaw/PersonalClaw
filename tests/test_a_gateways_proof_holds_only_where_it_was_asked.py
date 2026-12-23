"""A gateway's proof that it holds its home's local secret holds only where it was asked.

A caller sends the home's local secret to ``127.0.0.1:<port>`` only once the gateway there proves it
holds that secret, over a fresh nonce (``home_gateway.reach``, a scheduled script's ``_proved``, the
desktop app's ``homeGateway.reach``). The proof is made over the socket the read arrived on, read
from the socket itself (``handlers_system._proof_for``): its port, and its address. A gateway asked
anywhere other than ``127.0.0.1`` (``::1``, another loopback address, the machine's own address)
answers a proof no caller takes, so a program at ``127.0.0.1`` that passes a read on to it and its
answer back gets nothing sent to it.

Driven against the gateway's own ``/api/healthz`` route: as a mocked socket for each address, and on
real sockets, the gateway on ``::1`` and a program on ``127.0.0.1`` at the same port passing every
byte through.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from personalclaw import home_gateway

pytestmark = pytest.mark.security

SECRET = "this-homes-local-secret"
PORT = 47321


def _ipv6_loopback() -> bool:
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.bind(("::1", 0))
        return True
    except OSError:
        return False


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "this-home"
    home.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    (home / "config.json").write_text(json.dumps({"dashboard": {"url": ""}}), encoding="utf-8")
    (home / ".local_secret").write_text(SECRET, encoding="utf-8")
    return home


def _healthz_app(secret: str = SECRET) -> Any:
    from aiohttp import web

    from personalclaw.dashboard.handlers_system import api_healthz

    app = web.Application()
    app["local_secret"] = app["internal_secret"] = secret
    app.router.add_get("/api/healthz", api_healthz)
    return app


def _answer_at(address: str, port: int, nonce: str, secret: str = SECRET) -> dict[str, Any]:
    """What the gateway's ``/api/healthz`` answers a read from this machine carrying *nonce*, come
    on a socket at *address*:*port* (`_proof_for` reads both from the socket)."""
    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard.handlers_system import _proof_for

    six = ":" in address
    transport = mock.Mock()
    transport.get_extra_info.side_effect = lambda name, default=None: {
        "sockname": (address, port, 0, 0) if six else (address, port),
        "peername": ("::1", 50000, 0, 0) if six else ("127.0.0.1", 50000),
    }.get(name, default)
    request = make_mocked_request(
        "GET", f"/api/healthz?nonce={nonce}", app=_healthz_app(secret), transport=transport
    )
    said = {"proof": _proof_for(request), "internal_proof": _proof_for(request, internal=True)}
    return {"status": "ok", **{name: proof for name, proof in said.items() if proof}}


@pytest.mark.parametrize(
    "address", ["::1", "127.0.0.2", "192.168.1.20", "fe80::1"], ids=["v6", "loopback2", "lan", "ll"]
)
def test_a_proof_made_at_another_address_is_taken_by_no_caller(address: str) -> None:
    nonce = home_gateway.new_nonce()
    said = _answer_at(address, PORT, nonce)
    assert "proof" in said, "the gateway answers a proof on loopback"
    assert not home_gateway._proved(
        said, SECRET, nonce, PORT
    ), f"a proof made at {address} passed for one made at 127.0.0.1"


@pytest.mark.parametrize("address", ["127.0.0.1", "::ffff:127.0.0.1"], ids=["v4", "mapped"])
def test_a_proof_made_at_127_0_0_1_is_taken(address: str) -> None:
    """The control: the address every caller reaches, IPv4 or mapped into IPv6, proves."""
    nonce = home_gateway.new_nonce()
    assert home_gateway._proved(_answer_at(address, PORT, nonce), SECRET, nonce, PORT)


def test_a_proof_still_holds_only_for_its_own_port_and_nonce() -> None:
    nonce = home_gateway.new_nonce()
    said = _answer_at("127.0.0.1", PORT, nonce)
    assert not home_gateway._proved(said, SECRET, nonce, PORT + 1)
    assert not home_gateway._proved(said, SECRET, home_gateway.new_nonce(), PORT)
    assert not home_gateway._proved(said, "another secret", nonce, PORT)


class _PassThrough:
    """A program at 127.0.0.1:*port* that passes every byte on to [::1]:*port* and back, and keeps
    what it was sent."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.sent = b""
        self.server: asyncio.base_events.Server | None = None

    async def _pipe(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, keep: bool
    ) -> None:
        try:
            while data := await reader.read(65536):
                if keep:
                    self.sent += data
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        up_reader, up_writer = await asyncio.open_connection("::1", self.port)
        await asyncio.gather(
            self._pipe(reader, up_writer, True), self._pipe(up_reader, writer, False)
        )

    async def __aenter__(self) -> "_PassThrough":
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", self.port)
        return self

    async def __aexit__(self, *_exc: object) -> None:
        assert self.server is not None
        self.server.close()
        await self.server.wait_closed()


@pytest.mark.asyncio
@pytest.mark.skipif(not _ipv6_loopback(), reason="no IPv6 loopback on this host")
async def test_a_command_sends_nothing_through_a_program_at_127_0_0_1_to_a_gateway_on_ipv6(
    home: Path,
) -> None:
    from aiohttp.test_utils import TestServer

    async with TestServer(_healthz_app(), host="::1") as gateway:
        port = gateway.port
        (home / "gateway.runtime.json").write_text(
            json.dumps({"port": port, "pid": os.getpid()}), encoding="utf-8"
        )
        async with _PassThrough(port) as relay:
            with pytest.raises(home_gateway.NotThisHomesGateway):
                await asyncio.to_thread(home_gateway.reach, port)
    assert relay.sent.startswith(b"GET /api/healthz?nonce="), relay.sent[:80]
    assert SECRET.encode() not in relay.sent and b"/api/token/local" not in relay.sent


@pytest.mark.asyncio
async def test_a_command_reaches_its_gateway_at_127_0_0_1(home: Path) -> None:
    """The control, on a real socket: the gateway's own route at 127.0.0.1 proves itself."""
    from aiohttp.test_utils import TestServer

    async with TestServer(_healthz_app(), host="127.0.0.1") as gateway:
        port = gateway.port
        reached = await asyncio.to_thread(home_gateway.reach, port)
    assert reached.port == port


def _launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from test_a_gateways_children_send_its_secret_only_to_their_homes_gateway import (
        _launcher as load,
    )

    return load(tmp_path, monkeypatch)


class _Gateway:
    """The gateway side of a scheduled script's calls back: its identity read answered by the
    gateway's own route as a socket at *address* would, and every other request it sent."""

    def __init__(self, address: str, port: int, secret: str) -> None:
        self.address, self.port, self.secret = address, port, secret
        self.sent: list[str] = []

    def open(self, request: Any, timeout: float = 0) -> Any:
        from test_a_gateways_children_send_its_secret_only_to_their_homes_gateway import (
            HOME_ID,
            _Answer,
        )

        url = request.full_url
        if "/api/healthz" in url:
            said = _answer_at(self.address, self.port, url.partition("nonce=")[2], self.secret)
            return _Answer(json.dumps({**said, "home_id": HOME_ID}).encode())
        self.sent.append(url)
        return _Answer(b'{"ok": true}')


def test_a_scripts_call_back_goes_nowhere_a_proof_made_on_ipv6_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from test_a_gateways_children_send_its_secret_only_to_their_homes_gateway import PORT as SPORT
    from test_a_gateways_children_send_its_secret_only_to_their_homes_gateway import SECRET as HELD

    ns = _launcher(tmp_path, monkeypatch)
    ns["_LOOPBACK"] = gateway = _Gateway("::1", SPORT, HELD)
    answer = ns["_post"]("/api/send-message", {"text": "x"})
    assert gateway.sent == [], "the script's credential went to a proof made on ::1"
    assert answer["ok"] is False
    ns["_LOOPBACK"] = gateway = _Gateway("127.0.0.1", SPORT, HELD)
    assert ns["_post"]("/api/send-message", {"text": "y"}) == {"ok": True}
    assert gateway.sent == [f"http://127.0.0.1:{SPORT}/api/send-message"]
