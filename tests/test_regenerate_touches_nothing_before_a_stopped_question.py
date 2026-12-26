"""Regenerate runs the last turn again, and touches nothing in front of it.

A reply stopped before its first word leaves the message that started it with no answer and no
error behind it: at most the steps it had made, and the Stop card. Regenerate looked for the last
answer, which was the one to the question before. It deleted the stopped question, asked the older
one again, and kept its good answer as no more than a version of the new one. The page offers
Regenerate once a turn has made a step or a skill joined it.

The gateway holds the rule, not the page alone, since a page opened before an update still sends the
same request. Each case is a chat as the stop left it, and as a second gateway over the same home
reads it from its file.
"""

from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _api_app, _make_state
from test_a_failed_try_stays_on_the_page_until_the_new_one_shows import _page
from test_regenerate_retries_failed_turns import _READ, _file_rows, _regenerate

from personalclaw.dashboard import chat_phase
from personalclaw.dashboard.chat import api_chat_session_edit_resend
from personalclaw.turn_source import STEERED

# closest: tests/test_regenerate_retries_failed_turns.py; not extended because every chat there ends in an answer or an error, and here each is also read again from its file  # noqa: E501
pytestmark = [pytest.mark.quick, pytest.mark.asyncio]

ASKED = ("user", "When does the lease end?")
GOOD = ("assistant", "It ends in March.\n\n- the 31st, at noon")
STOPPED = ("user", "And what does it say about pets?")
STEP = ("tool", "read_file")
WHY = ("error", "The model did not answer: HTTP 503.")
SKILLS = {"skills_used": [{"name": "lease-reader", "state": "admitted"}]}
CARD = json.dumps({"kind": "stop_event", "id": "stop-1", "state": "stopped", "outcome": "stopped"})

both_ways = pytest.mark.parametrize("loaded", [False, True], ids=["live", "loaded again"])


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
    return tmp_path


def _chat(home, before, start=STOPPED, *, step=False, skill=False, error=False, loaded=False):
    """The state of a gateway whose chat holds *before*, and then the row *start* of a turn that
    ended before its first word: after a *step*, with a *skill* joined, in an *error* or by a Stop.
    As it was left, or *loaded* by the next gateway."""
    state = _make_state(home)
    session = state.get_or_create_session("s1")
    for minute, (role, content) in enumerate(before):
        session.append(role, content)
        session.messages[-1]["ts"] = f"2026-03-02T09:0{minute}:00+00:00"
    session.append(*start, meta=dict(SKILLS) if skill else None)
    if step:
        session.append(*STEP, "msg msg-tool", meta=dict(_READ))
    if error:
        session.append(*WHY, "msg msg-err")
    else:
        session.append("system", CARD, CARD)
    session.drain()
    if loaded:
        state._flush_dirty_sessions()
        state = _make_state(home)
        assert state.get_or_create_session("s1").messages, "the chat did not come back"
    return state


def _rows(state) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in state.get_or_create_session("s1").messages]


def _words(rows: list[tuple[str, str]]) -> list[tuple[str, str]]:
    return [row for row in rows if row[0] not in ("system", "tool")]


async def _asked_again(state) -> list[tuple[str, str, int]]:
    """Press Regenerate: what is asked, what the model is told of an earlier answer, and how many
    versions of one wait for the new reply. The file holds the old words until that shows some."""
    asked: list[tuple[str, str, int]] = []
    held = _rows(state)

    async def _again(_state, session, message, *, regenerate_hint="", **_kw):
        asked.append((message, regenerate_hint, len(session._pending_variants)))
        state._flush_dirty_sessions()
        assert _words(_file_rows(state)) == _words(held), "a gateway killed now would lose words"

    await _regenerate(state, _again)
    return asked


@both_ways
@pytest.mark.parametrize("skill", [False, True], ids=["no skill", "a skill"])
@pytest.mark.parametrize("step", [False, True], ids=["at once", "after a file was read"])
async def test_a_stopped_question_is_asked_again_and_the_answer_before_it_stays(
    home, step, skill, loaded
):
    """🔴 Red before: the chat held the first question alone, and it was the one asked again."""
    state = _chat(home, [ASKED, GOOD], step=step, skill=skill, loaded=loaded)

    asked = await _asked_again(state)

    assert _rows(state) == [ASKED, GOOD, STOPPED], "words in front of the question were touched"
    assert asked == [(STOPPED[1], "", 0)], "it was not asked as a question nothing answered"


@both_ways
@pytest.mark.parametrize("role", ["inject", "subagent", "nudge"])
async def test_a_turn_no_person_started_is_run_again_itself(home, role, loaded):
    """An automation's turn, the one a helper's report started, and a loop's round. 🔴 Red before:
    each was deleted, and the question above it was asked again."""
    start = (role, "The nightly backup finished. Say what it copied.")
    state = _chat(home, [ASKED, GOOD], start, step=True, loaded=loaded)

    asked = await _asked_again(state)

    assert _rows(state) == [ASKED, GOOD, start], "words in front of its start were touched"
    assert asked == [(start[1], "", 0)]


