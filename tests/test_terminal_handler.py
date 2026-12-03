"""Tests for the built-in CLI terminal panel handlers."""

import asyncio
import json
import os
import re
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw import tmux_substrate
from personalclaw.dashboard.handlers import terminal

pytestmark = pytest.mark.deep


@pytest.fixture(autouse=True)
def _clear_enabled_cache(monkeypatch):
    """Enable terminal and reset cache between tests."""
    terminal._enabled_cache[0] = True
    terminal._enabled_cache[1] = time.monotonic()
    yield
    terminal._enabled_cache[0] = False
    terminal._enabled_cache[1] = 0.0


# ── Helpers ──


def _make_request(user="testuser", session_id="abc123", registry=None, cfg=None):
    """Build a mock aiohttp request with state and match_info."""
    state = MagicMock()
    state._terminal_sessions = registry if registry is not None else {}
    app = {"state": state}
    request = MagicMock()
    request.app = app
    request.get = lambda k, default=None: user if k == "user" else default
    request.match_info = MagicMock()
    request.match_info.get = lambda k, default="": session_id if k == "session_id" else default
    request.remote = "127.0.0.1"

    # An awaitable `json()`, because the create handler reads through
    # `request_validation.json_object_body`, which awaits it unconditionally. A bare
    # `MagicMock` attribute is not awaitable and raised `TypeError` inside the reader; that
    # went unnoticed only while the handler wrapped its read in `except Exception: pass`,
    # so this double was resting on the very swallow #2923 is about. `{}` is what the shared
    # reader returns for a request carrying no body, which is what these cases send.
    async def _json():
        return {}

    request.json = _json
    return request


def _make_session(session_id="s1", alive=True, ws=None, disconnect=None, master_fd=-1):
    """Build a mock _TerminalSession.

    `master_fd` defaults to **-1**, not a made-up number. `_kill_session` does
    `os.close(sess.master_fd)` for any fd >= 0, and a hardcoded `99` is not this test's fd — it is
    whatever the process happens to have there. Measured: in a bare interpreter fd 99 is
    closed, so the delete path raised `OSError: Bad file descriptor`; under xdist with aiohttp,
    coverage and a live `TestServer` a process can easily hold fd 99, and then this test CLOSES
    SOMEONE ELSE'S SOCKET. That is the mechanism behind
    `test_rest_create_list_delete` swinging between 0.25s and ~11s and intermittently erroring in
    teardown — a symptom that looked environmental and was not.

    `-1` is the value `_kill_session` already treats as "no fd to close" (it is what the function
    itself writes back after closing), so the guard is exercised rather than bypassed. A test that
    genuinely needs a closable fd passes one it OWNS — see `_owned_fd`.
    """
    proc = MagicMock()
    proc.returncode = None if alive else 0
    proc.pid = 12345
    proc.wait = AsyncMock()
    sess = terminal._TerminalSession(
        session_id=session_id,
        master_fd=master_fd,
        proc=proc,
        ws=ws,
    )
    sess.last_ws_disconnect = disconnect
    sess.reader_task = None
    return sess


def _owned_fd() -> int:
    """A real fd this test owns, safe for `_kill_session` to close.

    One end of a pipe: closing it affects nothing but this pipe. The other end is deliberately left
    to the garbage collector — leaking one fd per test that asks for this is cheaper than a fixture
    that has to know whether the code under test already closed it.
    """
    read_fd, _write_fd = os.pipe()
    return read_fd


# ── _get_config ──


class TestGetConfig:
    def test_returns_terminal_config(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(
            json.dumps({"dashboard": {"terminal": {"max_sessions": 5, "shell": "/bin/zsh"}}})
        )
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        req = _make_request()
        result = terminal._get_config(req)
        assert result == {"max_sessions": 5, "shell": "/bin/zsh"}

    def test_returns_empty_on_missing_file(self, tmp_path, monkeypatch):
        from pathlib import Path

        monkeypatch.setattr(terminal, "config_path", lambda: Path("/nonexistent/config.json"))
        req = _make_request()
        result = terminal._get_config(req)
        assert result == {}

    def test_returns_empty_on_invalid_json(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text("not json")
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        req = _make_request()
        result = terminal._get_config(req)
        assert result == {}

    def test_returns_empty_when_no_terminal_key(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"dashboard": {}}))
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        req = _make_request()
        result = terminal._get_config(req)
        assert result == {}


# ── _kill_session ──


