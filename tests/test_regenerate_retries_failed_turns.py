"""Rail: Regenerate on a FAILED turn is a working Retry, never a 400 (#254).

A failed chat turn persists as a ``role: "error"`` message with no assistant
text. The regenerate endpoint anchored on the last ``assistant`` message only,
which broke both ways on a failed turn:

- **No prior assistant** (first turn failed): HTTP 400 ``no assistant message
  to regenerate`` — the orphaned-bubble bug, a Regenerate affordance that can
  never work.
- **A prior assistant exists** (``[u1, a1, u2, error]``): the scan anchored on
  ``a1`` and truncated from AFTER ``u1`` — silently deleting the failed turn's
  own user message ``u2`` and replaying the already-answered ``u1``.

The fix anchors on the last *answer-shaped* turn (``assistant`` OR ``error``).
An error anchor is a clean RETRY: re-run that turn's own user message, stash no
variant (an error bubble is not an alternative answer), and send no
"vary your previous answer" hint (there is no previous answer). This rail pins
each of those edges plus the unchanged classic-regenerate behaviour.
"""

from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state

from personalclaw.dashboard import chat_phase
from personalclaw.dashboard.chat_utils import persisted_history_key

#: A finished call that only read, which a Retry repeats without asking.
_READ = {"tool_call_id": "c1", "input": '{"path": "notes/plan.md"}', "output": "ok", "done": True}


def _file_rows(state) -> list[tuple[str, str]]:
    """The chat's rows as its file holds them: what a gateway killed now would leave."""
    log = state.conversation_log
    return [(m["role"], m["content"]) for m in log.read_messages(persisted_history_key(log, "s1"))]


async def _regenerate(state, new_try) -> None:
    """Press Retry (or Regenerate) on the chat, its turn run by *new_try*, to that turn's end."""
    with patch("personalclaw.dashboard.chat_regenerate.run_chat", new=new_try):
        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/sessions/s1/regenerate")
            assert resp.status == 200, await resp.text()
            await state.get_or_create_session("s1").task


