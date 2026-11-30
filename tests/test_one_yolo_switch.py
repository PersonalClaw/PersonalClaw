"""YOLO has one switch: on for a day, or until you turn it off, and your off ends both.

The chat's YOLO lasted a day, in memory; Settings' wrote ``agent.yolo``, which lasts across every
restart. Turning it off in the chat left ``agent.yolo`` in the file, so the next start turned YOLO
back on. Now your own off on the chat's control ends the live state first, whatever follows, and
takes ``agent.yolo`` out of your settings through the config transaction Settings writes with,
under the posture lock. If that removal fails you are told, and the security log says so. Turning
it on for a day while it is on until you turn it off is a tightening: the key goes and the day
starts. Nothing else touches your choice: a new chat's first mode, an incident, a time running out
and an app's ``disable_yolo`` end only the live state.
"""

from __future__ import annotations

import json
import time
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from personalclaw import trust_mode
from personalclaw.config.loader import AppConfig
from personalclaw.dashboard import yolo_switch

DAY = trust_mode.YOLO_DASHBOARD_TTL_SECS


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
    trust_mode.disable_yolo()
    yield tmp_path
    trust_mode.disable_yolo()


def _settings(home, **agent) -> None:
    (home / "config.json").write_text(json.dumps({"agent": agent}), encoding="utf-8")


def _stored(home) -> dict:
    return json.loads((home / "config.json").read_text(encoding="utf-8")).get("agent", {})


def _lasting_on(home) -> None:
    """As she left it: `agent.yolo` in her settings, turned on at start."""
    _settings(home, yolo=True)
    trust_mode.enable_yolo(from_config=True)


def _restart() -> None:
    """What the next start does: turn YOLO on when her settings say so (`dashboard/server.py`)."""
    trust_mode.disable_yolo()
    if AppConfig.load().agent.yolo:
        trust_mode.enable_yolo(from_config=True)


def _pick() -> int:
    return int(time.time() * 1000)


async def _mode(home, tmp_path, mode: str, *, picked: bool = True):
    state = _make_state(tmp_path)
    state.get_or_create_session("s1")
    body = {"mode": mode, "session": "s1", **({"pick": _pick()} if picked else {})}
    async with TestClient(TestServer(_make_app(state))) as client:
        r = await client.post("/api/chat/mode", json=body)
        return r.status, await r.json()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["normal", "trust", "trust_reads"])
async def test_her_off_on_the_chat_s_control_takes_yolo_out_of_her_settings(home, tmp_path, mode):
    """🔴 On main the off ended YOLO in memory only, and the next start turned it back on."""
    _lasting_on(home)
    status, answer = await _mode(home, tmp_path, mode)
    assert status == 200, answer
    assert not trust_mode.is_yolo_active()
    assert "yolo" not in _stored(home)
    assert answer["yolo_lasting"] is False and "config_error" not in answer
    _restart()
    assert not trust_mode.is_yolo_active(), "a restart brought YOLO back"


@pytest.mark.asyncio
async def test_a_new_chat_s_first_mode_leaves_her_lasting_yolo_alone(home, tmp_path):
    """A mode the composer sets as it makes a chat is no pick of hers: only the live state ends,
    as before, and her `agent.yolo` stays."""
    _lasting_on(home)
    status, _ = await _mode(home, tmp_path, "trust", picked=False)
    assert status == 200
    assert _stored(home).get("yolo") is True


@pytest.mark.asyncio
async def test_on_for_a_day_while_it_lasts_takes_the_key_out_and_starts_the_day(home, tmp_path):
    """🔴 On main a day's turn-on while it lasted was a no-op ("cannot downgrade")."""
    _lasting_on(home)
    status, answer = await _mode(home, tmp_path, "yolo")
    assert status == 200, answer
    assert "yolo" not in _stored(home)
    assert trust_mode.is_yolo_active() and not trust_mode.yolo_from_config()
    remaining = trust_mode.yolo_remaining_secs()
    assert remaining is not None and DAY - 60 < remaining <= DAY
    assert answer["yolo_lasting"] is False


@pytest.mark.asyncio
async def test_on_for_a_day_names_its_length_in_the_security_log(home, tmp_path):
    rows: list[dict] = []
    with patch(
        "personalclaw.dashboard.chat_handlers.sel",
        return_value=type("L", (), {"log_api_access": lambda self, **row: rows.append(row)})(),
    ):
        status, _ = await _mode(home, tmp_path, "yolo")
    assert status == 200
    (on,) = [r for r in rows if r["operation"] == "mode_change:yolo"]
    assert on["caller"] == "dashboard:mode" and on["resources"].startswith("length=day;")