@both_ways
async def test_the_very_first_question_of_a_chat_is_asked_again(home, loaded):
    """🔴 Red before: "no assistant message to regenerate", under a button that offered it."""
    state = _chat(home, [], step=True, loaded=loaded)

    asked = await _asked_again(state)

    assert _rows(state) == [STOPPED]
    assert asked == [(STOPPED[1], "", 0)]


@both_ways
async def test_an_error_in_place_of_the_answer_is_retried_as_before(home, loaded):
    """The control: this one always found its own question."""
    state = _chat(home, [ASKED, GOOD], step=True, error=True, loaded=loaded)

    asked = await _asked_again(state)

    assert _rows(state) == [ASKED, GOOD, STOPPED]
    assert asked == [(STOPPED[1], "", 0)]


@both_ways
async def test_two_stopped_questions_lose_neither(home, loaded):
    """The first of them has no answer either. Only the last one is asked again."""
    first = ("user", "Who signed it?")
    state = _chat(home, [ASKED, GOOD, first], loaded=loaded)

    asked = await _asked_again(state)

    assert _rows(state) == [ASKED, GOOD, first, STOPPED]
    assert asked == [(STOPPED[1], "", 0)]


async def test_what_was_added_to_a_half_answer_starts_no_turn_of_its_own(home):
    """The answer it was sent into had words, so that answer is the one replaced, and is kept as a
    version. What was added stays, and is asked again with the question."""
    state = _make_state(home)
    session = state.get_or_create_session("s1")
    added = ("user", "Only the first page.")
    session.append(*ASKED)
    session.append("assistant", "It ends in")
    session.append(*added, meta={STEERED: True})
    session.append("system", CARD, CARD)
    session.drain()

    ((message, told, versions),) = await _asked_again(state)

    assert _rows(state) == [ASKED, added]
    assert (message, versions) == (ASKED[1], 1), "the half answer was thrown away"
    assert told, "the model is not told that it answered before"


async def test_its_steps_stay_on_the_page_until_the_new_try_shows_something(home):
    """As a failed try's do: a page that opens or reloads meanwhile still shows what was done."""
    state = _chat(home, [ASKED, GOOD], step=True)
    session = state.get_or_create_session("s1")
    pages: list[list[tuple[str, str]]] = []

    async def _again(*_a, **_kw):
        chat_phase.begin(state, session)
        pages.append([row for row in await _page(state) if row[0] != "system"])
        chat_phase.writing(state, session)
        pages.append([row for row in await _page(state) if row[0] != "system"])

    await _regenerate(state, _again)

    waiting, writing = pages
    assert waiting == [ASKED, GOOD, STOPPED, STEP], "its steps left the page at once"
    assert writing == [ASKED, GOOD, STOPPED]


@both_ways
async def test_a_stopped_question_edited_and_sent_again_keeps_the_answer_before_it(
    home, monkeypatch, loaded
):
    """Edit finds the question by its own row's time, so it never had Regenerate's mistake."""
    edited, sent = ("user", "And what does it say about dogs?"), []
    state = _chat(home, [ASKED, GOOD], step=True, loaded=loaded)
    session = state.get_or_create_session("s1")

    async def _send(_state, _session, message, **_kw):
        sent.append(message)

    monkeypatch.setattr("personalclaw.dashboard.chat_regenerate.run_chat", _send)
    app = _api_app(state)
    app.router.add_post("/api/chat/sessions/{session}/edit-resend", api_chat_session_edit_resend)
    asked = {"content": edited[1], "ts": session.messages[2]["ts"]}
    async with TestClient(TestServer(app)) as client:
        resp = await client.post("/api/chat/sessions/s1/edit-resend", json=asked)
        assert resp.status == 200, await resp.text()
        await session.task

    assert _rows(state) == [ASKED, GOOD, edited], "the edit touched words in front of the question"
    assert sent == [edited[1]]


@both_ways
async def test_the_files_of_a_stopped_question_go_along(home, loaded):
    """The turn reads its files off the question's row, so the row itself has to stay as it was."""
    state = _make_state(home)
    session = state.get_or_create_session("s1")
    session.append(*STOPPED, meta={"files": ["uploads/lease.pdf"]})
    session.append("system", CARD, CARD)
    session.drain()
    if loaded:
        state._flush_dirty_sessions()
        state = _make_state(home)
        state.get_or_create_session("s1")

    await _asked_again(state)

    (row,) = state.get_or_create_session("s1").messages
    assert row["meta"]["files"] == ["uploads/lease.pdf"], "its file was lost"