class TestRegenerateRetriesFailedTurns:
    @pytest.mark.asyncio
    async def test_failed_first_turn_retries_instead_of_400(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("user", "hi")
        session.append("error", "Provider error: HTTP 500")
        session.drain()
        ran: list[tuple[str, str]] = []

        async def _capture(_state, _session, user_msg, regenerate_hint="", **kw):
            ran.append((user_msg, regenerate_hint))

        with patch("personalclaw.dashboard.chat_regenerate.run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/sessions/s1/regenerate")
                assert resp.status == 200, "a failed turn must be retryable, not a 400"
                await asyncio.sleep(0)

        # The error bubble is gone; the user message is re-run verbatim.
        assert [m["role"] for m in session.messages] == ["user"]
        assert ran == [("hi", "")], "retry re-runs the failed user message with NO vary-hint"
        assert session._pending_variants == [], "an error bubble is never stashed as a variant"

    @pytest.mark.asyncio
    async def test_failed_turn_after_a_real_exchange_retries_its_own_message(
        self, tmp_path, monkeypatch
    ):
        """[u1, a1, u2, error] must retry u2 — not truncate it and replay u1."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("user", "first question")
        session.append("assistant", "first answer")
        session.append("user", "second question")
        session.append("error", "Provider error: HTTP 500")
        session.drain()
        ran: list[str] = []

        async def _capture(_state, _session, user_msg, **kw):
            ran.append(user_msg)

        with patch("personalclaw.dashboard.chat_regenerate.run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/sessions/s1/regenerate")
                assert resp.status == 200
                await asyncio.sleep(0)

        assert ran == ["second question"], "the FAILED turn's message is retried, not u1"
        # The first exchange survives intact; only the failed tail is cut.
        assert [m["role"] for m in session.messages] == ["user", "assistant", "user"]
        assert session.messages[1]["content"] == "first answer"

    @pytest.mark.asyncio
    async def test_classic_regenerate_still_stashes_variant_and_hints(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("user", "hi")
        session.append("assistant", "hello v1")
        session.drain()
        ran: list[tuple[str, str]] = []
        stashed: list[dict] = []

        async def _capture(_state, _session, user_msg, regenerate_hint="", **kw):
            ran.append((user_msg, regenerate_hint))
            stashed.extend(list(session._pending_variants))

        with patch("personalclaw.dashboard.chat_regenerate.run_chat", new=_capture):
            async with TestClient(TestServer(_make_app(state))) as client:
                resp = await client.post("/api/chat/sessions/s1/regenerate")
                assert resp.status == 200
                await asyncio.sleep(0)

        assert len(ran) == 1 and ran[0][0] == "hi"
        assert "regenerated the previous response" in ran[0][1], "classic path keeps the hint"
        assert [v["content"] for v in stashed] == ["hello v1"], "real answers are stashed"

    @pytest.mark.asyncio
    async def test_the_file_keeps_the_failed_try_until_the_new_one_shows_something(
        self, tmp_path, monkeypatch
    ):
        """A gateway killed right after a Retry used to leave the question alone in the file: the
        failed try was taken out of it before the new one had written a word.

        Closest test: ``test_failed_first_turn_retries_instead_of_400``, which looks at the chat in
        memory once the Retry was taken, never at its file while the new try runs."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("user", "hi")
        session.append("tool", "read_file", "msg msg-tool", meta=_READ)
        session.append("error", "Provider error: HTTP 500")
        session.drain()
        in_the_file: list[list[tuple[str, str]]] = []

        async def _new_try(_state, _session, _user_msg, **kw):
            state._flush_dirty_sessions()
            in_the_file.append(_file_rows(state))
            session.append("error", "Provider error: HTTP 503")
            state._flush_dirty_sessions()
            in_the_file.append(_file_rows(state))
            session.append("notice", "One line more")
            state._flush_dirty_sessions()
            in_the_file.append(_file_rows(state))

        await _regenerate(state, _new_try)

        waiting, shown, later = in_the_file
        asked = ("user", "hi")
        assert waiting == [asked, ("tool", "read_file"), ("error", "Provider error: HTTP 500")]
        assert shown == [asked, ("error", "Provider error: HTTP 503")], "a shorter file is written"
        assert later == [*shown, ("notice", "One line more")]

    @pytest.mark.asyncio
    async def test_the_file_keeps_an_answer_until_the_new_one_holds_it_as_a_version(
        self, tmp_path, monkeypatch
    ):
        """The versions of a regenerated answer wait in memory until the new answer takes them, so
        a step the new one made is not enough to let the old answer go.

        Closest test: ``test_classic_regenerate_still_stashes_variant_and_hints``, which sees the
        old answer kept in memory, where a killed gateway loses it."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("user", "hi")
        session.append("assistant", "hello v1")
        session.drain()
        in_the_file: list[list[tuple[str, str]]] = []

        async def _new_answer(_state, _session, _user_msg, **kw):
            session.append("tool", "read_file", "msg msg-tool", meta=_READ)
            state._flush_dirty_sessions()
            in_the_file.append(_file_rows(state))
            session._pending_variants = []
            session.append("assistant", "hello v2")
            state._flush_dirty_sessions()
            in_the_file.append(_file_rows(state))

        await _regenerate(state, _new_answer)

        asked, step = ("user", "hi"), ("tool", "read_file")
        assert in_the_file == [
            [asked, ("assistant", "hello v1"), step],
            [asked, step, ("assistant", "hello v2")],
        ]

    @pytest.mark.asyncio
    async def test_a_retry_that_writes_nothing_gives_the_failed_try_back(
        self, tmp_path, monkeypatch
    ):
        """Closest test: ``test_the_file_keeps_the_failed_try_until_the_new_one_shows_something``,
        whose new try does write, so the failed one goes for good."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("user", "hi")
        session.append("error", "Provider error: HTTP 500")
        session.drain()

        async def _nothing(_state, _session, _user_msg, **kw):
            chat_phase.begin(state, session)
            chat_phase.end(state, session)

        await _regenerate(state, _nothing)
        state._flush_dirty_sessions()

        kept = [("user", "hi"), ("error", "Provider error: HTTP 500")]
        assert [(m["role"], m["content"]) for m in session.messages] == kept
        assert _file_rows(state) == kept

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "shown",
        [
            ("assistant", "Here it is."),
            ("tool", "list_dir"),
            ("error", "Provider error: HTTP 503"),
        ],
        ids=["text", "a tool card", "an error"],
    )
    async def test_a_retry_that_ends_before_the_next_save_brings_no_failed_try_back(
        self, tmp_path, monkeypatch, shown
    ):
        """The file still holds the failed try when the new one ends between two saves. The chat
        must not take it back then: the old error would stand beside the new answer.

        Closest test: ``test_a_retry_that_writes_nothing_gives_the_failed_try_back``, whose new try
        shows nothing, so the failed one belongs back."""
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("user", "hi")
        session.append("error", "Provider error: HTTP 500")
        session.drain()

        async def _new_try(_state, _session, _user_msg, **kw):
            chat_phase.begin(state, session)
            role, content = shown
            session.append(role, content)
            chat_phase.end(state, session)

        await _regenerate(state, _new_try)

        only_the_new = [("user", "hi"), shown]
        assert [(m["role"], m["content"]) for m in session.messages] == only_the_new
        state._flush_dirty_sessions()
        assert _file_rows(state) == only_the_new

    @pytest.mark.asyncio
    async def test_error_with_no_preceding_user_still_400s(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("error", "startup failure")
        session.drain()

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/sessions/s1/regenerate")
            assert resp.status == 400

    @pytest.mark.asyncio
    async def test_no_answer_shaped_turn_still_400s(self, tmp_path, monkeypatch):
        monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
        state = _make_state(tmp_path)
        session = state.get_or_create_session("s1")
        session.append("system", "only a line of the chat's own")
        session.drain()

        async with TestClient(TestServer(_make_app(state))) as client:
            resp = await client.post("/api/chat/sessions/s1/regenerate")
            assert resp.status == 400