class TestKillSession:
    @pytest.mark.asyncio
    async def test_cancels_reader_task(self):
        task = AsyncMock()
        task.cancel = MagicMock()
        sess = _make_session()
        sess.reader_task = task
        with patch("os.close"), patch("os.killpg"):
            await terminal._kill_session(sess)
        task.cancel.assert_called_once()

    @pytest.mark.asyncio
    async def test_closes_master_fd(self):
        sess = _make_session()
        sess.master_fd = 42
        with patch("os.close") as mock_close, patch("os.killpg"):
            await terminal._kill_session(sess)
        mock_close.assert_called_with(42)
        assert sess.master_fd == -1

    @pytest.mark.asyncio
    async def test_skips_close_when_fd_negative(self):
        sess = _make_session()
        sess.master_fd = -1
        with patch("os.close") as mock_close, patch("os.killpg"):
            await terminal._kill_session(sess)
        mock_close.assert_not_called()

    @pytest.mark.asyncio
    async def test_sends_sigterm_to_process_group(self):
        import signal

        sess = _make_session(alive=True)
        with patch("os.close"), patch("os.killpg") as mock_killpg:
            await terminal._kill_session(sess)
        mock_killpg.assert_any_call(12345, signal.SIGTERM)

    @pytest.mark.asyncio
    async def test_skips_kill_when_process_already_exited(self):
        sess = _make_session(alive=False)
        with patch("os.close"), patch("os.killpg") as mock_killpg:
            await terminal._kill_session(sess)
        mock_killpg.assert_not_called()

    @pytest.mark.asyncio
    async def test_handles_process_lookup_error_on_sigterm(self):
        sess = _make_session(alive=True)
        with patch("os.close"), patch("os.killpg", side_effect=ProcessLookupError):
            await terminal._kill_session(sess)
        # Should not raise

    @pytest.mark.asyncio
    async def test_handles_permission_error_on_killpg_and_falls_back(self):
        """os.killpg can raise EPERM (observed on macOS CI runners) when the group is
        no longer ours to signal. Teardown must not propagate it — it falls back to
        signalling the child process directly."""
        import signal

        sess = _make_session(alive=True)
        with (
            patch("os.close"),
            patch("os.killpg", side_effect=PermissionError(1, "Operation not permitted")),
        ):
            await terminal._kill_session(sess)  # must not raise
        sess.proc.send_signal.assert_any_call(signal.SIGTERM)

    @pytest.mark.asyncio
    async def test_sigkill_on_timeout(self):
        import signal

        sess = _make_session(alive=True)
        sess.proc.wait = AsyncMock(side_effect=[asyncio.TimeoutError, None])
        with patch("os.close"), patch("os.killpg") as mock_killpg:
            await terminal._kill_session(sess)
        calls = [c.args for c in mock_killpg.call_args_list]
        assert (12345, signal.SIGTERM) in calls
        assert (12345, signal.SIGKILL) in calls

    @pytest.mark.asyncio
    async def test_handles_os_error_on_close(self):
        sess = _make_session()
        sess.master_fd = 42
        with patch("os.close", side_effect=OSError), patch("os.killpg"):
            await terminal._kill_session(sess)
        assert sess.master_fd == -1


# ── api_terminal_create ──


