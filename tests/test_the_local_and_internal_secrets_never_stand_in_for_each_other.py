"""The gateway's two secrets, and neither one standing in for the other.

The gateway writes two files into its home each time it starts (``owner_only``):

* the local secret (``.local_secret``), which signs the owner in from this computer
  (``GET /api/token/local``), signs every browser out (``/api/logout``), and shows the owner is
  here (``owner_presence``); a sandbox never reads it;
* the internal secret (``.internal_secret``), which a tool server an agent CLI runs sends on the
  gateway's internal routes (``X-Internal-Secret``), and which opens nothing else.

Each header is checked against its own file, and a sandbox is shown the internal one alone.
"""

from __future__ import annotations

import stat
import types
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from fakes import answers_as_this_home
from signed_in_gateway import signed_in_gateway

from personalclaw import home_gateway, session_keys
from personalclaw.dashboard import owner_presence, session_store
from personalclaw.owner_only import INTERNAL_SECRET, LOCAL_SECRET

pytestmark = pytest.mark.quick

#: An internal route the tool server an agent CLI runs calls (``server.INTERNAL_ROUTES``).
_INTERNAL_ROUTE = "/api/security-log/reported"

#: The route that replaces the key every sign-in is signed with, and the work the CLI named on it.
_ROTATE = "/api/auth/rotate-key"
_CLI_WORK = session_keys.CLI.key("auth-rotate-key")


def _code(answer: Any) -> str:
    """The error code of a gateway's answer, in either envelope it uses."""
    error = answer.get("error") if isinstance(answer, dict) else None
    if isinstance(error, dict):
        return str(error.get("code") or "")
    return str(error or "")


async def _get(gw: Any, path: str, headers: dict[str, str]) -> tuple[int, Any]:
    async with aiohttp.ClientSession() as http:
        resp = await http.get(gw.url(path), headers=headers)
        return resp.status, await resp.json(content_type=None)


async def _post(gw: Any, path: str, headers: dict[str, str]) -> tuple[int, Any]:
    async with aiohttp.ClientSession() as http:
        resp = await http.post(gw.url(path), headers=headers, json={})
        return resp.status, await resp.json(content_type=None)


# closest: test_the_local_secret_makes_a_scoped_code (test_a_scoped_pairing_signs_in_an_automation_client.py); not extended because that one uses the one local secret, and this one starts a gateway that writes two  # noqa: E501
@pytest.mark.asyncio
async def test_a_start_writes_two_secrets_each_with_a_value_of_its_own(tmp_path, monkeypatch):
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        local, internal = gw.home / LOCAL_SECRET, gw.home / INTERNAL_SECRET
        for path in (local, internal):
            assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
            assert len(path.read_text(encoding="utf-8").strip()) == 32, path
        assert gw.local_secret != gw.internal_secret


# closest: test_a_start_writes_two_secrets_each_with_a_value_of_its_own; not extended because that one draws from the real source, and this one from a source that repeats itself  # noqa: E501
def test_two_draws_never_give_both_secrets_one_value(monkeypatch):
    """Even a source that repeats itself cannot hand both files one value."""
    from personalclaw.dashboard import server as server_mod

    draws = iter([b"\x01" * 16, b"\x01" * 16, b"\x01" * 16, b"\x02" * 16])
    monkeypatch.setattr(server_mod.os, "urandom", lambda n: next(draws))
    local, internal = server_mod._two_secrets()
    assert local != internal
    assert local == (b"\x01" * 16).hex() and internal == (b"\x02" * 16).hex()


# closest: test_a_start_writes_two_secrets_each_with_a_value_of_its_own; not extended because that one reads the files, and this one sends the internal secret where the local one signs in and out  # noqa: E501
@pytest.mark.asyncio
async def test_the_internal_secret_signs_no_one_in_and_no_one_out(tmp_path, monkeypatch):
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        status, _ = await _get(gw, "/api/token/local", {"X-Local-Secret": gw.internal_secret})
        assert status == 403
        status, _ = await _post(gw, "/api/logout", {"X-Local-Secret": gw.internal_secret})
        assert status == 403
        # The local secret still does both: the refusal above is of the value, not the route.
        status, answer = await _get(gw, "/api/token/local", {"X-Local-Secret": gw.local_secret})
        assert status == 200 and answer.get("token"), answer


