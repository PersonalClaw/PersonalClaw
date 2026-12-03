"""Tests for /api/file-read and /api/file-write endpoints."""

import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

import door_fakes
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw.dashboard.handlers import (
    _sanitize_blocks,
    api_create_dir,
    api_file_create,
    api_file_delete,
    api_file_list,
    api_file_move,
    api_file_read,
    api_file_upload,
    api_file_write,
    api_send_message,
)
from personalclaw.dashboard.session_store import KEY_FILE, SESSIONS_FILE

pytestmark = pytest.mark.deep


def _make_app() -> web.Application:
    app = web.Application()
    app.router.add_get("/api/file-read", api_file_read)
    app.router.add_post("/api/file-write", api_file_write)
    app.router.add_get("/api/file-list", api_file_list)
    app.router.add_post("/api/file-create", api_file_create)
    app.router.add_post("/api/file-move", api_file_move)
    app.router.add_post("/api/file-delete", api_file_delete)
    app.router.add_post("/api/file-upload", api_file_upload)
    # `create-dir` is a SEPARATE handler that takes a whole path rather than a parent+name,
    # so it never met the name rules — which is exactly why it answered 500 for an over-long
    # component (#652). It was absent from this app, so nothing here covered it.
    app.router.add_post("/api/create-dir", api_create_dir)
    return app


@pytest.fixture
def mock_sel():
    with patch("personalclaw.sel.sel") as m:
        instance = MagicMock()
        m.return_value = instance
        yield instance


@pytest.fixture
def tmp_file(tmp_path):
    f = tmp_path / "test.md"
    f.write_text("hello world")
    return f


@pytest.fixture
def home_patch(tmp_path):
    """Treat tmp_path as the dashboard's allowed root.

    The dashboard file I/O is sandboxed to an allowlist of roots built by
    ``_dashboard_roots`` (workspace, home, outbox, uploads). For tests we
    patch that allowlist to a single ``tmp_path`` root so file ops inside
    tmp_path are permitted and anything outside is denied — the real
    security boundary.
    """
    real_realpath = os.path.realpath

    def fake_expanduser(p):
        return p.replace("~", str(tmp_path))

    with (
        patch("os.path.expanduser", side_effect=fake_expanduser),
        patch("os.path.realpath", side_effect=real_realpath),
        patch("pathlib.Path.home", return_value=tmp_path),
        patch(
            "personalclaw.dashboard.handlers.files._dashboard_roots",
            return_value=[("Test", str(tmp_path))],
        ),
    ):
        yield tmp_path


async def _drain_background(state) -> None:
    """Await every fire-and-forget task the endpoint spawned.

    `/api/send-message` triggers the agent turn with `asyncio.create_task` and returns
    without awaiting it (correct: the HTTP caller must not block on a whole turn). A test
    that patches `run_chat` therefore has to drain those tasks BEFORE leaving the patch
    scope, or the task outlives the patch and runs against a partly-restored module.
    Exceptions are swallowed: the task's behavior is asserted via the mock, and a
    teardown drain should not turn an unrelated failure into a confusing one.
    """
    import asyncio

    tasks = list(getattr(state, "_background_tasks", ()) or ())
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


class TestFileRead:
    @pytest.mark.asyncio
    async def test_read_success(self, tmp_file, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(f"/api/file-read?path={tmp_file}")
            assert resp.status == 200
            text = await resp.text()
            assert "hello world" in text
            mock_sel.log_tool_invocation.assert_called_with(
                session_key="dashboard",
                tool_name="file_read",
                outcome="success",
                resources=str(tmp_file),
            )

    @pytest.mark.asyncio
    async def test_read_missing_path(self, mock_sel):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-read?path=")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_read_outside_allowlist(self, mock_sel, home_patch):
        """Paths outside the dashboard allowlist are denied (sandbox boundary)."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-read?path=/etc/passwd")
            assert resp.status == 400  # outside allowed roots → forbidden

    @pytest.mark.asyncio
    async def test_read_sensitive_path(self, mock_sel, home_patch):
        ssh_dir = home_patch / ".ssh"
        ssh_dir.mkdir()
        key_file = ssh_dir / "id_rsa"
        key_file.write_text("secret")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(f"/api/file-read?path={key_file}")
            assert resp.status == 400

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", [KEY_FILE, SESSIONS_FILE])
    async def test_read_session_state_blocked(self, name, mock_sel, home_patch):
        """The session signing key and its nonce records are never readable.

        Both live in the config dir, which IS an allowed root, and ``session_key``
        has no extension — so neither the allowlist nor ``blocked_suffixes``
        catches it. The basename blocklist is the only thing standing here.
        The filenames come from ``session_store`` so a rename there fails this
        test instead of silently exposing the file.
        """
        secret = home_patch / name
        secret.write_bytes(b"\x00" * 32)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(f"/api/file-read?path={secret}")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_read_not_found(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(f"/api/file-read?path={home_patch}/nonexistent.txt")
            assert resp.status == 404


class TestFileWrite:
    @pytest.mark.asyncio
    async def test_write_success(self, tmp_file, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            # A save names the revision of the copy it replaces: the read's ETag.
            read = await client.get(f"/api/file-read?path={tmp_file}")
            resp = await client.post(
                "/api/file-write",
                json={"path": str(tmp_file), "content": "updated"},
                headers={"If-Match": read.headers["ETag"]},
            )
            assert resp.status == 200
            assert tmp_file.read_text() == "updated"
            mock_sel.log_tool_invocation.assert_called_with(
                session_key="dashboard",
                tool_name="file_write",
                outcome="success",
                resources=str(tmp_file),
            )

    @pytest.mark.asyncio
    async def test_write_outside_allowlist(self, mock_sel, home_patch):
        """Writes outside the dashboard allowlist are denied (sandbox boundary)."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/file-write", json={"path": "/etc/evil", "content": "x"})
            assert resp.status == 400  # outside allowed roots → forbidden

    @pytest.mark.asyncio
    async def test_write_invalid_json(self, mock_sel):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-write", data=b"not json", headers={"Content-Type": "application/json"}
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_write_sensitive_path(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-write", json={"path": str(home_patch / ".ssh/id_rsa"), "content": "x"}
            )
            assert resp.status == 400


