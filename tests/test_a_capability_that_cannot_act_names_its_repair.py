"""A capability that is on but cannot act names its repair, and only a failure is retried (#3843).

Each of ``failed``, ``unavailable``, ``needs_setup`` and ``blocked`` carries a repair: the
sentence that says what to do and the one action that does it (Retry, Check again, Open
settings, Switch on <the capability it needs>), on ``/api/apps``, the switch routes' answers and
the Doctor, all from the one reading (``capability_status``). A blocked capability's repair is
the repair of what it waits on, followed to the first capability that is not itself waiting. A
running or switched-off capability names none. ``…/retry`` builds a failed capability again, and
a failed connection through what needs it; it refuses one that has not failed, so it never
switches anything on, and only the owner may call it. (``paused``, #3865's Pause and spending
cap, joins these when it lands.)
"""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_each_capability_has_its_own_switch import (  # noqa: F401 - the fixture
    APP,
    _gateway,
    _install,
    _provider,
    _row,
    built,
)

from personalclaw.apps import capability_switches
from personalclaw.apps.capability_switches import Repair, status_of
from personalclaw.providers import registry as registry_module

pytestmark = pytest.mark.security

SOCKET = _provider("connection", "socket", "Keep the mail connection open")
INBOX = _provider("inbox", "inbox", "Mail in your Inbox")
SEARCH = _provider("search", "search", "Search your mail", needs=["inbox"])
SYNC = _provider("sync", "sync", "Keep folders in step", startsOn=False)

RETRY = Repair("Retry it once what stopped it is fixed.", "retry", "Retry", "inbox")


@pytest.fixture
def wired(built):  # noqa: F811
    registry_module.get_provider_registry().register_type_handler(  # type: ignore[arg-type]
        "connection", built
    )
    return built


def _repair(capability: str) -> Repair | None:
    return status_of(APP, capability).repair


def test_a_failed_capability_names_retry_and_the_running_and_the_off_name_none(
    tmp_path, built  # noqa: F811
) -> None:
    built.fail["inbox"] = "the token was refused"
    _install(tmp_path, [INBOX, _provider("search", "search", "Search your mail"), SYNC])
    assert status_of(APP, "inbox").state == "failed"
    assert _repair("inbox") == RETRY
    assert _repair("search") is None, "running: nothing to repair"
    assert _repair("sync") is None, "switched off: the switch is the way back"


def test_an_unavailable_capability_names_check_again(
    tmp_path, built, monkeypatch  # noqa: F811
) -> None:
    _install(tmp_path, [INBOX, SYNC])
    monkeypatch.setattr(
        capability_switches,
        "_unavailable",
        lambda rec: "Ollama is not installed." if rec.capability == "inbox" else "",
    )
    status = status_of(APP, "inbox")
    assert (status.state, status.reason) == ("unavailable", "Ollama is not installed.")
    assert status.repair == Repair(
        "Install what it needs on this machine, then check again.",
        "recheck",
        "Check again",
        "inbox",
    )


def _not_running(capability: str, **state: Any) -> None:
    reg = registry_module.get_provider_registry()
    reg.disable(APP, capability)
    rec = reg.get(APP, capability)
    assert rec is not None
    for field, value in state.items():
        setattr(rec, field, value)


def test_a_capability_waiting_on_its_settings_names_open_settings(
    tmp_path, built  # noqa: F811
) -> None:
    _install(tmp_path, [INBOX, SYNC])
    _not_running("inbox", needs_setup=True, error="Fill in the account's server.")
    assert status_of(APP, "inbox").state == "needs_setup"
    assert _repair("inbox") == Repair("Fill in its settings.", "settings", "Open settings", "inbox")


def test_a_capability_blocked_on_one_switched_off_names_switching_that_one_on(
    tmp_path, built  # noqa: F811
) -> None:
    _install(tmp_path, [_provider("inbox", "inbox", "Mail in your Inbox", startsOn=False), SEARCH])
    assert status_of(APP, "search").state == "blocked"
    assert _repair("search") == Repair(
        "Switch on Mail in your Inbox.", "switch_on", "Switch on Mail in your Inbox", "inbox"
    ), "the capability it needs, never the one waiting"


def test_a_capability_blocked_on_one_that_failed_names_retrying_that_one(
    tmp_path, built  # noqa: F811
) -> None:
    built.fail["inbox"] = "the token was refused"
    _install(tmp_path, [INBOX, SEARCH])
    assert _repair("search") == Repair(
        "Retry Mail in your Inbox once what stopped it is fixed.",
        "retry",
        "Retry Mail in your Inbox",
        "inbox",
    )


def test_a_blocked_repair_is_followed_to_the_first_capability_not_waiting(
    tmp_path, built  # noqa: F811
) -> None:
    tidy = _provider("sync", "sync", "Keep folders in step", needs=["search"])
    _install(
        tmp_path, [_provider("inbox", "inbox", "Mail in your Inbox", startsOn=False), SEARCH, tidy]
    )
    assert status_of(APP, "sync").state == "blocked"
    assert (
        _repair("sync")
        == _repair("search")
        == Repair(
            "Switch on Mail in your Inbox.", "switch_on", "Switch on Mail in your Inbox", "inbox"
        )
    )