def _presence_request(expected: str, provided: str) -> Any:
    """A loopback request to a gateway holding the local secret *expected*, carrying *provided*
    as ``X-Local-Secret``, and no sign-in."""
    request: dict[str, Any] = {}
    return types.SimpleNamespace(
        headers={"X-Local-Secret": provided},
        app={"local_secret": expected, "internal_secret": "f" * 32},
        remote="127.0.0.1",
        get=request.get,
    )


# closest: test_a_scoped_session_shows_no_presence_proof (test_a_scoped_pairing_signs_in_an_automation_client.py); not extended because that one is a scoped sign-in, and this one the internal secret with no sign-in  # noqa: E501
def test_every_presence_check_takes_the_local_secret_alone(monkeypatch):
    """The one proof every presence-gated route asks (``owner_presence.presence_proof``, through
    ``require_owner_presence``) holds for the local secret, and not for the internal one. Checked
    here with no sign-in beside it, because a fresh sign-in is a presence proof of its own."""
    monkeypatch.setattr(owner_presence, "_auth_is_off", lambda request: False)
    monkeypatch.setattr(owner_presence, "_device_scope", lambda request: ())
    monkeypatch.setattr(owner_presence, "_session_record", lambda request: None)
    local = "a" * 32
    assert owner_presence._local_secret_presented(_presence_request(local, local))
    assert not owner_presence._local_secret_presented(_presence_request(local, "f" * 32))
    assert owner_presence.presence_proof(_presence_request(local, "f" * 32)) == ""


# closest: test_the_internal_secret_signs_no_one_in_and_no_one_out; not extended because that one sends the internal secret to the local routes, and this one the local secret to an internal route  # noqa: E501
@pytest.mark.asyncio
async def test_the_local_secret_opens_no_internal_route(tmp_path, monkeypatch):
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        status, answer = await _post(
            gw, _INTERNAL_ROUTE, {"X-Internal-Secret": gw.local_secret, "X-Session-Key": "w"}
        )
        assert status == 403 and _code(answer) == "internal_secret_invalid", answer
        # The internal secret is taken there: whatever the route then says of the body, it is not
        # that the credential is wrong.
        status, answer = await _post(
            gw, _INTERNAL_ROUTE, {"X-Internal-Secret": gw.internal_secret, "X-Session-Key": "w"}
        )
        assert _code(answer) != "internal_secret_invalid", (status, answer)


# closest: test_the_internal_secret_signs_no_one_in_and_no_one_out; not extended because this planted red writes one value to both files, which that one refuses  # noqa: E501
@pytest.mark.asyncio
async def test_planted_red_one_value_in_both_files_signs_the_internal_reader_in(
    tmp_path, monkeypatch
):
    """🔴 The checks above have teeth: a gateway that writes one value to both files (main's
    one file, in effect) signs in whoever holds the internal one."""
    from personalclaw.dashboard import server as server_mod

    monkeypatch.setattr(server_mod, "_two_secrets", lambda: ("c" * 32, "c" * 32))
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        status, _ = await _get(gw, "/api/token/local", {"X-Local-Secret": gw.internal_secret})
        assert status == 200


# closest: test_the_internal_secret_signs_no_one_in_and_no_one_out; not extended because that one sends the internal secret to the routes that sign in and out, and this one to the route that replaces the sign-in key  # noqa: E501
@pytest.mark.asyncio
async def test_the_internal_secret_replaces_no_sign_in_key(tmp_path, monkeypatch):
    """The internal secret is refused on ``POST /api/auth/rotate-key``, and the owner's sign-in
    still replaces the key."""
    # The process keeps the key it loaded: with None this gateway makes its own home's.
    monkeypatch.setattr("personalclaw.dashboard.token_auth._SECRET", None)
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        await gw.owner_token()
        key = gw.home / session_store.KEY_FILE
        before = key.read_bytes()
        status, answer = await gw.as_work_of(_CLI_WORK, "POST", _ROTATE, json={"confirm": True})
        assert status == 403 and _code(answer) == "internal_route_refused", (status, answer)
        assert key.read_bytes() == before
        status, answer = await gw.as_owner("POST", _ROTATE, json={"confirm": True})
        assert status == 200 and answer.get("ok"), (status, answer)
        assert key.read_bytes() != before


