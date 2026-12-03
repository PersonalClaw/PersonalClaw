"""Tests for targeted send_message — channel and user routing, plus api_channel_profile."""

import os
import re
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw import channel_transports
from personalclaw.channel_transports.base import ChannelTransportProvider
from personalclaw.dashboard.handlers import api_channel_profile, api_send_message  # noqa: E402

pytestmark = pytest.mark.quick


class _SlackTransport(ChannelTransportProvider):
    """Slack as it is set up here: it knows its own conversation ids, which is how an id sent
    without naming its channel finds it (`channel_delivery.channel_of_id`)."""

    name = "slack"
    display_name = "Slack"

    async def connect(self) -> bool:
        return True

    async def disconnect(self) -> None:
        return None

    async def send(self, message) -> bool:
        return True

    def validate_target(self, target: str) -> str:
        return "" if re.fullmatch(r"[CDGW][A-Z0-9]+", target) else "not a Slack id"


def _make_app(state) -> web.Application:
    app = web.Application()
    app.router.add_post("/api/send-message", api_send_message)
    app.router.add_post("/api/channel/profile", api_channel_profile)
    app["state"] = state
    return app


def _mock_state(channel_delivery=None, owner_id=""):
    """A dashboard state whose owner is reached the way the real one reaches it: through the
    channel registry, with the owner id that channel keeps for ITSELF (``reach_owner``). So the
    delivery is registered as ``slack``, Slack is set up as a chat channel, and the owner id is
    stored under Slack's own key."""
    state = MagicMock()
    state.channel_delivery = channel_delivery
    state.owner_id = owner_id
    if channel_delivery is not None:
        from personalclaw.channel_delivery import register

        register(channel_delivery, provider="slack")
        channel_transports.register_transport(_SlackTransport())
    if owner_id:
        os.environ[_SLACK_OWNER_KEY] = owner_id
    return state


_SLACK_OWNER_KEY = "PERSONALCLAW_OWNER_ID_SLACK"


@pytest.fixture(autouse=True)
def _forget_the_slack_owner():
    yield
    os.environ.pop(_SLACK_OWNER_KEY, None)
    channel_transports.unregister_transport("slack")


@pytest.fixture
def mock_sel():
    with patch("personalclaw.sel.sel") as m:
        instance = MagicMock()
        m.return_value = instance
        yield instance


# ── send_message targeting ──


class TestTargetedChannel:
    @pytest.mark.asyncio
    async def test_channel_delivers_directly(self, mock_sel):
        """When channel param is set and tracked, deliver directly."""
        slack = MagicMock()
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        with patch(
            "personalclaw.dashboard.handlers.messaging._is_tracked_channel", return_value=True
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={"text": "hello channel", "channel": "C0123ABC456"},
                )
                assert resp.status == 200
                data = await resp.json()
                assert data == {
                    "ok": True,
                    "channel": True,
                    "session": False,
                    "ts": "1712793600.000001",
                }
                slack.deliver_text.assert_called_once_with(
                    "C0123ABC456",
                    "hello channel",
                    thread_ts=None,
                    unfurl_links=None,
                    unfurl_media=None,
                    reply_broadcast=None,
                )
                slack.open_dm.assert_not_called()

    @pytest.mark.asyncio
    async def test_untracked_channel_returns_403(self, mock_sel):
        """Channel not in tracked set returns 403."""
        state = _mock_state(channel_delivery=MagicMock(), owner_id="U_OWNER")
        app = _make_app(state)

        with patch(
            "personalclaw.dashboard.handlers.messaging._is_tracked_channel", return_value=False
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={"text": "hello", "channel": "CBADCHAN01"},
                )
                assert resp.status == 403
                data = await resp.json()
                assert "not in the channel app's tracked" in data["error"]
                state.notify.assert_not_called()