class TestApiTerminalCreate:
    @pytest.mark.asyncio
    async def test_rejects_unauthenticated(self):
        req = _make_request(user=None)
        resp = await terminal.api_terminal_create(req)
        assert resp.status == 401

    @pytest.mark.asyncio
    async def test_returns_session_id(self):
        req = _make_request()
        with (
            patch.object(terminal, "_get_config", return_value={"enabled": True}),
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_create(req)
        assert resp.status == 200
        body = json.loads(resp.body)
        assert "session_id" in body
        # A host session's id names its tier too: ``<12 hex>@none``.
        assert re.fullmatch(r"[0-9a-f]{12}@none", body["session_id"]), body["session_id"]
        assert "shell" in body

    @pytest.mark.asyncio
    async def test_rejects_sensitive_or_system_cwd(self):
        # A PTY must never root in a credential dir or OS system tree — block the
        # requested cwd at create (the WS spawn only checked the dir exists).
        import os as _os

        for bad in (_os.path.expanduser("~/.ssh"), "/etc"):
            req = _make_request()
            req.body_exists = True

            async def _json(_b=bad):
                return {"cwd": _b}

            req.json = _json
            with (
                patch.object(terminal, "_get_config", return_value={"enabled": True}),
                patch.object(terminal, "_sel") as mock_sel,
            ):
                mock_sel.return_value.log_api_access = MagicMock()
                resp = await terminal.api_terminal_create(req)
            assert resp.status == 403, bad

    @pytest.mark.asyncio
    async def test_allows_a_normal_workspace_cwd(self, tmp_path):
        req = _make_request()
        req.body_exists = True

        async def _json():
            return {"cwd": str(tmp_path)}

        req.json = _json
        with (
            patch.object(terminal, "_get_config", return_value={"enabled": True}),
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_create(req)
        assert resp.status == 200
        assert json.loads(resp.body)["cwd"] == str(tmp_path)

    @pytest.mark.asyncio
    async def test_rejects_when_max_sessions_reached(self):
        registry = {"s1": _make_session(), "s2": _make_session(), "s3": _make_session()}
        req = _make_request(registry=registry)
        with (
            patch.object(terminal, "_get_config", return_value={"enabled": True}),
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_create(req)
        assert resp.status == 429
        # It says the limit and what to do, in the envelope a page branches on — it answered
        # "Max 3 sessions", and the drawer showed nothing at all.
        err = json.loads(resp.body)["error"]
        assert err["code"] == terminal.ERR_SESSION_LIMIT
        assert err["limit"] == 3
        assert err["message"] == (
            "3 terminals are already open, the most this gateway runs at once. "
            "Close one to open another."
        )

    @pytest.mark.asyncio
    async def test_respects_custom_max_sessions(self):
        registry = {"s1": _make_session()}
        req = _make_request(registry=registry)
        with (
            patch.object(
                terminal, "_get_config", return_value={"enabled": True, "max_sessions": 1}
            ),
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_create(req)
        assert resp.status == 429
        err = json.loads(resp.body)["error"]
        assert err["limit"] == 1
        assert err["message"].startswith("1 terminal is already open,")

    @pytest.mark.asyncio
    async def test_uses_configured_shell(self):
        req = _make_request()
        with (
            patch.object(
                terminal, "_get_config", return_value={"enabled": True, "shell": "/bin/zsh"}
            ),
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_create(req)
        body = json.loads(resp.body)
        assert body["shell"] == "/bin/zsh"


# ── api_terminal_delete ──


class TestApiTerminalDelete:
    @pytest.mark.asyncio
    async def test_rejects_unauthenticated(self):
        req = _make_request(user=None)
        resp = await terminal.api_terminal_delete(req)
        assert resp.status == 401

    @pytest.mark.asyncio
    async def test_returns_404_for_unknown_session(self):
        """A DELETE of an unknown session id answers the registered JSON error envelope
        ``{"error": {"code", "message"}}`` — NOT the bare text/plain 404 it used to send
        (#2932). The systemic 500-text/plain guard (#2861) maps only RAISED exceptions;
        this handler RETURNS its 404, so it slipped through until fixed here.

        Rail-style, consistent with ``test_http_error_codes_append_only``: the emitted
        ``code`` must be a released row in ``HTTP_ERROR_CODES`` — a wire code a browser
        client / saved SOP branches on cannot be minted ad hoc.
        """
        from personalclaw.http_errors import HTTP_ERROR_CODES

        req = _make_request(session_id="nonexistent")
        with patch.object(terminal, "_sel") as mock_sel:
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_delete(req)
        assert resp.status == 404
        # The envelope, not text/plain — this is the whole point of #2932.
        assert resp.content_type == "application/json"
        body = json.loads(resp.body)
        assert set(body) == {"error"}
        assert body["error"]["code"] == "not_found"
        assert body["error"]["message"]  # a non-empty human sentence
        # Rail: the emitted wire code is a registered, released one (no ad-hoc minting).
        assert body["error"]["code"] in HTTP_ERROR_CODES

    @pytest.mark.asyncio
    async def test_deletes_existing_session(self):
        sess = _make_session()
        registry = {"abc123": sess}
        req = _make_request(registry=registry)
        with (
            patch.object(terminal, "_kill_session", new_callable=AsyncMock) as mock_kill,
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_delete(req)
        assert resp.status == 200
        body = json.loads(resp.body)
        assert body["deleted"] == "abc123"
        mock_kill.assert_awaited_once_with(sess)
        assert "abc123" not in registry

    @pytest.mark.asyncio
    async def test_closes_ws_before_kill(self):
        ws = AsyncMock()
        ws.closed = False
        sess = _make_session(ws=ws)
        registry = {"abc123": sess}
        req = _make_request(registry=registry)
        with (
            patch.object(terminal, "_kill_session", new_callable=AsyncMock),
            patch.object(terminal, "_sel") as mock_sel,
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            await terminal.api_terminal_delete(req)
        ws.close.assert_awaited_once()


# ── api_terminal_list ──


class TestApiTerminalList:
    @pytest.mark.asyncio
    async def test_rejects_unauthenticated(self):
        req = _make_request(user=None)
        resp = await terminal.api_terminal_list(req)
        assert resp.status == 401

    @pytest.mark.asyncio
    async def test_returns_empty_list(self):
        req = _make_request()
        with patch.object(terminal, "_sel") as mock_sel:
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_list(req)
        body = json.loads(resp.body)
        # `persist_available` rides on every list response — the HOST fact the client needs so its
        # persistence promise stops being derived from the config flag alone (issue 545). Asserted
        # by key, not by value, because whether tmux is installed is a property of the test host.
        assert set(body) == {"enabled", "persist_available", "sessions"}
        assert body["enabled"] is True
        assert body["sessions"] == []

    @pytest.mark.asyncio
    async def test_lists_sessions_with_details(self):
        ws = MagicMock()
        ws.closed = False
        sess = _make_session(session_id="s1", alive=True, ws=ws)
        sess.cols = 120
        sess.rows = 40
        registry = {"s1": sess}
        req = _make_request(registry=registry)
        with patch.object(terminal, "_sel") as mock_sel:
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_list(req)
        body = json.loads(resp.body)
        assert len(body["sessions"]) == 1
        s = body["sessions"][0]
        assert s["session_id"] == "s1"
        assert s["pid"] == 12345
        assert s["alive"] is True
        assert s["cols"] == 120
        assert s["rows"] == 40
        assert s["connected"] is True

    @pytest.mark.asyncio
    async def test_shows_disconnected_session(self):
        sess = _make_session(session_id="s1", alive=True, ws=None)
        registry = {"s1": sess}
        req = _make_request(registry=registry)
        with patch.object(terminal, "_sel") as mock_sel:
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_list(req)
        body = json.loads(resp.body)
        assert body["sessions"][0]["connected"] is False


# ── api_terminal_ws ──


class TestApiTerminalWs:
    @pytest.mark.asyncio
    async def test_rejects_unauthenticated(self):
        req = _make_request(user=None)
        with patch.object(terminal, "_sel") as mock_sel:
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_ws(req)
        assert isinstance(resp, web.Response)
        assert resp.status == 401

    @pytest.mark.asyncio
    async def test_rejects_empty_session_id(self):
        req = _make_request(session_id="")
        resp = await terminal.api_terminal_ws(req)
        assert isinstance(resp, web.Response)
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_rejects_oversized_session_id(self):
        req = _make_request(session_id="a" * 65)
        resp = await terminal.api_terminal_ws(req)
        assert isinstance(resp, web.Response)
        assert resp.status == 400

    @pytest.mark.asyncio
    async def test_rejects_when_max_sessions_reached(self):
        registry = {"s1": _make_session(), "s2": _make_session(), "s3": _make_session()}
        req = _make_request(registry=registry, session_id="new")
        with (
            patch.object(terminal, "_sel") as mock_sel,
            patch.object(terminal, "_get_config", return_value={"enabled": True}),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            resp = await terminal.api_terminal_ws(req)
        assert isinstance(resp, web.Response)
        assert resp.status == 429

    @pytest.mark.asyncio
    async def test_cleans_dead_session_before_reconnect(self):
        dead_sess = _make_session(session_id="abc123", alive=False)
        registry = {"abc123": dead_sess}
        req = _make_request(registry=registry, session_id="abc123")
        with (
            patch.object(terminal, "_kill_session", new_callable=AsyncMock) as mock_kill,
            patch.object(terminal, "_sel") as mock_sel,
            patch.object(
                terminal, "_get_config", return_value={"enabled": True, "max_sessions": 3}
            ),
        ):
            mock_sel.return_value.log_api_access = MagicMock()
            # Will fail at ws.prepare since request is a mock, but dead session should be cleaned
            with pytest.raises(Exception):
                await terminal.api_terminal_ws(req)
        mock_kill.assert_awaited_once_with(dead_sess)
        # Dead session killed; placeholder reserved for new spawn
        assert registry.get("abc123") is not dead_sess


# ── reap_orphaned_terminals ──


class TestReapOrphanedTerminals:
    @pytest.mark.asyncio
    async def test_reaps_disconnected_session(self):
        sess = _make_session(session_id="s1", alive=True)
        sess.last_ws_disconnect = time.monotonic() - 600  # 10 min ago
        state = MagicMock()
        state._terminal_sessions = {"s1": sess}
        app = {"state": state}

        with (
            patch.object(terminal, "_kill_session", new_callable=AsyncMock) as mock_kill,
            patch("asyncio.sleep", side_effect=[None, asyncio.CancelledError]),
        ):
            await terminal.reap_orphaned_terminals(app)
        mock_kill.assert_awaited_once_with(sess)
        assert "s1" not in state._terminal_sessions

    @pytest.mark.asyncio
    async def test_reaps_dead_process(self):
        sess = _make_session(session_id="s1", alive=False)
        state = MagicMock()
        state._terminal_sessions = {"s1": sess}
        app = {"state": state}

        with (
            patch.object(terminal, "_kill_session", new_callable=AsyncMock) as mock_kill,
            patch("asyncio.sleep", side_effect=[None, asyncio.CancelledError]),
        ):
            await terminal.reap_orphaned_terminals(app)
        mock_kill.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_skips_active_session(self):
        sess = _make_session(session_id="s1", alive=True)
        sess.last_ws_disconnect = None  # still connected
        state = MagicMock()
        state._terminal_sessions = {"s1": sess}
        app = {"state": state}

        with (
            patch.object(terminal, "_kill_session", new_callable=AsyncMock) as mock_kill,
            patch("asyncio.sleep", side_effect=[None, asyncio.CancelledError]),
        ):
            await terminal.reap_orphaned_terminals(app)
        mock_kill.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_skips_recently_disconnected(self):
        sess = _make_session(session_id="s1", alive=True)
        sess.last_ws_disconnect = time.monotonic() - 60  # 1 min ago (< 5 min threshold)
        state = MagicMock()
        state._terminal_sessions = {"s1": sess}
        app = {"state": state}

        with (
            patch.object(terminal, "_kill_session", new_callable=AsyncMock) as mock_kill,
            patch("asyncio.sleep", side_effect=[None, asyncio.CancelledError]),
        ):
            await terminal.reap_orphaned_terminals(app)
        mock_kill.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_handles_missing_state(self):
        app = {"state": None}
        with patch("asyncio.sleep", side_effect=[None, asyncio.CancelledError]):
            await terminal.reap_orphaned_terminals(app)
        # Should not raise

    @pytest.mark.asyncio
    async def test_handles_no_terminal_sessions_attr(self):
        state = MagicMock(spec=[])  # no attributes
        app = {"state": state}
        with patch("asyncio.sleep", side_effect=[None, asyncio.CancelledError]):
            await terminal.reap_orphaned_terminals(app)


# ── Integration tests using aiohttp TestClient ──


def _make_app(registry=None, cfg=None, user="testuser"):
    """Build a minimal aiohttp app with terminal routes and fake auth."""
    state = MagicMock()
    state._terminal_sessions = registry if registry is not None else {}

    @web.middleware
    async def fake_auth(request, handler):
        request["user"] = user
        return await handler(request)

    app = web.Application(middlewares=[fake_auth])
    app["state"] = state
    app.router.add_get("/api/ws/terminal/{session_id}", terminal.api_terminal_ws)
    app.router.add_post("/api/terminal/sessions", terminal.api_terminal_create)
    app.router.add_get("/api/terminal/sessions", terminal.api_terminal_list)
    app.router.add_delete(
        "/api/terminal/sessions/{session_id}",
        terminal.api_terminal_delete,
    )
    return app


def _a_terminal_of_its_own(monkeypatch, tmp_path) -> None:
    """The terminal these tests open: ``/bin/sh``, with a ``HOME`` of the test's own.

    The terminal opens its configured shell as a login shell, and with none configured it opens
    ``$SHELL``: on a developer's machine their own login shell, which runs their startup files and
    adds what it ran to their history."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text(
        json.dumps({"dashboard": {"terminal": {"enabled": True, "shell": "/bin/sh"}}})
    )
    monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
    monkeypatch.setattr(terminal, "_sel", lambda: MagicMock())


class _ARowHeldInItsThread:
    """A security log whose ``ok`` row for *operation* waits, in the worker thread writing it,
    until ``release`` is set. ``operations`` is every row's operation, in order."""

    def __init__(self, operation: str):
        self.operation = operation
        self.operations: list[str] = []
        self.held = threading.Event()
        self.release = threading.Event()

    def log_api_access(self, **row):
        self.operations.append(row["operation"])
        if row["operation"] == self.operation and row["outcome"] == "ok":
            self.held.set()
            self.release.wait(5)


class _GatewayServer(TestServer):
    """A test server whose handler goes on running when its client goes away, as the gateway's
    own runner does (``dashboard/server.py`` leaves aiohttp's ``handler_cancellation`` off).
    aiohttp's test server turns it on, which cancels the handler instead."""

    async def _make_runner(self, **kwargs):
        kwargs["handler_cancellation"] = False
        return await super()._make_runner(**kwargs)


async def _the_row_count(log: _ARowHeldInItsThread, operation: str, count: int) -> bool:
    """Whether *log* holds *count* rows of *operation* within five seconds."""
    for _ in range(100):
        if log.operations.count(operation) == count:
            return True
        await asyncio.sleep(0.05)
    return False


class TestTerminalWsIntegration:
    """Integration tests that exercise the full WebSocket PTY lifecycle."""

    @pytest.mark.asyncio
    async def test_ws_spawn_and_disconnect(self, monkeypatch, tmp_path):
        """Connect via WS, spawn a PTY, then disconnect — session stays in registry."""
        _a_terminal_of_its_own(monkeypatch, tmp_path)

        registry: dict = {}
        app = _make_app(registry=registry)

        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/api/ws/terminal/test-sess-1@none") as ws:
                # Session should be registered
                assert "test-sess-1@none" in registry
                sess = registry["test-sess-1@none"]
                assert sess.proc.returncode is None  # alive
                await ws.close()

            # After WS close, session stays (orphan reaper handles cleanup)
            assert "test-sess-1@none" in registry
            sess = registry["test-sess-1@none"]
            assert sess.ws is None
            assert sess.last_ws_disconnect is not None

            # Cleanup: kill the PTY
            await terminal._kill_session(sess)

    @pytest.mark.asyncio
    async def test_ws_ping_pong(self, monkeypatch, tmp_path):
        """Send a ping control message, receive pong."""
        _a_terminal_of_its_own(monkeypatch, tmp_path)

        registry: dict = {}
        app = _make_app(registry=registry)

        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/api/ws/terminal/ping-sess@none") as ws:
                await ws.send_str(json.dumps({"type": "ping"}))
                # Drain binary PTY frames until we get the text pong
                for _ in range(20):
                    msg = await ws.receive(timeout=2)
                    if msg.type == web.WSMsgType.TEXT:
                        break
                data = json.loads(msg.data)
                assert data == {"type": "pong"}
                await ws.close()

            await terminal._kill_session(registry["ping-sess@none"])

    @pytest.mark.asyncio
    async def test_ws_resize(self, monkeypatch, tmp_path):
        """Send a resize control message, verify session cols/rows update."""
        _a_terminal_of_its_own(monkeypatch, tmp_path)

        registry: dict = {}
        app = _make_app(registry=registry)

        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/api/ws/terminal/resize-sess@none") as ws:
                await ws.send_str(
                    json.dumps(
                        {
                            "type": "resize",
                            "cols": 200,
                            "rows": 50,
                        }
                    )
                )
                # Give a moment for the message to be processed
                await asyncio.sleep(0.1)
                sess = registry["resize-sess@none"]
                assert sess.cols == 200
                assert sess.rows == 50
                await ws.close()

            await terminal._kill_session(registry["resize-sess@none"])

    @pytest.mark.asyncio
    async def test_ws_binary_io(self, monkeypatch, tmp_path):
        """Send binary data through WS, verify PTY receives it."""
        _a_terminal_of_its_own(monkeypatch, tmp_path)

        registry: dict = {}
        app = _make_app(registry=registry)

        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/api/ws/terminal/io-sess@none") as ws:
                # Send a command — the PTY should echo something back
                await ws.send_bytes(b"echo hello\n")
                # Read at least one binary frame back (PTY output)
                msg = await ws.receive(timeout=3)
                assert msg.type == web.WSMsgType.BINARY
                assert len(msg.data) > 0
                await ws.close()

            await terminal._kill_session(registry["io-sess@none"])

    @pytest.mark.asyncio
    async def test_ws_reconnect_existing_session(self, monkeypatch, tmp_path):
        """Reconnect to an existing PTY session."""
        _a_terminal_of_its_own(monkeypatch, tmp_path)

        registry: dict = {}
        app = _make_app(registry=registry)

        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            # First connection
            async with client.ws_connect("/api/ws/terminal/recon-sess@none") as ws:
                await ws.close()

            sess = registry["recon-sess@none"]
            original_pid = sess.proc.pid
            assert sess.ws is None  # disconnected

            # Reconnect
            async with client.ws_connect("/api/ws/terminal/recon-sess@none") as ws:
                sess = registry["recon-sess@none"]
                assert sess.proc.pid == original_pid  # same PTY
                assert sess.ws is not None  # reconnected
                assert sess.last_ws_disconnect is None
                await ws.close()

            await terminal._kill_session(registry["recon-sess@none"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("operation", ["terminal.ws.open", "terminal.ws.reconnect"])
    async def test_a_terminal_deleted_while_its_row_is_written_still_disconnects(
        self, monkeypatch, tmp_path, operation
    ):
        """The socket's open (or reconnect) row is written in a worker thread, after the session is
        registered and before its PTY is watched, so a delete can land while the row is written.
        The socket then finds its PTY already closed: it goes on to its disconnect row, rather than
        watching a closed fd (``add_reader(-1)`` raises out of the handler, and no row follows)."""
        _a_terminal_of_its_own(monkeypatch, tmp_path)
        log = _ARowHeldInItsThread(operation)
        monkeypatch.setattr(terminal, "_sel", lambda: log)
        sid = "held-sess@none"
        registry: dict = {}
        app = _make_app(registry=registry)

        async with TestClient(_GatewayServer(app)) as client:
            if operation == "terminal.ws.reconnect":
                async with client.ws_connect(f"/api/ws/terminal/{sid}") as ws:
                    await ws.close()
                assert await _the_row_count(log, "terminal.ws.disconnect", 1)
            try:
                async with client.ws_connect(f"/api/ws/terminal/{sid}") as ws:
                    assert await asyncio.to_thread(log.held.wait, 5), "the row was never written"
                    deleted = asyncio.ensure_future(client.delete(f"/api/terminal/sessions/{sid}"))
                    while (await ws.receive(timeout=5)).type != web.WSMsgType.CLOSE:
                        pass  # the delete closes the socket: answer it, so the delete goes on
                    assert (await deleted).status == 200
                    assert sid not in registry
            finally:
                log.release.set()
            expected = 2 if operation == "terminal.ws.reconnect" else 1
            assert await _the_row_count(log, "terminal.ws.disconnect", expected), log.operations

    @pytest.mark.asyncio
    async def test_ws_invalid_json_ignored(self, monkeypatch, tmp_path):
        """Invalid JSON text frames are silently ignored."""
        _a_terminal_of_its_own(monkeypatch, tmp_path)

        registry: dict = {}
        app = _make_app(registry=registry)

        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            async with client.ws_connect("/api/ws/terminal/json-sess@none") as ws:
                await ws.send_str("not valid json")
                # Should not crash — send a ping to verify connection alive
                await ws.send_str(json.dumps({"type": "ping"}))
                # Drain binary PTY frames until we get the text pong
                for _ in range(20):
                    msg = await ws.receive(timeout=2)
                    if msg.type == web.WSMsgType.TEXT:
                        break
                data = json.loads(msg.data)
                assert data == {"type": "pong"}
                await ws.close()

            await terminal._kill_session(registry["json-sess@none"])

    @pytest.mark.asyncio
    async def test_ws_spawn_env_disables_shell_auto_update(self, monkeypatch, tmp_path):
        """The PTY is an automation target (cockpit/chat inject commands at socket-open,
        during rc-file init). oh-my-zsh's periodic update prompt does `read -k 1` at init
        and steals the first byte of pending input ("python …" → "ython …"); its
        has_typed_input guard is GNU-stty-only (broken on macOS). Assert the environment
        at the subprocess boundary; executing the developer's real login shell would make
        this contract depend on their rc files and update state."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(
            json.dumps({"dashboard": {"terminal": {"enabled": True, "shell": "/bin/sh"}}})
        )
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        monkeypatch.setattr(terminal, "_sel", lambda: MagicMock())

        captured: dict = {}
        slave_fds: list[int] = []

        class _FakeProcess:
            def __init__(self):
                self.pid = 4242
                self.returncode = None
                self._done = asyncio.Event()

            async def wait(self):
                await self._done.wait()
                return self.returncode

        async def _fake_spawn(*argv, **kwargs):
            captured["argv"] = argv
            captured["kwargs"] = kwargs
            # The handler closes its worker fd after spawn. A real child owns a duplicate;
            # keep one here so the PTY master does not read EOF before the WS reaches its loop.
            slave_fds.append(os.dup(kwargs["stdin"]))
            return _FakeProcess()

        def _fake_signal(sess, _sig):
            sess.proc.returncode = 0
            sess.proc._done.set()

        monkeypatch.setattr(
            "personalclaw.sandbox.create_subprocess_limited",
            _fake_spawn,
        )
        monkeypatch.setattr(terminal, "_signal_session", _fake_signal)

        registry: dict = {}
        app = _make_app(registry=registry)

        from aiohttp.test_utils import TestClient, TestServer

        try:
            async with TestClient(TestServer(app)) as client:
                async with client.ws_connect("/api/ws/terminal/env-sess@none") as ws:
                    # A pong proves the handler completed spawn and entered the WS loop.
                    await ws.send_str(json.dumps({"type": "ping"}))
                    msg = await ws.receive(timeout=3)
                    assert msg.type == web.WSMsgType.TEXT
                    assert json.loads(msg.data) == {"type": "pong"}
                    assert captured["kwargs"]["env"]["DISABLE_AUTO_UPDATE"] == "true"
                    await ws.close()

                await terminal._kill_session(registry["env-sess@none"])
        finally:
            for fd in slave_fds:
                os.close(fd)

    @pytest.mark.asyncio
    async def test_rest_create_list_delete(self, monkeypatch, tmp_path):
        """Full REST lifecycle: create, list, delete."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"dashboard": {"terminal": {"enabled": True}}}))
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        monkeypatch.setattr(terminal, "_sel", lambda: MagicMock())

        app = _make_app()

        from aiohttp.test_utils import TestClient, TestServer

        async with TestClient(TestServer(app)) as client:
            # Create
            resp = await client.post("/api/terminal/sessions")
            assert resp.status == 200
            body = await resp.json()
            sid = body["session_id"]
            assert re.fullmatch(r"[0-9a-f]{12}@none", sid), sid

            # List (empty — create only returns ID, doesn't spawn PTY)
            resp = await client.get("/api/terminal/sessions")
            assert resp.status == 200

            # Delete — session not in registry (no WS connected), returns 404
            resp = await client.delete(f"/api/terminal/sessions/{sid}")
            assert resp.status == 404

            # Seed registry directly, then delete
            from personalclaw.dashboard.handlers import terminal as _term

            registry = _term._get_registry(
                type("R", (), {"app": client.app})()  # type: ignore[arg-type]
            )
            registry[sid] = _make_session(session_id=sid)
            resp = await client.delete(f"/api/terminal/sessions/{sid}")
            assert resp.status == 200
            body = await resp.json()
            assert body["deleted"] == sid
            assert sid not in registry


# ── _get_registry ──


class TestGetRegistry:
    def test_returns_terminal_sessions_from_state(self):
        registry = {"s1": _make_session()}
        req = _make_request(registry=registry)
        result = terminal._get_registry(req)
        assert result is registry


# ── _TerminalSession dataclass ──


class TestTerminalSession:
    def test_defaults(self):
        proc = MagicMock()
        sess = terminal._TerminalSession(session_id="t1", master_fd=5, proc=proc)
        assert sess.cols == 80
        assert sess.rows == 24
        assert sess.ws is None
        assert sess.reader_task is None
        assert sess.last_ws_disconnect is None
        assert sess.created_at > 0


# ── tmux-backed persistence gating ──


class TestPersistence:
    def test_persist_off_by_default(self, tmp_path, monkeypatch):
        # No `persist` in config → in-process PTY path (today's behavior), even if tmux exists.
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"dashboard": {"terminal": {"enabled": True}}}))
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        monkeypatch.setattr(tmux_substrate.shutil, "which", lambda _b: "/usr/bin/tmux")
        assert terminal._persist_enabled(_make_request()) is False

    def test_persist_requires_both_flag_and_tmux(self, tmp_path, monkeypatch):
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"dashboard": {"terminal": {"persist": True}}}))
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        # flag on + tmux present → enabled
        monkeypatch.setattr(tmux_substrate.shutil, "which", lambda _b: "/usr/bin/tmux")
        assert terminal._persist_enabled(_make_request()) is True
        # flag on + tmux ABSENT → falls back (disabled), graceful degradation
        monkeypatch.setattr(tmux_substrate.shutil, "which", lambda _b: None)
        assert terminal._persist_enabled(_make_request()) is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tier", ["", "fake-tier"])
    async def test_a_persistent_shell_is_on_the_homes_server_and_never_a_client_in_a_tier(
        self, monkeypatch, tmp_path, tier
    ):
        """With persistence on, the PTY runs a client of the HOME's tmux server. A shell opened
        in a sandbox tier is wrapped itself instead: a tmux client in the tier would ask a server
        outside it for the shell. On `main` the tier wrapped a client of the one machine-wide
        server (`tmux -L personalclaw`)."""
        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(
            json.dumps(
                {"dashboard": {"terminal": {"enabled": True, "persist": True, "shell": "/bin/sh"}}}
            )
        )
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        monkeypatch.setattr(terminal, "_sel", lambda: MagicMock())
        monkeypatch.setattr(tmux_substrate.shutil, "which", lambda _b: "/usr/bin/tmux")

        class _Handle:
            def __init__(self, argv):
                self.argv = ["fake-tier-run", *argv]

            def cleanup(self):
                pass

        class _Provider:
            def wrap(self, _spec, argv):
                return _Handle(argv)

        monkeypatch.setattr(
            "personalclaw.sandbox_providers.get_provider",
            lambda name: _Provider() if name == "fake-tier" else None,
        )

        async def _no_tmux_sessions():
            return []

        monkeypatch.setattr(tmux_substrate, "list_sessions", _no_tmux_sessions)
        # A session opened in a tier carries it in its id.
        sid = f"tier-sess@{tier or 'none'}"

        captured: dict = {}
        worker_fds: list[int] = []

        class _FakeProcess:
            def __init__(self):
                self.pid = 4243
                self.returncode = None
                self._done = asyncio.Event()

            async def wait(self):
                await self._done.wait()
                return self.returncode

        async def _fake_spawn(*argv, **kwargs):
            captured["argv"] = list(argv)
            worker_fds.append(os.dup(kwargs["stdin"]))
            return _FakeProcess()

        def _fake_signal(sess, _sig):
            sess.proc.returncode = 0
            sess.proc._done.set()

        monkeypatch.setattr("personalclaw.sandbox.create_subprocess_limited", _fake_spawn)
        monkeypatch.setattr(terminal, "_signal_session", _fake_signal)
        registry: dict = {}

        from aiohttp.test_utils import TestClient, TestServer

        try:
            async with TestClient(TestServer(_make_app(registry=registry))) as client:
                async with client.ws_connect(f"/api/ws/terminal/{sid}") as ws:
                    await ws.send_str(json.dumps({"type": "ping"}))
                    msg = await ws.receive(timeout=3)
                    assert json.loads(msg.data) == {"type": "pong"}
                    await ws.close()
                persistent = registry[sid].persistent
                await terminal._kill_session(registry[sid])
        finally:
            for fd in worker_fds:
                os.close(fd)

        if tier:
            assert captured["argv"] == ["fake-tier-run", "/bin/sh", "-l"]
            assert persistent is False
        else:
            assert captured["argv"] == [
                "tmux",
                *tmux_substrate.server_flags(),
                "new-session",
                "-A",
                "-s",
                "pclaw-tier-sess@none",
                "/bin/sh",
                "-l",
            ]
            assert persistent is True

    def test_tmux_session_name_maps_dots(self):
        # tmux forbids '.' in session names; the dashboard id (e.g. "chat.123") maps to '_'.
        assert terminal._tmux_session_name("abc.123") == "pclaw-abc_123"
        assert terminal._tmux_session_name("plain") == "pclaw-plain"

    @pytest.mark.asyncio
    async def test_listing_sessions_is_empty_without_tmux(self, monkeypatch):
        # The terminal lists through the substrate. No tmux binary → create_subprocess_exec
        # raises FileNotFoundError → [] (never raises).
        async def _boom(*a, **k):
            raise FileNotFoundError("tmux")

        monkeypatch.setattr(tmux_substrate.asyncio, "create_subprocess_exec", _boom)
        assert await tmux_substrate.list_sessions() == []

    @pytest.mark.asyncio
    async def test_killing_a_session_is_best_effort_without_tmux(self, monkeypatch):
        # kill on a missing tmux binary is a silent no-op (never raises into delete).
        async def _boom(*a, **k):
            raise FileNotFoundError("tmux")

        monkeypatch.setattr(tmux_substrate.asyncio, "create_subprocess_exec", _boom)
        await tmux_substrate.kill_session(terminal._tmux_session_name("abc.123"))

    @pytest.mark.asyncio
    async def test_deleting_a_terminal_kills_only_its_own_session(self, monkeypatch, tmp_path):
        """The terminal's private kill named its session with a bare ``-t pclaw-<id>``. When no
        session has exactly that name (the shell already exited), tmux takes the one whose name
        STARTS with it: deleting terminal ``proj`` could kill the durable worker
        ``pclaw-proj-r1-wf``. The substrate's kill asks for the exact name (``=pclaw-<id>``)."""
        seen: list[tuple] = []

        class _Proc:
            async def wait(self):
                return 0

        async def _spawn(*argv, **_kwargs):
            seen.append(argv)
            return _Proc()

        cfg_file = tmp_path / "config.json"
        cfg_file.write_text(json.dumps({"dashboard": {"terminal": {"persist": True}}}))
        monkeypatch.setattr(terminal, "config_path", lambda: cfg_file)
        monkeypatch.setattr(terminal, "_sel", lambda: MagicMock())
        monkeypatch.setattr(tmux_substrate.shutil, "which", lambda _b: "/usr/bin/tmux")
        monkeypatch.setattr(tmux_substrate.asyncio, "create_subprocess_exec", _spawn)
        request = _make_request()
        request.match_info = {"session_id": "proj"}

        await terminal.api_terminal_delete(request)

        kills = [argv for argv in seen if "kill-session" in argv]
        assert kills and kills[0][-2:] == ("-t", "=pclaw-proj"), kills