# closest: test_the_internal_secret_replaces_no_sign_in_key; not extended because this planted red puts the route back on the mixed internal list, which that one holds it off  # noqa: E501
@pytest.mark.asyncio
async def test_planted_red_on_the_mixed_list_the_internal_secret_replaces_the_key(
    tmp_path, monkeypatch
):
    """🔴 The check above has teeth: with ``POST /api/auth/rotate-key`` back on the mixed internal
    list, the internal credential replaces the key."""
    from personalclaw.dashboard import server as server_mod

    mixed = server_mod.MIXED_INTERNAL_ROUTES | {f"POST {_ROTATE}"}
    monkeypatch.setattr(server_mod, "MIXED_INTERNAL_ROUTES", mixed)
    # The process keeps the key it loaded: with None this gateway makes its own home's.
    monkeypatch.setattr("personalclaw.dashboard.token_auth._SECRET", None)
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        await gw.owner_token()
        key = gw.home / session_store.KEY_FILE
        before = key.read_bytes()
        status, answer = await gw.as_work_of(_CLI_WORK, "POST", _ROTATE, json={"confirm": True})
        assert status == 200 and answer.get("ok"), (status, answer)
        assert key.read_bytes() != before


#: The routes that hand back or change what PersonalClaw keeps for itself, none of which the
#: internal credential opens (``server.INTERNAL_ROUTES``, ``server.MIXED_INTERNAL_ROUTES``).
_HELD_ROUTES = {
    "the security log's rows": ("GET", "/api/security/audit"),
    "the security log's chain check": ("GET", "/api/security/audit/verify"),
    "a fresh security log": ("POST", "/api/sel/rotate"),
    "the gateway's text log": ("GET", "/api/logs"),
    "the snapshots": ("GET", "/api/durability/archive"),
    "the export": ("POST", "/api/durability/export"),
    "the vault": ("GET", "/api/secrets"),
    "where the secrets are kept": ("GET", "/api/security/credentials"),
    "the signed-in devices": ("GET", "/api/devices"),
    "the integration tokens": ("GET", "/api/devices/integrations"),
}


# closest: test_the_internal_secret_replaces_no_sign_in_key; not extended because that one is the route that signs everyone out, and this one each route to what PersonalClaw keeps for itself  # noqa: E501
@pytest.mark.asyncio
@pytest.mark.parametrize("held", list(_HELD_ROUTES))
async def test_the_internal_secret_opens_no_route_to_what_personalclaw_keeps(
    tmp_path, monkeypatch, held
):
    """The internal credential is refused on each route that hands back or changes what
    PersonalClaw keeps for itself, even naming the owner's own pages."""
    method, path = _HELD_ROUTES[held]
    body = {"json": {}} if method == "POST" else {}
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        status, answer = await gw.as_work_of(session_keys.DASHBOARD_UI, method, path, **body)
    assert status == 403 and _code(answer) == "internal_route_refused", (held, status, answer)


# closest: test_the_internal_secret_opens_no_route_to_what_personalclaw_keeps; not extended because this planted red puts the security log's read on the mixed internal list, which that one holds it off  # noqa: E501
@pytest.mark.asyncio
async def test_planted_red_on_the_mixed_list_the_internal_secret_reaches_the_security_log(
    tmp_path, monkeypatch
):
    """🔴 The check above has teeth: with the security log's read on the mixed internal list, the
    internal credential is let through to it, and is answered the page of rows the owner gets."""
    from personalclaw.dashboard import server as server_mod

    method, path = _HELD_ROUTES["the security log's rows"]
    mixed = server_mod.MIXED_INTERNAL_ROUTES | {f"{method} {path}"}
    monkeypatch.setattr(server_mod, "MIXED_INTERNAL_ROUTES", mixed)
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        status, answer = await gw.as_work_of(session_keys.DASHBOARD_UI, method, path)
    assert status == 200 and isinstance(answer.get("events"), list), (status, answer)