class TestFileList:
    @pytest.mark.asyncio
    async def test_list_roots_when_no_path(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-list")
            assert resp.status == 200
            data = await resp.json()
            assert any(r["label"] == "Test" and r["path"] == str(home_patch) for r in data["roots"])

    @pytest.mark.asyncio
    async def test_list_directory_dirs_first(self, mock_sel, home_patch):
        (home_patch / "b.txt").write_text("x")
        (home_patch / "a_dir").mkdir()
        (home_patch / "a.txt").write_text("y")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get(f"/api/file-list?path={home_patch}")
            assert resp.status == 200
            data = await resp.json()
            names = [e["name"] for e in data["entries"]]
            # Directory sorts before files, then alphabetical.
            assert names == ["a_dir", "a.txt", "b.txt"]
            assert data["entries"][0]["is_dir"] is True

    @pytest.mark.asyncio
    async def test_list_outside_allowlist_denied(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-list?path=/etc")
            assert resp.status == 400


class TestFileCreate:
    @pytest.mark.asyncio
    async def test_create_file(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create",
                json={"path": str(home_patch), "name": "new.md", "kind": "file", "content": "hi"},
            )
            assert resp.status == 200
            assert (home_patch / "new.md").read_text() == "hi"

    @pytest.mark.asyncio
    async def test_create_dir(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create", json={"path": str(home_patch), "name": "sub", "kind": "dir"}
            )
            assert resp.status == 200
            assert (home_patch / "sub").is_dir()

    @pytest.mark.asyncio
    async def test_create_refuses_overwrite(self, mock_sel, home_patch):
        (home_patch / "exists.txt").write_text("old")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create",
                json={"path": str(home_patch), "name": "exists.txt", "kind": "file"},
            )
            assert resp.status == 409
            assert (home_patch / "exists.txt").read_text() == "old"

    @pytest.mark.asyncio
    async def test_create_rejects_traversal_name(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create",
                json={"path": str(home_patch), "name": "../escape.txt", "kind": "file"},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_create_outside_allowlist_denied(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create", json={"path": "/etc", "name": "evil.txt", "kind": "file"}
            )
            assert resp.status == 400


class TestOneNameContractAtBothEnds:
    """#296 — create and read/write governed the same namespace and disagreed.

    The explorer's inline "New file" field wrote `notes (draft).md` through the lax
    create path, and then `file-read` / `file-write` / `file-watch` refused that exact
    path with `400 invalid input` because their schema pinned a charset allowlist
    (`^[~/][-\\w.@~/ ]+$`) that create never applied. The UI produced files it could
    not reopen, edit, watch or download — and every rejection also logged a false SEL
    `denied`. The property under test is the round trip, not the regex: anything
    create accepts must be readable and writable.
    """

    #: Ordinary names from the issue's own reproduction. Every one is legal on ext4,
    #: APFS and NTFS, arrives from git checkouts / uploads / agent writes, and was
    #: refused by the old allowlist.
    NAMES = [
        "notes (draft).md",
        "Q3 (final).md",
        "costs 50%.md",
        "it's mine.md",
        "a&b.md",
        "issue #363.md",
        "a+b,c.md",
        "list[0]=1.md",
        "12:30 standup.md",
        "lévël-ünï-🎮.md",
    ]

    @pytest.mark.parametrize("name", NAMES)
    @pytest.mark.asyncio
    async def test_a_name_create_accepts_can_be_read_and_written(self, name, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            created = await client.post(
                "/api/file-create",
                json={"path": str(home_patch), "name": name, "kind": "file", "content": "hi"},
            )
            assert created.status == 200, f"create refused {name!r}"

            target = str(home_patch / name)
            read = await client.get("/api/file-read", params={"path": target})
            body = await read.text()
            assert read.status == 200, f"create wrote {name!r} but file-read refused it: {body}"
            assert "hi" in body

            written = await client.post(
                "/api/file-write",
                json={"path": target, "content": "edited"},
                headers={"If-Match": read.headers["ETag"]},
            )
            assert (
                written.status == 200
            ), f"create wrote {name!r} but file-write refused it: {await written.text()}"
            assert (home_patch / name).read_text() == "edited"

    @pytest.mark.asyncio
    async def test_both_ends_refuse_a_control_character(self, mock_sel, home_patch):
        """The one character rule the two ends now SHARE.

        `sanitize_string` deliberately preserves `\\n`/`\\r`/`\\t`, so a path carrying
        one reaches SEL's `resources=` field and every log line built from it. Refusing
        it on only one end is what #296 was; refusing it on neither would be worse.
        """
        async with TestClient(TestServer(_make_app())) as client:
            created = await client.post(
                "/api/file-create",
                json={"path": str(home_patch), "name": "a\nb.md", "kind": "file"},
            )
            assert created.status == 400
            assert "control characters" in (await created.json())["error"]["message"]
            assert not (home_patch / "a\nb.md").exists()

            read = await client.get("/api/file-read", params={"path": str(home_patch) + "/a\nb.md"})
            assert read.status == 400

    @pytest.mark.asyncio
    async def test_a_relative_path_is_still_refused_with_a_remedy(self, mock_sel, home_patch):
        """The anchor survives the loosening, and the message finally names the fix.

        `invalid input` named no field and offered no remedy; the panel rendered it
        verbatim ("Couldn't open this file. / invalid input").
        """
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/file-read", params={"path": "notes.md"})
            assert resp.status == 400
            message = (await resp.json())["error"]
            assert "path" in message
            assert "resolve=1" in message


def _make_send_app(state) -> web.Application:
    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app["state"] = state
    return app


def _mock_state(channel_delivery=None, owner_id=""):
    """A dashboard state whose owner is reached the way the real one reaches it: through the
    channel registry, with the owner id that channel keeps for ITSELF (``reach_owner``). So the
    delivery is registered as ``slack`` and the owner id stored under Slack's own key."""
    state = MagicMock()
    state.channel_delivery = channel_delivery
    state.owner_id = owner_id
    if channel_delivery is not None:
        from personalclaw.channel_delivery import register

        register(channel_delivery, provider="slack")
    if owner_id:
        os.environ[_SLACK_OWNER_KEY] = owner_id
    return state


_SLACK_OWNER_KEY = "PERSONALCLAW_OWNER_ID_SLACK"


@pytest.fixture(autouse=True)
def _forget_the_slack_owner():
    yield
    os.environ.pop(_SLACK_OWNER_KEY, None)


def _seed_cron_trigger(
    tmp_path,
    monkeypatch,
    *,
    trigger_id="abc12345",
    name="check pipeline",
    session_key="dashboard:chat-1-1712793600",
):
    """Write the trigger `_resolve_origin_session` reads.

    These tests mocked `crons.list_jobs` to return a job whose `session_key` pointed at the
    originating chat. That read is the unified store now — `crons` described only the legacy file,
    which nothing has written, so every `session='origin'` reply resolved to
    `(None, None)` and went nowhere. `session_key_of` strips the store's `pinned:` prefix, so the
    stored value keeps the legacy spelling this contract was written against.
    """
    from personalclaw.config import loader
    from personalclaw.triggers.models import Trigger
    from personalclaw.triggers.store import TriggerStore

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    TriggerStore(base_dir=tmp_path).upsert(
        Trigger(
            id=trigger_id,
            name=name,
            kind="clock",
            enabled=True,
            spec={"kind": "interval", "interval_secs": 3600},
            session=f"pinned:{session_key}",
        )
    )


class TestSendMessage:
    @pytest.mark.asyncio
    async def test_send_message_missing_text(self):
        app = _make_send_app(_mock_state())
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/send-message", json={})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_send_message_dashboard_only(self):
        state = _mock_state()
        app = _make_send_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/send-message", json={"text": "hello"})
            assert resp.status == 200
            data = await resp.json()
            assert data == {"ok": True, "channel": False, "session": False}
            state.notify.assert_called_once_with("agent", "Agent Message", "hello")

    @pytest.mark.asyncio
    async def test_send_message_with_slack(self):
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="C123")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U123")
        app = _make_send_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/send-message", json={"text": "hello", "title": "Test"})
            assert resp.status == 200
            data = await resp.json()
            assert data == {
                "ok": True,
                "channel": True,
                "session": False,
                "ts": "1712793600.000001",
            }
            state.notify.assert_called_once_with("agent", "Test", "hello")
            slack.open_dm.assert_called_once_with("U123")
            slack.deliver_text.assert_called_once_with(
                "C123",
                "hello",
                thread_ts=None,
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )

    @pytest.mark.asyncio
    async def test_send_message_slack_error(self):
        """The only channel cannot open the owner's DM: the message goes to the Inbox, and the
        response says so and why (it used to answer 502 and deliver it nowhere)."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(side_effect=Exception("fail"))
        state = _mock_state(channel_delivery=slack, owner_id="U123")
        app = _make_send_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/send-message", json={"text": "hello"})
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True and data["channel"] is False and data["inbox"] is True
            assert data["detail"] == (
                "No channel could deliver this to you: slack could not open a conversation with "
                "the owner id it has. The gateway log has the errors."
            )
            assert state._inbox_svc.inbox.add.called

    @pytest.mark.asyncio
    async def test_send_message_slack_post_error(self):
        """open_dm succeeds but the send raises: to the Inbox, saying the channel could not send."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="C123")
        slack.deliver_text = AsyncMock(side_effect=Exception("slack_api_error"))
        state = _mock_state(channel_delivery=slack, owner_id="U123")
        app = _make_send_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/send-message", json={"text": "hello"})
            assert resp.status == 200
            data = await resp.json()
            assert data["inbox"] is True and data["channel"] is False
            assert "slack could not send it" in data["detail"]

    @pytest.mark.asyncio
    async def test_send_message_with_blocks(self):
        """Blocks are sent via post_blocks with text as fallback."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="C123")
        slack.deliver_rich = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U123")
        app = _make_send_app(state)
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "hello"}}]
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message", json={"text": "fallback", "blocks": blocks}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data == {
                "ok": True,
                "channel": True,
                "session": False,
                "ts": "1712793600.000001",
            }
            slack.deliver_rich.assert_called_once_with(
                "C123",
                blocks,
                "fallback",
                thread_ts=None,
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )
            slack.deliver_text.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_message_without_blocks_uses_post_message(self):
        """Without blocks, falls back to post_message (backward compat)."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="C123")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U123")
        app = _make_send_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/send-message", json={"text": "hello"})
            assert resp.status == 200
            slack.deliver_text.assert_called_once_with(
                "C123",
                "hello",
                thread_ts=None,
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )
            slack.deliver_rich.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_message_blocks_passed_to_post_blocks(self):
        """Blocks are forwarded to post_blocks with content intact."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="C123")
        slack.deliver_rich = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U123")
        app = _make_send_app(state)
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "safe text"}}]
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message", json={"text": "fallback", "blocks": blocks}
            )
            assert resp.status == 200
            # Verify blocks were passed (sanitized) — content should survive intact
            call_args = slack.deliver_rich.call_args
            sent_blocks = call_args[0][1]
            assert sent_blocks[0]["text"]["text"] == "safe text"

    @pytest.mark.asyncio
    async def test_send_message_session_origin(self, tmp_path, monkeypatch):
        """session='origin' injects into the cron's originating session and triggers a turn."""
        state = _mock_state()
        # Mock a session that the cron originated from, with the door a message enters it by
        mock_session = door_fakes.give(MagicMock())
        mock_session.running = False
        mock_session.task = None
        mock_session.key = "chat-1-1712793600"
        state.get_session = MagicMock(return_value=mock_session)
        state._background_tasks = set()
        state.push_sessions_update = MagicMock()
        _seed_cron_trigger(tmp_path, monkeypatch)
        app = _make_send_app(state)
        with (
            patch(
                "personalclaw.dashboard.chat_runner.run_chat", new_callable=AsyncMock
            ) as mock_run,
            patch(
                "personalclaw.dashboard.handlers.messaging._rehydrate_session_from_history"
            ) as mock_rehydrate,
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={
                        "text": "build failed",
                        "session": "origin",
                        "caller_session": "cron:abc12345",
                    },
                )
                assert resp.status == 200
                data = await resp.json()
                assert data == {"ok": True, "channel": False, "session": True}
                # Hot-path: in-memory session found, no rehydrate needed.
                state.get_session.assert_called_once_with("chat-1-1712793600")
                mock_rehydrate.assert_not_called()
                # Injected as user message to trigger agent turn
                call_args = mock_session.append.call_args
                assert call_args[0][0] == "inject"
                assert '[Cron notification from "check pipeline"]' in call_args[0][1]
                assert "build failed" in call_args[0][1]
                assert json.loads(call_args[0][2]) == {"cronLabel": "check pipeline"}
                mock_run.assert_called_once()
                # Drain the fire-and-forget turn INSIDE the patch scope. The endpoint
                # spawns `run_chat` with `create_task` (messaging.py:626) and returns
                # immediately; leaving that task pending past the `with` block let it run
                # against a half-unpatched module, which showed up on CI as
                # `TestAcpProcessDiedRecovery` dying on `await` with a MagicMock — a
                # cross-file leak that never reproduced locally because it depends on
                # xdist worker placement.
                await _drain_background(state)
                # Should NOT fall back to notify/Slack
                state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_message_session_origin_queued(self, tmp_path, monkeypatch):
        """Queues the message when the target session is already running."""
        state = _mock_state()
        mock_session = door_fakes.give(MagicMock())
        mock_session.running = True
        mock_session._queue = []
        mock_session.queue_append = lambda content: (
            mock_session._queue.append({"id": "test", "content": content}) or "test"
        )
        state.get_session = MagicMock(return_value=mock_session)
        _seed_cron_trigger(tmp_path, monkeypatch)
        app = _make_send_app(state)
        with patch(
            "personalclaw.dashboard.handlers.messaging._rehydrate_session_from_history"
        ) as mock_rehydrate:
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={
                        "text": "build failed",
                        "session": "origin",
                        "caller_session": "cron:abc12345",
                    },
                )
                assert resp.status == 200
                data = await resp.json()
                assert data["session"] is True
                # Message queued, not triggering a new turn
                assert len(mock_session._queue) == 1
                assert "build failed" in mock_session._queue[0]["content"]
                call_args = mock_session.append.call_args
                assert call_args[0][0] == "queued"
                # Hot-path: no rehydrate when session is in memory.
                mock_rehydrate.assert_not_called()
                state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_message_session_origin_revives_missing_session(self, tmp_path, monkeypatch):
        """When session isn't in memory (e.g. after gateway restart), rehydrate via
        _rehydrate_session_from_history and still trigger an agent turn on the revived
        session. Regression test for silent-fail bug where cron→origin injection fell
        back to owner DM after gateway restart.

        Mirrors the coverage of test_send_message_session_origin (happy path) —
        patches run_chat, asserts it was invoked on the revived session, and verifies
        the injected message content matches the cron-notification contract.

        This is a focused routing test: it mocks _rehydrate_session_from_history so
        we can assert the handler calls it exactly when get_session returns None. The
        end-to-end rehydrate path (real ConversationLog, real DashboardState,
        real _ChatSession creation) is covered by
        TestRehydrateSessionFromHistory in test_session_restore.py."""
        state = _mock_state()
        # Simulate cold-start: session not loaded in memory yet.
        state.get_session = MagicMock(return_value=None)
        # Rehydrate helper returns a session reconstructed from persisted history.
        mock_session = door_fakes.give(MagicMock())
        mock_session.running = False
        mock_session.task = None
        mock_session.key = "chat-1-1712793600"
        state._background_tasks = set()
        state.push_sessions_update = MagicMock()
        _seed_cron_trigger(tmp_path, monkeypatch, name="test-cron")
        app = _make_send_app(state)
        with (
            patch(
                "personalclaw.dashboard.chat_runner.run_chat", new_callable=AsyncMock
            ) as mock_run,
            patch(
                "personalclaw.dashboard.handlers.messaging._rehydrate_session_from_history",
                return_value=mock_session,
            ) as mock_rehydrate,
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={"text": "update", "session": "origin", "caller_session": "cron:abc12345"},
                )
                assert resp.status == 200
                data = await resp.json()
                # Session delivery succeeded — no Slack DM fallback.
                assert data == {"ok": True, "channel": False, "session": True}
                # Hot-path miss: get_session called first, then rehydrate helper.
                state.get_session.assert_called_once_with("chat-1-1712793600")
                mock_rehydrate.assert_called_once_with(state, "chat-1-1712793600")
                # Agent turn was triggered on the revived session (the whole point of the fix).
                mock_run.assert_called_once()
                # Injected as user message with cron-notification contract.
                call_args = mock_session.append.call_args
                assert call_args[0][0] == "inject"
                assert '[Cron notification from "test-cron"]' in call_args[0][1]
                assert "update" in call_args[0][1]
                # Drain the fire-and-forget turn inside the patch scope (see the note on
                # the origin-session test above).
                await _drain_background(state)
                # Message was injected, not sent as a notification.
                state.notify.assert_not_called()

    @pytest.mark.asyncio
    async def test_send_message_session_origin_rehydrate_returns_none_falls_back(
        self, tmp_path, monkeypatch
    ):
        """When get_session returns None AND rehydrate returns None (no persisted
        session on disk), fall back to normal delivery (notification + optional
        Slack DM). Prevents phantom-session creation when the origin session was
        never persisted or was explicitly closed."""
        state = _mock_state()
        state.get_session = MagicMock(return_value=None)
        _seed_cron_trigger(tmp_path, monkeypatch, name="test-cron")
        app = _make_send_app(state)
        with patch(
            "personalclaw.dashboard.handlers.messaging._rehydrate_session_from_history",
            return_value=None,
        ) as mock_rehydrate:
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={"text": "update", "session": "origin", "caller_session": "cron:abc12345"},
                )
                assert resp.status == 200
                data = await resp.json()
                # No session delivery — fell through to notification.
                assert data["session"] is False
                mock_rehydrate.assert_called_once_with(state, "chat-1-1712793600")
                state.notify.assert_called_once()
                call_args = state.notify.call_args[0]
                assert call_args[1] == "Trigger: test-cron"
                assert "session closed" in call_args[2]

    @pytest.mark.asyncio
    async def test_send_message_session_origin_no_cron(self):
        """Falls back when caller is not a cron session."""
        state = _mock_state()
        app = _make_send_app(state)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "update", "session": "origin", "caller_session": "dashboard:chat-1"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["session"] is False
            state.notify.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_message_session_rejects_arbitrary_key(self):
        """Arbitrary session keys are rejected — only 'origin' and 'channel' are valid."""
        state = _mock_state()
        state.get_session = MagicMock()
        app = _make_send_app(state)
        with patch(
            "personalclaw.dashboard.handlers.messaging._rehydrate_session_from_history"
        ) as mock_rehydrate:
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={
                        "text": "update",
                        "session": "chat-1-1712793600",
                        "caller_session": "cron:abc",
                    },
                )
                assert resp.status == 200
                data = await resp.json()
                assert data["session"] is False
                # Should NOT attempt any session lookup or rehydrate for a non-"origin" key.
                state.get_session.assert_not_called()
                mock_rehydrate.assert_not_called()
                state.notify.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_message_session_channel_bypasses_origin(self, tmp_path, monkeypatch):
        """session='channel' is the explicit opt-out: skip origin routing
        entirely and fall through to the channel-delivery path (+ dashboard
        notification). Even if the cron has a valid originating session that
        would normally receive the injection, session='channel' routes to the
        owner's messaging channel instead."""
        state = _mock_state()
        mock_session = MagicMock()
        mock_session.running = False
        state.get_session = MagicMock(return_value=mock_session)
        # Cron has an origin that WOULD be resolvable — proves session='channel'
        # suppresses resolution regardless.
        _seed_cron_trigger(tmp_path, monkeypatch)
        app = _make_send_app(state)
        with patch(
            "personalclaw.dashboard.handlers.messaging._rehydrate_session_from_history"
        ) as mock_rehydrate:
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={
                        "text": "heads up",
                        "session": "channel",
                        "caller_session": "cron:abc12345",
                    },
                )
                assert resp.status == 200
                data = await resp.json()
                # No origin injection despite a valid origin being available.
                assert data["session"] is False
                # Rehydrate and origin get_session path never engage for session='channel'.
                state.get_session.assert_not_called()
                mock_rehydrate.assert_not_called()
                # Dashboard notification always fires (contract invariant).
                state.notify.assert_called_once()