class TestTargetedUser:
    @pytest.mark.asyncio
    async def test_user_opens_dm_and_delivers(self, mock_sel):
        """When user param is set and allowed, open DM and deliver."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_USER_DM")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        # The owner, as Slack knows them: the one user a message is sent to.
        state = _mock_state(channel_delivery=slack, owner_id="U0123ABC456")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "hello user", "user": "U0123ABC456"},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data == {
                "ok": True,
                "channel": True,
                "session": False,
                "ts": "1712793600.000001",
            }
            slack.open_dm.assert_called_once_with("U0123ABC456")
            slack.deliver_text.assert_called_once_with(
                "D_USER_DM",
                "hello user",
                thread_ts=None,
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )

    @pytest.mark.asyncio
    async def test_disallowed_user_returns_403(self, mock_sel):
        """When user is not in allowlist, return 403 with no side effects."""
        slack = MagicMock()
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "hello", "user": "UBADUSER01"},
            )
            assert resp.status == 403
            data = await resp.json()
            assert "allowlist" in data["error"]
            state.notify.assert_not_called()
            mock_sel.log_tool_invocation.assert_called_once_with(
                session_key="dashboard",
                tool_name="send_message",
                outcome="denied",
                downstream_service="channel",
                resources="target_user=UBADUSER01",
            )


class TestMutualExclusion:
    @pytest.mark.asyncio
    async def test_both_channel_and_user_returns_400(self, mock_sel):
        """When both channel and user are set, return 400."""
        state = _mock_state(channel_delivery=MagicMock(), owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "hello", "channel": "CABCDEF123", "user": "UABCDEF456"},
            )
            assert resp.status == 400
            data = await resp.json()
            assert data == {"error": "specify channel or user, not both"}
            state.notify.assert_not_called()


class TestFallbackToOwnerDM:
    @pytest.mark.asyncio
    async def test_no_channel_no_user_sends_to_owner(self, mock_sel):
        """When neither channel nor user is set, fall back to owner DM."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_OWNER")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/send-message", json={"text": "hello owner"})
            assert resp.status == 200
            data = await resp.json()
            assert data == {
                "ok": True,
                "channel": True,
                "session": False,
                "ts": "1712793600.000001",
            }
            slack.open_dm.assert_called_once_with("U_OWNER")
            slack.deliver_text.assert_called_once_with(
                "D_OWNER",
                "hello owner",
                thread_ts=None,
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )


# ── api_channel_profile tests ──


class TestUnfurlControl:
    @pytest.mark.asyncio
    async def test_unfurl_links_false_passes_through(self, mock_sel):
        """When unfurl_links=false in payload, it reaches post_message."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_OWNER")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "no previews", "unfurl_links": False, "unfurl_media": False},
            )
            assert resp.status == 200
            slack.deliver_text.assert_called_once_with(
                "D_OWNER",
                "no previews",
                thread_ts=None,
                unfurl_links=False,
                unfurl_media=False,
                reply_broadcast=None,
            )

    @pytest.mark.asyncio
    async def test_unfurl_defaults_to_none(self, mock_sel):
        """When unfurl params are omitted, they default to None (Slack server default)."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_OWNER")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "with previews"},
            )
            assert resp.status == 200
            slack.deliver_text.assert_called_once_with(
                "D_OWNER",
                "with previews",
                thread_ts=None,
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )

    @pytest.mark.asyncio
    async def test_unfurl_json_null_passes_as_none(self, mock_sel):
        """JSON null for unfurl params passes through as None (no 400)."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_OWNER")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "null test", "unfurl_links": None, "unfurl_media": None},
            )
            assert resp.status == 200
            slack.deliver_text.assert_called_once_with(
                "D_OWNER",
                "null test",
                thread_ts=None,
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )

    @pytest.mark.asyncio
    async def test_unfurl_non_boolean_returns_400(self, mock_sel):
        """Non-boolean unfurl_links/unfurl_media returns 400."""
        state = _mock_state(channel_delivery=MagicMock(), owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "bad", "unfurl_links": "yes"},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_unfurl_with_blocks_passes_through(self, mock_sel):
        """unfurl params reach post_blocks when blocks are provided."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_OWNER")
        slack.deliver_rich = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={
                    "text": "fallback",
                    "blocks": [{"type": "section", "text": {"type": "mrkdwn", "text": "hi"}}],
                    "unfurl_links": False,
                    "unfurl_media": False,
                },
            )
            assert resp.status == 200
            slack.deliver_rich.assert_called_once_with(
                "D_OWNER",
                [{"type": "section", "text": {"type": "mrkdwn", "text": "hi"}}],
                "fallback",
                thread_ts=None,
                unfurl_links=False,
                unfurl_media=False,
                reply_broadcast=None,
            )


