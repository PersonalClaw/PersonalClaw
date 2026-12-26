"""A Regenerate that fails leaves the answer it was to replace.

Regenerate takes the answer out of the chat and keeps it as a version for the new one, which takes
the versions with its first words. A new try that never wrote a word, its model refused or stopped
after a step, took none, and the good answer was gone for good: the chat held the question and an
error. One that wrote something and then failed held the versions, until Retry threw the failed
try away with them.

Now the answer comes back when nothing took its place, with why the new one failed below it, and a
Retry hands the versions on. Each case ends the turn where a turn ends (``chat_phase.end``).
"""

from __future__ import annotations

import asyncio
from unittest.mock import MagicMock

import pytest
from chat_test_helpers import _make_state
from test_regenerate_retries_failed_turns import _READ, _file_rows, _regenerate

from personalclaw.dashboard import chat_phase, replaced_attempt
from personalclaw.turn_row_words import is_for_the_person

pytestmark = [pytest.mark.quick, pytest.mark.asyncio]

ASKED = ("user", "When does the lease end?")
GOOD = ("assistant", "It ends in March.")
WHY = "The model did not answer: HTTP 503."
KEPT = ("notice", f"{replaced_attempt.KEPT} {WHY}")
STEP = ("tool", "read_file")


@pytest.fixture
def chat(tmp_path, monkeypatch):
    """A chat with a good answer, and the state that holds it."""
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)
    state = _make_state(tmp_path)
    state.broadcast_ws = MagicMock()
    session = state.get_or_create_session("s1")
    for role, content in (ASKED, GOOD):
        session.append(role, content)
    session.drain()
    return state, session


def _rows(session) -> list[tuple[str, str]]:
    return [(m["role"], m["content"]) for m in session.messages]


def _try(
    state,
    session,
    *shown: tuple[str, str],
    outcome: str = "error",
    start=chat_phase.begin,
    saved: bool = False,
):
    """A new try that writes *shown* and ends; *saved* when the chat is saved in between. Its first
    words take the versions, as a turn's do."""

    async def run(*_a, **_kw):
        start(state, session)
        for role, content in shown:
            session.append(role, content, meta=_READ if role == "tool" else None)
            if role == "assistant" and session._pending_variants:
                versions = [*session._pending_variants, {"content": content}]
                session.messages[-1].update(variants=versions, variant_idx=len(versions) - 1)
                session._pending_variants = []
        if saved:
            state._flush_dirty_sessions()
        chat_phase.ended(session, outcome)
        chat_phase.end(state, session)

    return run


@pytest.mark.parametrize("steps", [[], [STEP]], ids=["at once", "after a step"])
async def test_a_try_that_fails_without_a_word_gives_the_answer_back(chat, steps):
    """🔴 Red before: the chat held the question and the error. What the new try did stays in the
    chat, below the answer, and every open page is told to read the chat again.

    Closest test: ``test_a_retry_that_writes_nothing_gives_the_failed_try_back``, whose new try
    shows nothing at all, not even its error."""
    state, session = chat

    await _regenerate(state, _try(state, session, *steps, ("error", WHY)))
    state._flush_dirty_sessions()

    assert _rows(session) == [ASKED, GOOD, *steps, KEPT]
    assert _file_rows(state) == [ASKED, GOOD, *steps, KEPT]
    assert is_for_the_person(session.messages[-1]), "no model reads it, as none read the error"
    told = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0].endswith("_switch")]
    assert [(t["content"], t["whole"]) for t in told] == [(GOOD[1], True)]


async def test_a_try_you_stop_before_a_word_gives_the_answer_back(chat):
    """Closest test: ``test_a_try_that_fails_without_a_word_gives_the_answer_back``, which ends on
    an error to tell of."""
    state, session = chat

    await _regenerate(state, _try(state, session, STEP, outcome="stopped"))

    assert _rows(session) == [ASKED, GOOD, STEP]


async def test_a_retry_of_a_try_that_failed_in_the_middle_hands_the_versions_on(chat):
    """🔴 Red before: the failed try held the good answer as a version, and Retry deleted both.

    Closest test: ``test_a_try_that_fails_without_a_word_gives_the_answer_back``, whose try never
    took the versions."""
    state, session = chat
    await _regenerate(state, _try(state, session, ("assistant", "It ends in"), ("error", WHY)))
    assert _rows(session) == [ASKED, ("assistant", "It ends in"), ("error", WHY)]

    new = ("assistant", "In March, on the 31st.")
    await _regenerate(state, _try(state, session, new, outcome="complete"))

    assert _rows(session) == [ASKED, new]
    assert [v["content"] for v in session.messages[-1]["variants"]] == [GOOD[1], new[1]]


@pytest.mark.parametrize("steps", [[], [STEP]], ids=["at once", "after a step"])
async def test_a_retry_that_fails_without_a_word_leaves_one_error(chat, steps):
    """🔴 Red before: the failed try came back for the versions it holds, and its error with it. The
    chat held both errors, and no open page was told to read it again. A save before the turn is
    over writes both, and the one after it lets the old one go.

    Closest test: ``test_a_try_that_fails_without_a_word_gives_the_answer_back``, whose try before
    had not failed."""
    state, session = chat
    broken = ("assistant", "It ends in")
    await _regenerate(state, _try(state, session, broken, ("error", "HTTP 500")))
    state._flush_dirty_sessions()
    state.broadcast_ws.reset_mock()

    await _regenerate(state, _try(state, session, *steps, ("error", WHY), saved=True))
    state._flush_dirty_sessions()

    assert _rows(session) == [ASKED, broken, *steps, ("error", WHY)]
    assert _file_rows(state) == [ASKED, broken, *steps, ("error", WHY)]
    assert [v["content"] for v in session.messages[1]["variants"]] == [GOOD[1], broken[1]]
    told = [c.args[1] for c in state.broadcast_ws.call_args_list if c.args[0].endswith("_switch")]
    assert [(t["content"], t["whole"]) for t in told] == [(broken[1], True)]


async def test_a_try_that_is_sent_again_on_its_own_still_takes_the_versions(chat):
    """🔴 Red before: they were dropped when the first run of the turn ended, which was only sent
    again, so the answer of its second run stood alone.

    Closest test: ``test_a_retry_of_a_try_that_failed_in_the_middle_hands_the_versions_on``, whose
    Retry a person pressed."""
    state, session = chat
    new = ("assistant", "In March, on the 31st.")
    second = _try(state, session, new, outcome="complete", start=chat_phase.take_up)

    async def later() -> None:
        await asyncio.sleep(0.01)  # past the end of the first run
        await second()

    async def lost(*_a, **_kw) -> None:
        chat_phase.begin(state, session)
        chat_phase.ended(session, "error")
        session.task = asyncio.create_task(later())
        chat_phase.carry_on(state, session, session.task)

    await _regenerate(state, lost)
    await session.task

    assert _rows(session) == [ASKED, new]
    assert [v["content"] for v in session.messages[-1]["variants"]] == [GOOD[1], new[1]]


async def test_an_answer_that_takes_its_place_keeps_it_as_a_version_and_no_more(chat):
    """The control. Closest test: ``test_classic_regenerate_still_stashes_variant_and_hints``, whose
    new try writes nothing and never ends."""
    state, session = chat
    new = ("assistant", "In March, on the 31st.")

    await _regenerate(state, _try(state, session, STEP, new, outcome="complete"))

    assert _rows(session) == [ASKED, STEP, new]
    assert [v["content"] for v in session.messages[-1]["variants"]] == [GOOD[1], new[1]]
