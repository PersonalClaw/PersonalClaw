"""After a Retry, every page of the chat shows the failed try until the new one shows something.

The page Retry was pressed on lost the failed try and its error at once, and so did one that was
reloaded then, while a second window kept them: the new answer grew beneath the old error there.
Now each of them shows the failed try until the new one's first word, step or error, and is then
told once that it went (``attempt_replaced``).

Each case serves the chat as a page that opens or reloads at that moment is served it.
"""

from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app, _make_state
from test_regenerate_retries_failed_turns import _READ, _regenerate

from personalclaw.dashboard import chat_phase
from personalclaw.turn_source import STEERED

pytestmark = [pytest.mark.quick, pytest.mark.asyncio]

ASKED = ("user", "When does the lease end?")
STEP = ("tool", "read_file")
ADDED = ("user", "The one on the garden.")
FAILED = ("error", "Provider error: HTTP 500")
GOOD = ("assistant", "It ends in March.")


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A state, its chat, and what the chat's open pages are told of a try that went."""
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    told: list[dict] = []
    state.broadcast_ws = lambda kind, data=None: (
        told.append(data) if kind == "attempt_replaced" else None
    )
    return state, state.get_or_create_session("s1"), told


def _write(session, *rows: tuple[str, str]) -> None:
    for role, content in rows:
        meta = _READ if role == "tool" else {STEERED: True} if (role, content) == ADDED else None
        session.append(role, content, meta=meta)
    session.drain()


async def _page(state) -> list[tuple[str, str]]:
    async with TestClient(TestServer(_make_app(state))) as client:
        served = await (await client.get("/api/chat/sessions/s1")).json()
    return [(m["role"], m["content"]) for m in served["messages"]]


@pytest.mark.parametrize("first", ["word", "step", "error"])
async def test_the_failed_try_goes_as_the_new_one_shows_its_first(chat, first):
    """🔴 Red before: the page served the question and what was added to it, no error.

    Closest test: ``test_the_file_keeps_the_failed_try_until_the_new_one_shows_something``, about
    the chat's file."""
    state, session, told = chat
    _write(session, ASKED, STEP, ADDED, FAILED)
    pages: list[list[tuple[str, str]]] = []

    async def _new_try(*_a, **_kw):
        chat_phase.begin(state, session)
        pages.append(await _page(state))
        assert told == [], "it went before the new try showed anything"
        if first == "word":
            chat_phase.writing(state, session)
            session.stream_chunk("It ends ")
            session.stream_chunk("in March.")
        elif first == "step":
            chat_phase.step(state, session, "list_dir", "")
            session.append("tool", "list_dir", "msg msg-tool", meta={"tool_call_id": "c2"})
        else:
            session.append("error", "Provider error: HTTP 503")
            chat_phase.ended(session, "error")
            chat_phase.end(state, session)
        pages.append(await _page(state))

    await _regenerate(state, _new_try)

    before, after = pages
    assert before == [ASKED, STEP, ADDED, FAILED]
    assert after[:2] == [ASKED, ADDED] and len(after) == 3, after
    assert after[2] != FAILED
    assert told == [{"session": "s1"}]


async def test_a_try_that_shows_nothing_leaves_the_failed_one_where_it_was(chat):
    """Closest test: ``test_a_retry_that_writes_nothing_gives_the_failed_try_back``, about the chat
    and its file."""
    state, session, told = chat
    _write(session, ASKED, FAILED)

    async def _nothing(*_a, **_kw):
        chat_phase.begin(state, session)
        chat_phase.end(state, session)

    await _regenerate(state, _nothing)

    assert await _page(state) == [ASKED, FAILED]
    assert told == []


async def test_an_answer_being_regenerated_leaves_the_page_at_once(chat):
    """Its versions say that it is kept, and beside the new one it would read as the new answer.

    Closest test: ``test_the_failed_try_goes_as_the_new_one_shows_its_first``, whose try failed."""
    state, session, told = chat
    _write(session, ASKED, GOOD)
    pages: list[list[tuple[str, str]]] = []

    async def _new_answer(*_a, **_kw):
        chat_phase.begin(state, session)
        pages.append(await _page(state))
        chat_phase.writing(state, session)

    await _regenerate(state, _new_answer)

    assert pages == [[ASKED]]
    assert told == []