@pytest.mark.asyncio
async def test_a_removal_that_fails_says_so_and_yolo_is_off_now(home, tmp_path, monkeypatch):
    _lasting_on(home)
    rows: list[dict] = []

    async def _broken(_mutator, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr("personalclaw.config.transactions.mutate_config_async", _broken)
    with patch(
        "personalclaw.sel.sel",
        return_value=type("L", (), {"log_api_access": lambda self, **row: rows.append(row)})(),
    ):
        status, answer = await _mode(home, tmp_path, "normal")
    assert status == 200
    assert not trust_mode.is_yolo_active(), "a failed removal kept YOLO on"
    assert answer["config_error"] == yolo_switch.REMOVAL_FAILED
    assert [r["outcome"] for r in rows if r["operation"] == "mode_change:yolo_config"] == ["error"]


@pytest.mark.asyncio
async def test_a_day_that_could_not_start_is_logged_as_an_error(home, tmp_path, monkeypatch):
    """The security log never records an on that did not happen."""
    _lasting_on(home)
    rows: list[dict] = []

    async def _broken(_mutator, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr("personalclaw.config.transactions.mutate_config_async", _broken)
    with patch(
        "personalclaw.dashboard.chat_handlers.sel",
        return_value=type("L", (), {"log_api_access": lambda self, **row: rows.append(row)})(),
    ):
        status, answer = await _mode(home, tmp_path, "yolo")
    assert status == 200 and answer["config_error"] == yolo_switch.REMOVAL_FAILED
    (on,) = [r for r in rows if r["operation"] == "mode_change:yolo"]
    assert on["outcome"] == "error"
    assert trust_mode.yolo_from_config(), "YOLO stays as it was"


@pytest.mark.asyncio
async def test_settings_off_ends_yolo_even_when_its_write_fails(home, monkeypatch):
    from aiohttp import web

    from personalclaw.dashboard.handlers import api_personalclaw_config_patch, core

    _lasting_on(home)

    async def _broken(_mutator, **_kw):
        raise OSError("disk full")

    monkeypatch.setattr(core, "mutate_config_async", _broken)
    app = web.Application()
    app["state"] = _make_state(home)
    app.router.add_patch("/api/config/personalclaw", api_personalclaw_config_patch)
    async with TestClient(TestServer(app)) as client:
        r = await client.patch(
            "/api/config/personalclaw", json={"path": "agent.yolo", "value": False}
        )
    assert r.status == 500
    assert not trust_mode.is_yolo_active(), "a config that could not be written kept YOLO on"


@pytest.mark.asyncio
async def test_until_you_turn_it_off_needs_her_consent_and_writes_nothing_without_it(home):
    from aiohttp import web

    from personalclaw.dashboard.handlers import api_personalclaw_config_patch

    _settings(home)
    app = web.Application()
    app["state"] = _make_state(home)
    app.router.add_patch("/api/config/personalclaw", api_personalclaw_config_patch)
    async with TestClient(TestServer(app)) as client:
        r = await client.patch(
            "/api/config/personalclaw", json={"path": "agent.yolo", "value": True}
        )
        assert r.status == 400 and (await r.json())["error"]["code"] == "confirmation_required"
    assert "yolo" not in _stored(home)
    assert not trust_mode.is_yolo_active()


def test_the_lasting_state_is_read_from_her_settings(home):
    """No in-process caller makes "until you turn it off" true without `agent.yolo` in the
    config, an app's `enable_yolo(from_config=True)` included."""
    _settings(home)
    trust_mode.enable_yolo(from_config=True)
    assert not trust_mode.is_yolo_active()
    assert not yolo_switch.lasting()


def test_an_app_s_disable_yolo_leaves_her_setting_alone(home):
    """`trust_mode.disable` never writes the config: an app's `disable_yolo` (the SDK's
    `trust_mode`), a time running out and a restart end the live state only."""
    from personalclaw.sdk import channel

    _lasting_on(home)
    channel.trust_mode.disable_yolo()
    assert not trust_mode.is_yolo_active()
    assert _stored(home).get("yolo") is True


def test_an_incident_leaves_her_setting_alone(home):
    from personalclaw.guardrails import incident

    _lasting_on(home)
    incident.activate("test", by="owner")
    try:
        assert _stored(home).get("yolo") is True
    finally:
        incident.resume(by="owner")


def test_the_first_start_with_yolo_lasting_leaves_one_note(home):
    """Information only: it turns nothing on or off, and a second start leaves no second note."""
    from types import SimpleNamespace

    from personalclaw.dashboard import server

    notes: list[tuple] = []
    state = SimpleNamespace(
        enable_yolo=lambda **kw: trust_mode.enable_yolo(**kw),
        notify=lambda *a, **kw: notes.append(a),
    )
    _settings(home, yolo=True)
    server._apply_startup_yolo(state, AppConfig.load())
    trust_mode.disable_yolo()
    server._apply_startup_yolo(state, AppConfig.load())
    assert notes == [("info", *server.LASTING_YOLO_NOTE)]
    assert trust_mode.yolo_from_config()


def test_a_start_without_yolo_leaves_no_note(home):
    from types import SimpleNamespace

    from personalclaw.dashboard import server

    notes: list[tuple] = []
    state = SimpleNamespace(enable_yolo=lambda **kw: None, notify=lambda *a, **kw: notes.append(a))
    _settings(home)
    server._apply_startup_yolo(state, AppConfig.load())
    assert notes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("lasting", [True, False])
async def test_the_status_says_whether_yolo_lasts_until_she_turns_it_off(home, tmp_path, lasting):
    """What the chip and Settings read: on until turned off from Settings, or a timed day."""
    from chat_test_helpers import _api_app

    from personalclaw.dashboard.handlers import api_status

    if lasting:
        _lasting_on(home)
    else:
        _settings(home)
        trust_mode.enable_yolo()
    app = _api_app(_make_state(tmp_path))
    app.router.add_get("/api/status", api_status)
    async with TestClient(TestServer(app)) as client:
        status = await (await client.get("/api/status")).json()
    assert status["yolo"] is True and status["yolo_lasting"] is lasting
    assert (status["yolo_expires_in"] is None) is lasting


def test_no_request_can_turn_the_note_off(home):
    """The marker is the gateway's alone: the onboarding PATCH refuses it as an unknown field."""
    from personalclaw import onboarding

    with pytest.raises(ValueError, match="Unknown field"):
        onboarding.merge_onboarding_state({"yolo_lasting_noted": True})
    assert onboarding.load_onboarding_state()["yolo_lasting_noted"] is False