def test_a_failed_connection_is_retried_through_what_needs_it(tmp_path, wired) -> None:
    wired.fail["socket"] = "the mail server refused the password"
    _install(
        tmp_path, [SOCKET, _provider("inbox", "inbox", "Mail in your Inbox", needs=["socket"])]
    )
    retry_socket = Repair(
        "Retry Keep the mail connection open once what stopped it is fixed.",
        "retry",
        "Retry Keep the mail connection open",
        "socket",
    )
    assert _repair("inbox") == retry_socket
    assert _repair("socket") == Repair(
        "Retry it once what stopped it is fixed.", "retry", "Retry", "socket"
    )


async def _post(client: TestClient, capability: str, verb: str) -> tuple[int, dict[str, Any]]:
    resp = await client.post(f"/api/apps/{APP}/capabilities/{capability}/{verb}")
    return resp.status, await resp.json()


@pytest.mark.asyncio
async def test_retry_builds_a_failed_capability_again(tmp_path, built) -> None:  # noqa: F811
    built.fail["inbox"] = "the token was refused"
    _install(tmp_path, [INBOX, SEARCH])
    del built.fail["inbox"]
    built.log.clear()
    async with TestClient(TestServer(_gateway())) as client:
        status, body = await _post(client, "inbox", "retry")
    assert status == 200, body
    assert (body["status"], body["repair"]) == ("running", None)
    assert built.log == [f"+{APP}/inbox", f"+{APP}/search"], "it, then what waited on it"


@pytest.mark.asyncio
async def test_retry_refuses_what_has_not_failed_and_switches_nothing_on(
    tmp_path, built  # noqa: F811
) -> None:
    _install(tmp_path, [_provider("inbox", "inbox", "Mail in your Inbox", startsOn=False), SEARCH])
    built.log.clear()
    async with TestClient(TestServer(_gateway())) as client:
        for capability in ("inbox", "search"):  # off, and blocked on it
            status, body = await _post(client, capability, "retry")
            assert status == 409, body
            assert body["error"].startswith("Only a capability that failed is retried"), body
        status, body = await _post(client, "nope", "retry")
        assert status == 404, body
    assert built.log == [], "a retry switches nothing on"
    assert status_of(APP, "inbox").state == "off"


@pytest.mark.asyncio
async def test_retry_of_a_failed_connection_starts_it_for_what_needs_it(tmp_path, wired) -> None:
    wired.fail["socket"] = "the mail server refused the password"
    _install(
        tmp_path, [SOCKET, _provider("inbox", "inbox", "Mail in your Inbox", needs=["socket"])]
    )
    del wired.fail["socket"]
    wired.log.clear()
    async with TestClient(TestServer(_gateway())) as client:
        status, body = await _post(client, "socket", "retry")
    assert status == 200, body
    assert wired.log == [f"+{APP}/socket", f"+{APP}/inbox"]
    assert status_of(APP, "inbox").state == "running"


def test_retry_is_the_owners_alone() -> None:
    from personalclaw.apps.permissions import ROUTE_AUTHZ, OwnerOnly

    rule = ROUTE_AUTHZ["POST /api/apps/{name}/capabilities/{capability}/retry"]
    assert isinstance(rule, OwnerOnly)


@pytest.mark.asyncio
async def test_every_surface_carries_the_one_repair(tmp_path, built) -> None:  # noqa: F811
    built.fail["inbox"] = "the token was refused"
    _install(tmp_path, [INBOX, SEARCH])
    want = RETRY.to_wire()
    async with TestClient(TestServer(_gateway())) as client:
        row = _row(await (await client.get("/api/apps")).json())
        caps = {c["id"]: c for c in row["capabilities"]}
        assert caps["inbox"]["repair"] == want
        assert caps["search"]["repair"]["action"]["capability"] == "inbox"
        status, body = await _post(client, "inbox", "on")
        assert status == 200 and body["repair"] == want, body
    from personalclaw.resilience import app_probes, doctor

    probe = await app_probes.probe_app_capabilities(doctor.DoctorContext(home=tmp_path))
    doctor = {c["id"]: c for c in probe.evidence["apps"][APP]["capabilities"]}
    assert doctor["inbox"]["repair"] == want


def test_a_connection_not_running_is_retried_even_with_no_failure_left(tmp_path, wired) -> None:
    """A connection has no switch, so what waits on one that is not running is never told to
    switch it on: it is retried through what needs it."""
    wired.fail["socket"] = "the mail server refused the password"
    _install(
        tmp_path, [SOCKET, _provider("inbox", "inbox", "Mail in your Inbox", needs=["socket"])]
    )
    rec = registry_module.get_provider_registry().get(APP, "socket")
    assert rec is not None
    rec.error = ""
    repair = _repair("inbox")
    assert repair is not None and (repair.kind, repair.capability) == ("retry", "socket")


@pytest.mark.asyncio
async def test_retry_of_a_connection_nothing_switched_on_needs_is_refused(tmp_path, wired) -> None:
    wired.fail["socket"] = "the mail server refused the password"
    _install(
        tmp_path, [SOCKET, _provider("inbox", "inbox", "Mail in your Inbox", needs=["socket"])]
    )
    del wired.fail["socket"]
    async with TestClient(TestServer(_gateway())) as client:
        assert (await _post(client, "inbox", "off"))[0] == 200
        wired.log.clear()
        status, body = await _post(client, "socket", "retry")
    assert status == 409, body
    assert body["error"].startswith("Nothing switched on needs it"), body
    assert wired.log == [], "it does not start for nothing"