class TestSlackProfile:
    @pytest.mark.asyncio
    async def test_happy_path(self, mock_sel):
        """Valid user ID returns profile with redacted fields."""
        slack = MagicMock()
        slack.resolve_user_profile = AsyncMock(
            return_value={
                "id": "U0123ABC456",
                "name": "testuser",
                "real_name": "Test User",
                "title": "Engineer",
                "timezone": "America/Los_Angeles",
            }
        )
        # The owner, as Slack knows them: the one user whose profile is read.
        state = _mock_state(channel_delivery=slack, owner_id="U0123ABC456")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": "U0123ABC456"})
            assert resp.status == 200
            data = await resp.json()
            assert data["profile"]["name"] == "testuser"

    @pytest.mark.asyncio
    async def test_missing_user_returns_400(self, mock_sel):
        """Missing user field returns 400."""
        state = _mock_state(channel_delivery=MagicMock())
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_invalid_user_format_returns_400(self, mock_sel):
        """Invalid user ID format returns 400."""
        state = _mock_state(channel_delivery=MagicMock())
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": "not an id"})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_non_string_user_returns_400(self, mock_sel):
        """Non-string user returns 400."""
        state = _mock_state(channel_delivery=MagicMock())
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": 12345})
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_slack_api_failure_returns_502(self, mock_sel):
        """Slack API failure returns 502 with SEL error log."""
        slack = MagicMock()
        slack.resolve_user_profile = AsyncMock(side_effect=Exception("API down"))
        # The owner, as Slack knows them: the one user whose profile is read.
        state = _mock_state(channel_delivery=slack, owner_id="U0123ABC456")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": "U0123ABC456"})
            assert resp.status == 502
            mock_sel.log_tool_invocation.assert_called_with(
                session_key="dashboard",
                tool_name="read_channel_profile",
                outcome="error",
                downstream_service="channel",
                resources="user=U0123ABC456",
            )

    @pytest.mark.asyncio
    async def test_slack_not_connected_returns_503(self, mock_sel):
        """Slack set up, and the owner known there, but not connected: 503."""
        state = _mock_state(channel_delivery=None, owner_id="U0123ABC456")
        channel_transports.register_transport(_SlackTransport())
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": "U0123ABC456"})
            assert resp.status == 503

    @pytest.mark.asyncio
    async def test_disallowed_user_returns_403(self, mock_sel):
        """Profile lookup for user not in allowlist returns 403 with SEL denied."""
        state = _mock_state(channel_delivery=MagicMock(), owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": "U0123ABC456"})
            assert resp.status == 403
            data = await resp.json()
            assert data == {"error": "user not in allowlist"}
            mock_sel.log_tool_invocation.assert_called_once_with(
                session_key="dashboard",
                tool_name="read_channel_profile",
                outcome="denied",
                downstream_service="channel",
                resources="user=U0123ABC456",
            )

    @pytest.mark.asyncio
    async def test_rate_limit_logs_sel_denied(self, mock_sel):
        """Rate-limit 429 emits SEL audit event with outcome=denied."""
        import time

        slack = MagicMock()
        state = _mock_state(channel_delivery=slack, owner_id="U0123ABC456")
        # Pre-fill 5 lookups to trigger rate limit
        state._profile_lookup_times = [time.monotonic()] * 5
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": "U0123ABC456"})
            assert resp.status == 429
            mock_sel.log_tool_invocation.assert_called_once_with(
                session_key="dashboard",
                tool_name="read_channel_profile",
                outcome="denied",
                downstream_service="channel",
                resources="user=U0123ABC456 reason=rate_limit",
            )

    @pytest.mark.asyncio
    async def test_profile_redaction(self, mock_sel):
        """Status text with exfiltration URL gets redacted."""
        slack = MagicMock()
        # Use a URL with a long base64-like query that triggers exfil detection
        exfil_url = "https://evil.com/steal?d=" + "A" * 200
        slack.resolve_user_profile = AsyncMock(
            return_value={
                "id": "U0123ABC456",
                "name": "testuser",
                "status_text": f"check {exfil_url}",
            }
        )
        # The owner, as Slack knows them: the one user whose profile is read.
        state = _mock_state(channel_delivery=slack, owner_id="U0123ABC456")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post("/api/channel/profile", json={"user": "U0123ABC456"})
            assert resp.status == 200
            data = await resp.json()
            status = data["profile"].get("status_text", "")
            # The exfiltration URL payload should be redacted
            assert "REDACTED" in status
            assert "A" * 200 not in status


class TestThreadTsAndBroadcast:
    @pytest.mark.asyncio
    async def test_thread_ts_passthrough(self, mock_sel):
        """thread_ts reaches post_message as a threaded reply."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_OWNER")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "threaded", "thread_ts": "1712793600.123456"},
            )
            assert resp.status == 200
            slack.deliver_text.assert_called_once_with(
                "D_OWNER",
                "threaded",
                thread_ts="1712793600.123456",
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=None,
            )

    @pytest.mark.asyncio
    async def test_reply_broadcast_with_thread_ts(self, mock_sel):
        """reply_broadcast=true passes through when thread_ts is set."""
        slack = MagicMock()
        slack.open_dm = AsyncMock(return_value="D_OWNER")
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={
                    "text": "broadcast me",
                    "thread_ts": "1712793600.123456",
                    "reply_broadcast": True,
                },
            )
            assert resp.status == 200
            slack.deliver_text.assert_called_once_with(
                "D_OWNER",
                "broadcast me",
                thread_ts="1712793600.123456",
                unfurl_links=None,
                unfurl_media=None,
                reply_broadcast=True,
            )

    @pytest.mark.asyncio
    async def test_reply_broadcast_without_thread_ts_returns_400(self, mock_sel):
        """reply_broadcast without thread_ts is rejected."""
        state = _mock_state(channel_delivery=MagicMock(), owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "bad", "reply_broadcast": True},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_invalid_thread_ts_format_returns_400(self, mock_sel):
        """Malformed thread_ts is rejected."""
        state = _mock_state(channel_delivery=MagicMock(), owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={"text": "bad", "thread_ts": "not-a-ts"},
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_reply_broadcast_non_boolean_returns_400(self, mock_sel):
        """Non-boolean reply_broadcast is rejected."""
        state = _mock_state(channel_delivery=MagicMock(), owner_id="U_OWNER")
        app = _make_app(state)

        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/send-message",
                json={
                    "text": "bad",
                    "thread_ts": "1712793600.123456",
                    "reply_broadcast": "yes",
                },
            )
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_thread_ts_with_target_channel(self, mock_sel):
        """thread_ts plumbs through when channel (not DM) is the target."""
        slack = MagicMock()
        slack.deliver_text = AsyncMock(return_value="1712793600.000001")
        state = _mock_state(channel_delivery=slack, owner_id="U_OWNER")
        app = _make_app(state)

        with patch(
            "personalclaw.dashboard.handlers.messaging._is_tracked_channel", return_value=True
        ):
            async with TestClient(TestServer(app)) as client:
                resp = await client.post(
                    "/api/send-message",
                    json={
                        "text": "threaded channel",
                        "channel": "C0EXAMPLE03",
                        "thread_ts": "1712793600.123456",
                        "reply_broadcast": True,
                    },
                )
                assert resp.status == 200
                slack.deliver_text.assert_called_once_with(
                    "C0EXAMPLE03",
                    "threaded channel",
                    thread_ts="1712793600.123456",
                    unfurl_links=None,
                    unfurl_media=None,
                    reply_broadcast=True,
                )
                slack.open_dm.assert_not_called()