# closest: test_an_agent_teaches_no_approve_rule (test_only_the_owner_answers_an_approval.py); not extended because that one calls the handler with a stand-in secret, and this one a started gateway with the secret it wrote  # noqa: E501
@pytest.mark.asyncio
async def test_the_internal_secret_answers_no_approval_even_naming_the_owners_pages(
    tmp_path, monkeypatch
):
    """The internal credential is refused a tool call's approval, which is not an internal
    route, and an approve rule on the approval-rule route, which is, even naming the owner's own
    pages."""
    async with signed_in_gateway(tmp_path, monkeypatch) as gw:
        approval = await gw.as_work_of(
            session_keys.DASHBOARD_UI, "POST", "/api/approvals/a-pending-call/approve", json={}
        )
        rule = await gw.as_work_of(
            session_keys.DASHBOARD_UI,
            "POST",
            "/api/memory/approval-rules",
            json={"pattern": "send:to:anyone", "verdict": "approve"},
        )
    assert approval[0] == 403 and _code(approval[1]) == "internal_route_refused", approval
    assert rule[0] == 403 and _code(rule[1]) == "approval_owner_only", rule


# ── a command, and a child of the gateway, holding one secret or the other ──


def _home_with(tmp_path: Path, monkeypatch, *, local: str, internal: str) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    (home / LOCAL_SECRET).write_text(local, encoding="utf-8")
    (home / INTERNAL_SECRET).write_text(internal, encoding="utf-8")
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    return home


# closest: test_logout_with_no_gateway_puts_nothing_on_stdout (test_a_cli_refusal_prints_on_stderr.py); not extended because that one has no gateway, and this one a home whose local secret reads as nothing  # noqa: E501
def test_a_sign_in_from_inside_a_sandbox_says_why_it_cannot(tmp_path, monkeypatch):
    """Inside a sandbox the local secret reads as nothing (Linux shows an empty file over it,
    macOS refuses the read) while the internal one reads: a command that signs the owner in or
    out says, in one sentence, that it must run outside the sandbox."""
    home = _home_with(tmp_path, monkeypatch, local="", internal="b" * 32)
    gateway = home_gateway.HomeGateway(home=home, port=10000, pid=0)
    with pytest.raises(home_gateway.GatewayError) as refused:
        gateway.sign_in("30m")
    words = str(refused.value)
    assert "sandbox" in words and "your own terminal" in words
    assert words.count(". ") == 0 and words.endswith("."), words


# closest: test_a_sign_in_from_inside_a_sandbox_says_why_it_cannot; not extended because that one has the local secret empty, and this one reads each secret by its header  # noqa: E501
def test_a_command_reads_only_the_secret_its_header_names(tmp_path, monkeypatch):
    home = _home_with(tmp_path, monkeypatch, local="a" * 32, internal="b" * 32)
    gateway = home_gateway.HomeGateway(home=home, port=10000, pid=0)
    assert gateway._secret("X-Local-Secret") == "a" * 32
    assert gateway._secret("X-Internal-Secret") == "b" * 32


# closest: test_a_command_reads_only_the_secret_its_header_names; not extended because that one reads the files, and this one checks the proof a gateway answers with  # noqa: E501
@pytest.mark.parametrize("local_readable", [True, False])
def test_a_child_sends_the_internal_secret_only_to_a_gateway_that_proves_it(
    tmp_path, monkeypatch, local_readable
):
    """A child that reads only the internal secret (in its sandbox) asks for the proof of that
    one; a gateway that proves the local secret alone, or proves the internal one in the local
    secret's context, is not taken for this home's."""
    _home_with(tmp_path, monkeypatch, local="a" * 32 if local_readable else "", internal="b" * 32)

    monkeypatch.setattr(home_gateway, "_healthz", answers_as_this_home("a" * 32, "b" * 32))
    assert home_gateway.child_base(10771) == "http://127.0.0.1:10771"

    monkeypatch.setattr(home_gateway, "_healthz", answers_as_this_home("a" * 32))
    with pytest.raises(home_gateway.NotThisHomesGateway):
        home_gateway.child_base(10771)

    def wrong_context(port: int, *, attempts: int = 1, nonce: str = "") -> dict[str, Any]:
        said = answers_as_this_home("a" * 32)(port, attempts=attempts, nonce=nonce)
        said["internal_proof"] = home_gateway.gateway_proof(
            "b" * 32, nonce, port, address="127.0.0.1"
        )
        return said

    monkeypatch.setattr(home_gateway, "_healthz", wrong_context)
    with pytest.raises(home_gateway.NotThisHomesGateway):
        home_gateway.child_base(10771)