class TestSanitizeBlocks:
    def test_redacts_strings_in_nested_blocks(self):
        """All string values in blocks are passed through redactors."""

        def mock_redactor(s):
            return s.replace("SECRET", "[REDACTED]"), [s] if "SECRET" in s else []

        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": "has SECRET here"}}]
        result = _sanitize_blocks(blocks, mock_redactor)
        assert result[0]["text"]["text"] == "has [REDACTED] here"
        # Original not mutated
        assert blocks[0]["text"]["text"] == "has SECRET here"

    def test_truncates_to_50_blocks(self):
        blocks = [{"type": "divider"} for _ in range(100)]
        result = _sanitize_blocks(blocks, lambda s: (s, []))
        assert len(result) == 50

    def test_depth_limit(self):
        """Beyond _MAX_WALK_DEPTH: strings are still sanitized, containers are dropped."""
        # Build a 20-level deep nested dict (exceeds _MAX_WALK_DEPTH=10)
        obj: dict = {"text": "deep_leaf"}
        for _ in range(20):
            obj = {"nested": obj}
        blocks = [obj]
        # Use a targeted redactor that only modifies values containing "deep"
        # so structural keys pass through unchanged
        result = _sanitize_blocks(blocks, lambda s: (s.replace("deep", "DEEP"), []))
        # Should not raise
        assert isinstance(result, list)
        # Walk to depth boundary — containers beyond limit are dropped to {}
        node = result[0]
        for i in range(20):
            if "nested" not in node:
                break
            node = node["nested"]
        assert (
            "text" not in node
        ), f"deep leaf should have been truncated but was reached at depth {i}"
        # A shallow value SHOULD be sanitized
        shallow = [{"text": "deep_value"}]
        result2 = _sanitize_blocks(shallow, lambda s: (s.replace("deep", "DEEP"), []))
        assert result2[0]["text"] == "DEEP_value"


