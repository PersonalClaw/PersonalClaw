"""Regenerate asks the question that started the answer, and what was added while it ran with it.

A message sent into a running turn is a user's row in the middle of that turn's answer. Regenerate
walked back to the latest user's row and took it for the start: it kept the first half of the old
answer, and asked the added message alone. Switching between an answer's versions stopped at the
same row, and left half of the other version in the chat.

Now both ask which row starts a turn (``turn_source.starts_a_turn``). What was added is never lost
with the answer it was added to: it stays in the chat after the question, and is asked again.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_regenerate_retries_failed_turns import _file_rows, _regenerate

from personalclaw.dashboard import chat_phase
from personalclaw.turn_source import STEERED

pytestmark = [pytest.mark.quick, pytest.mark.asyncio]

ASKED = ("user", "Which parser tests fail on main?")
ADDED = ("user", "Only look in the src folder.")
ANSWER = [ASKED, ("assistant", "Looking."), ADDED, ("assistant", "Two of them fail.")]


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A chat whose one answer had a message sent into it, and the state that holds it."""
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    session = state.get_or_create_session("s1")
    for role, content in ANSWER:
        meta = {"meta": {STEERED: True}} if (role, content) == ADDED else {}
        session.append(role, content, **meta)
    session.drain()
    return state, session


def _rows(session) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in session.messages]


async def test_regenerate_asks_the_question_and_what_was_added_to_it(chat):
    """🔴 Red before: "Only look in the src folder." was asked, and "Looking." stayed.

    Closest test: ``test_classic_regenerate_still_stashes_variant_and_hints``, whose turn nothing
    was sent into."""
    state, session = chat
    asked: list[tuple[str, list[str]]] = []
    versions: list[str] = []
    in_the_file: list[list[tuple[str, str]]] = []

    async def _again(_state, _session, message, *, steered=(), **_kw):
        asked.append((message, list(steered)))
        versions.extend(v["content"] for v in session._pending_variants)
        state._flush_dirty_sessions()
        in_the_file.append(_file_rows(state))

    await _regenerate(state, _again)

    assert asked == [(ASKED[1], [ADDED[1]])]
    assert _rows(session) == [ASKED, ADDED]
    assert versions == ["Looking.\n\nTwo of them fail."], "the old answer is kept whole"
    assert in_the_file == [ANSWER], "until the new one shows something, each row once"


async def test_what_was_added_to_a_later_question_is_asked_with_that_one(chat):
    """A later question was stopped before its answer had a word, so it is the one asked again,
    with what was sent into its turn. The answer before it stays, and what was added to that.

    Closest test: ``test_regenerate_asks_the_question_and_what_was_added_to_it``, whose chat ends
    on the answer."""
    state, session = chat
    later, added = ("user", "And on the release branch?"), ("user", "Skip the slow ones.")
    session.append(*later)
    session.append(*added, meta={STEERED: True})
    session.drain()
    asked: list[tuple[str, list[str]]] = []

    async def _again(_state, _session, message, *, steered=(), **_kw):
        asked.append((message, list(steered)))

    await _regenerate(state, _again)

    assert asked == [(later[1], [added[1]])]
    assert _rows(session) == [*ANSWER, later, added]


async def test_a_regenerate_that_writes_nothing_puts_what_was_added_back_in_its_place(chat):
    """Closest test: ``test_a_retry_that_writes_nothing_gives_the_failed_try_back``, whose try had
    nothing sent into it."""
    state, session = chat

    async def _nothing(_state, _session, _message, **_kw):
        chat_phase.begin(state, session)
        chat_phase.end(state, session)

    await _regenerate(state, _nothing)

    assert _rows(session) == ANSWER


async def test_switching_versions_swaps_the_whole_answer_and_keeps_what_was_added(chat):
    """🔴 Red before: "Two of them fail." stayed under the other version. The version switched to is
    one that kept its text alone, so it holds no message of anyone's.

    Closest test: ``test_switching_a_version_swaps_the_whole_answer.py``, whose answers are the
    agent's own rows from start to end."""
    state, session = chat
    earlier = {"content": "None of them fail.", "ts": "t0"}
    session.messages[1].update(variants=[earlier, {"content": "Looking."}], variant_idx=1)

    async with TestClient(TestServer(_make_app(state))) as client:
        shown = []
        for index in (0, 1):
            switched = await client.post(
                "/api/chat/sessions/s1/switch-variant", json={"index": index}
            )
            assert switched.status == 200, await switched.text()
            shown.append(_rows(session))

    assert shown == [[ASKED, ADDED, ("assistant", "None of them fail.")], ANSWER]