class TestFileMove:
    @pytest.mark.asyncio
    async def test_rename_success(self, mock_sel, home_patch):
        src = home_patch / "a.txt"
        src.write_text("x")
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post(
                "/api/file-move", json={"src": str(src), "dest": str(home_patch / "b.txt")}
            )
            assert r.status == 200
        assert not src.exists()
        assert (home_patch / "b.txt").read_text() == "x"

    @pytest.mark.asyncio
    async def test_move_refuses_existing_dest(self, mock_sel, home_patch):
        src = home_patch / "a.txt"
        src.write_text("x")
        dest = home_patch / "b.txt"
        dest.write_text("y")
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post("/api/file-move", json={"src": str(src), "dest": str(dest)})
            assert r.status == 409

    @pytest.mark.asyncio
    async def test_move_outside_allowlist_denied(self, mock_sel, home_patch):
        src = home_patch / "a.txt"
        src.write_text("x")
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post("/api/file-move", json={"src": str(src), "dest": "/etc/evil.txt"})
            assert r.status == 400
        assert src.exists()

    @pytest.mark.asyncio
    async def test_move_missing_source_404(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post(
                "/api/file-move",
                json={"src": str(home_patch / "nope.txt"), "dest": str(home_patch / "x.txt")},
            )
            assert r.status == 404

    @pytest.mark.asyncio
    async def test_move_root_as_src_refused(self, mock_sel, home_patch):
        """Issue #780: a dashboard ROOT is never a valid move source.

        A root passes ``_validate_dashboard_path`` (a root is inside itself), so
        without the guard ``shutil.move`` would relocate the whole root. The root
        and its contents MUST survive untouched.
        """
        sentinel = home_patch / "keep-me.txt"
        sentinel.write_text("precious")
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post(
                "/api/file-move",
                json={"src": str(home_patch), "dest": str(home_patch / "relocated")},
            )
            assert r.status == 400
            body = await r.json()
            assert "root" in body["error"]
        # The root and its contents are untouched — no move happened.
        assert home_patch.is_dir()
        assert sentinel.read_text() == "precious"


class TestFileDelete:
    @pytest.mark.asyncio
    async def test_delete_file(self, mock_sel, home_patch):
        f = home_patch / "a.txt"
        f.write_text("x")
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post("/api/file-delete", json={"path": str(f)})
            assert r.status == 200
        assert not f.exists()

    @pytest.mark.asyncio
    async def test_delete_dir_recursive(self, mock_sel, home_patch):
        d = home_patch / "sub"
        d.mkdir()
        (d / "x.txt").write_text("x")
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post("/api/file-delete", json={"path": str(d)})
            assert r.status == 200
        assert not d.exists()

    @pytest.mark.asyncio
    async def test_delete_outside_allowlist_denied(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post("/api/file-delete", json={"path": "/etc/passwd"})
            assert r.status == 400

    @pytest.mark.asyncio
    async def test_delete_not_found_404(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post("/api/file-delete", json={"path": str(home_patch / "nope.txt")})
            assert r.status == 404

    @pytest.mark.asyncio
    async def test_delete_root_refused(self, mock_sel, home_patch):
        """Issue #780: deleting a dashboard ROOT must be refused, not rmtree'd.

        A root is inside the allowlist (a root is inside itself), so it passes
        ``_validate_dashboard_path`` — but ``shutil.rmtree`` on it would wipe the
        whole root (e.g. the workspace, or via #294 the real ~/.personalclaw).
        The root and its contents MUST survive untouched.
        """
        sentinel = home_patch / "keep-me.txt"
        sentinel.write_text("precious")
        async with TestClient(TestServer(_make_app())) as client:
            r = await client.post("/api/file-delete", json={"path": str(home_patch)})
            assert r.status == 400
            body = await r.json()
            assert "root" in body["error"]
        # The root dir and its contents are untouched — no rmtree happened.
        assert home_patch.is_dir()
        assert sentinel.read_text() == "precious"


class TestFileUpload:
    @pytest.mark.asyncio
    async def test_upload_success(self, mock_sel, home_patch):
        from aiohttp import FormData

        async with TestClient(TestServer(_make_app())) as client:
            fd = FormData()
            fd.add_field("file", b"payload", filename="up.txt", content_type="text/plain")
            r = await client.post(f"/api/file-upload?path={home_patch}", data=fd)
            assert r.status == 200
            data = await r.json()
            assert data["ok"] is True
        assert (home_patch / "up.txt").read_bytes() == b"payload"

    @pytest.mark.asyncio
    async def test_upload_forbidden_dir(self, mock_sel, home_patch):
        from aiohttp import FormData

        async with TestClient(TestServer(_make_app())) as client:
            fd = FormData()
            fd.add_field("file", b"x", filename="up.txt", content_type="text/plain")
            r = await client.post("/api/file-upload?path=/etc", data=fd)
            assert r.status == 400

    @pytest.mark.asyncio
    async def test_upload_refuses_existing(self, mock_sel, home_patch):
        from aiohttp import FormData

        (home_patch / "up.txt").write_text("old")
        async with TestClient(TestServer(_make_app())) as client:
            fd = FormData()
            fd.add_field("file", b"new", filename="up.txt", content_type="text/plain")
            r = await client.post(f"/api/file-upload?path={home_patch}", data=fd)
            assert r.status == 409
        assert (home_patch / "up.txt").read_text() == "old"


class TestDashboardRootsProjectWorkspace:
    """A bound Project.workspace_dir must be in the browse allowlist.

    A Project is a first-class entity that can bind an
    arbitrary codebase dir; its detail view peeks that workspace + offers Open-in-
    Files. Regression guard: ``_dashboard_roots`` must surface each bound project
    workspace as a root (mirroring the loop-workspace block), else browsing a
    project workspace not coincidentally shared by a Loop returns 400.
    """

    @pytest.fixture
    def _isolated_home(self, tmp_path, monkeypatch):
        import personalclaw.config.loader as cfg
        import personalclaw.tasks.hierarchy as hier

        monkeypatch.setattr(cfg, "config_dir", lambda: tmp_path)
        monkeypatch.setattr(hier, "config_dir", lambda: tmp_path, raising=False)
        return tmp_path

    def test_bound_project_workspace_is_allowlisted(self, _isolated_home, tmp_path):
        from personalclaw.dashboard.handlers.files import (
            _dashboard_roots,
            _validate_dashboard_path,
        )
        from personalclaw.projects import _store

        ws = tmp_path / "codebase"
        ws.mkdir()
        (ws / "main.py").write_text("print('hi')\n")
        proj = _store().create_project(name="ZZ-Roots-Probe", workspace_dir=str(ws))

        roots = _dashboard_roots()
        assert any(
            label.startswith("Project: ZZ-Roots-Probe") for label, _ in roots
        ), "bound project workspace must be surfaced as a dashboard root"
        # The bound workspace dir AND files under it are admitted by the allowlist.
        assert _validate_dashboard_path(str(ws)) is not None
        assert _validate_dashboard_path(str(ws / "main.py")) is not None
        assert proj.workspace_dir == str(ws)

    def test_unbound_project_adds_no_root(self, _isolated_home, tmp_path):
        """A project with no bound workspace ("" ) contributes no extra root."""
        from personalclaw.dashboard.handlers.files import _dashboard_roots
        from personalclaw.projects import _store

        _store().create_project(name="ZZ-NoWs-Probe")  # no workspace_dir
        labels = [label for label, _ in _dashboard_roots()]
        assert not any(label.startswith("Project: ZZ-NoWs-Probe") for label in labels)

    def test_system_root_workspace_is_refused(self, _isolated_home, tmp_path):
        """A project (or loop) bound to a protected system root must NOT become a
        browsable root — else /etc, /usr, / etc. would leak via a workspace binding.
        Surfacing bound workspaces (the fix above) must not widen that surface."""
        from personalclaw.dashboard.handlers.files import (
            _dashboard_roots,
            _validate_dashboard_path,
        )
        from personalclaw.projects import _store
        from personalclaw.tasks.models import Project

        # Binding a system root is refused at the front door (#358's bind-time guard)…
        with pytest.raises(ValueError):
            _store().create_project(name="ZZ-Sys-Probe", workspace_dir="/etc")
        # …and a legacy record that predates the guard (seeded past validation, as an old
        # store could hold) must STILL not become a browsable root.
        _store()._write_project(Project(id="p-a1b2c3d4", name="ZZ-Sys-Probe", workspace_dir="/etc"))
        labels = [label for label, _ in _dashboard_roots()]
        assert not any(
            label.startswith("Project: ZZ-Sys-Probe") for label in labels
        ), "a system-root workspace must not be surfaced as a browsable root"
        # /etc (and files under it) stay blocked — not admitted via the binding.
        assert _validate_dashboard_path("/etc") is None
        assert _validate_dashboard_path("/etc/passwd") is None


class TestBlocklistCaseInsensitive:
    """Issue #690: the credential blocklist in ``_validate_dashboard_path`` compared
    basenames and suffixes case-SENSITIVELY, so on a case-INSENSITIVE filesystem
    (macOS/APFS, Windows/NTFS) an uppercase spelling (``.LOCAL_SECRET``) skipped the
    block yet resolved to the real credential bytes. Every blocked entry must be
    refused in lower, UPPER, and mixed case, and blocked suffixes in any case.

    One validator (``_validate_dashboard_path``) guards all 16 file routes, so this
    covers both the read and write directions.
    """

    # Extensionless / dotfile basenames — layer-1 spelling defence.
    BLOCKED_BASENAMES = (
        "sel_hmac.key",
        ".local_secret",
        "telemetry_salt",
        ".env",
        "session_key",
        "sessions.json",
    )
    # Blocked suffixes — a name that only matches via its extension.
    BLOCKED_SUFFIX_NAMES = (
        "cert.key",
        "cert.pem",
        "token.secret",
    )

    @staticmethod
    def _variants(name: str) -> list[str]:
        """lower / UPPER / MiXeD spellings of a basename."""
        mixed = "".join(c.upper() if i % 2 else c.lower() for i, c in enumerate(name))
        return [name.lower(), name.upper(), mixed]

    def _all_blocked_variants(self) -> list[str]:
        out: list[str] = []
        for name in self.BLOCKED_BASENAMES + self.BLOCKED_SUFFIX_NAMES:
            out.extend(self._variants(name))
        # Explicit spellings named in the issue so a regression is unmistakable.
        out += [
            ".LOCAL_SECRET",
            ".Local_Secret",
            "SESSION_KEY",
            "SESSIONS.JSON",
            "TELEMETRY_SALT",
            "SEL_HMAC.KEY",
            "secret.KEY",
            "cert.PEM",
        ]
        return out

    def test_every_blocklist_entry_refused_in_any_case(self, home_patch):
        """Each blocked basename/suffix, in lower/UPPER/mixed case, resolves to None.

        The file is materialised under the (case-insensitive on macOS) home root so
        the identity layer also has a real inode to see; on a case-sensitive volume
        the spelling layer alone must still refuse it.
        """
        from personalclaw.dashboard.handlers.files import _validate_dashboard_path

        # One real credential file per canonical name, so a case-variant request on a
        # case-insensitive FS opens the SAME inode the exploit would have leaked.
        for canonical in self.BLOCKED_BASENAMES + self.BLOCKED_SUFFIX_NAMES:
            (home_patch / canonical).write_bytes(b"REALSECRET")

        failures = []
        for spelling in self._all_blocked_variants():
            target = str(home_patch / spelling)
            if _validate_dashboard_path(target) is not None:
                failures.append(spelling)
        assert not failures, f"blocklist bypassed for case variants: {failures}"

    def test_non_sensitive_names_still_allowed(self, home_patch):
        """The case-fold must not over-block ordinary files that merely resemble a
        blocked name (a longer stem, a different extension)."""
        from personalclaw.dashboard.handlers.files import _validate_dashboard_path

        for ok_name in ("keynote.md", "notes.txt", "README.md", "my_session_key.md"):
            (home_patch / ok_name).write_text("ok")
            assert (
                _validate_dashboard_path(str(home_patch / ok_name)) is not None
            ), f"{ok_name} should be allowed"

    def test_nonexistent_target_not_rejected_by_identity_layer(self, home_patch):
        """create/write/move/upload validate paths for files that need not exist yet.
        A non-sensitive, not-yet-created target must pass (identity layer skipped)."""
        from personalclaw.dashboard.handlers.files import _validate_dashboard_path

        target = str(home_patch / "brand-new-doc.md")
        assert not os.path.exists(target)
        assert _validate_dashboard_path(target) is not None


# ── an over-long name is a 400, not a 500 (#652) ──────────────────────────────


class TestOverLongNames:
    """The name rules checked separators and dot-segments and never the length, so a name
    from the explorer's inline "New file" field reached the OS, raised `ENAMETOOLONG`, and
    fell through to the generic handler as a **500** — a client input reported as a server
    fault. Three of the four write endpoints did this; `file-write` answered 404 for the same
    input, so the four disagreed about one class of input.
    """

    #: 300 bytes: over the 255 every mainstream filesystem enforces.
    LONG = "y" * 300

    @pytest.mark.asyncio
    async def test_file_create_refuses_an_over_long_name(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create",
                json={"path": str(home_patch), "name": self.LONG, "kind": "file"},
            )
            assert resp.status == 400
            # Specific, not "invalid name": the user can only act on a message that says
            # which rule was broken.
            #
            # 🔁 Reads `["error"]["message"]` now, not `["error"]`. This route emits the typed
            # envelope, so the old form asserted a substring against a DICT — where `in` tests
            # KEYS, not the sentence. The message itself is byte-identical; only its position
            # moved, which is the whole point of the conversion.
            body = await resp.json()
            assert body["error"]["code"] == "invalid_name"
            assert "255 bytes" in body["error"]["message"]

    @pytest.mark.asyncio
    async def test_file_create_refuses_an_over_long_dir_name(self, mock_sel, home_patch):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create",
                json={"path": str(home_patch), "name": self.LONG, "kind": "dir"},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_create_dir_refuses_an_over_long_component(self, mock_sel, home_patch):
        """`create-dir` takes a whole PATH, so it never met the name rules at all — which is
        why the bound also lives in the shared path validator."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/create-dir", json={"path": str(home_patch / self.LONG)})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_file_move_refuses_an_over_long_destination(self, mock_sel, home_patch):
        (home_patch / "src.txt").write_text("x")
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-move",
                json={"src": str(home_patch / "src.txt"), "dest": str(home_patch / self.LONG)},
            )
            assert resp.status == 400
        assert (home_patch / "src.txt").exists(), "a refused move must not have moved anything"

    @pytest.mark.asyncio
    async def test_a_name_at_the_limit_is_still_accepted(self, mock_sel, home_patch):
        """The vacuity floor. A bound is one off-by-one from refusing every legitimate name,
        and 255 bytes is the limit itself, not one past it."""
        name = "y" * 255
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/file-create", json={"path": str(home_patch), "name": name, "kind": "file"}
            )
            assert resp.status in (200, 201), await resp.text()
        assert (home_patch / name).exists()

    def test_the_limit_is_bytes_not_characters(self):
        """An emoji costs four bytes, so a 64-character name is 256 bytes — over the limit the
        OS enforces while looking short. `len(name)` would have passed exactly the input that
        fails, which is the whole reason this counts encoded length."""
        from personalclaw.dashboard.handlers.files import _reject_name

        assert _reject_name("🎨" * 64), "64 chars / 256 bytes must be refused"
        assert not _reject_name("🎨" * 63), "63 chars / 252 bytes is legal"

    def test_the_shared_validator_keeps_the_older_rules(self):
        """The three original conditions moved into one function; losing one while adding the
        length check would trade a 500 for a traversal."""
        from personalclaw.dashboard.handlers.files import _reject_name

        assert _reject_name("")
        assert _reject_name("a/b")
        assert _reject_name("a\\b")
        assert _reject_name(".")
        assert _reject_name("..")
        assert not _reject_name("ordinary.txt")
