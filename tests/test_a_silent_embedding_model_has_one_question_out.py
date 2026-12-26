"""An embedding model that does not answer is asked one question at a time.

A turn's skill match, its tool ranking, a send's routing and a memory search each wait for the
embedding model only so long (``embed_within``), and go on without it. The call each left behind
ran on until the model's own deadline, half a minute or more, in a thread of its own. A model that
stayed silent got one more of them with every turn and every search, and each made its turn wait
out its time again.

Now the first call that ran out is the only one out: until it ends the model is not asked again. A
caller with more time waits for it that long first, so a slow model still answers those that can
wait. The model here answers when the test lets it, so nothing is told by a clock.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator

import pytest
from fakes import held_workers

from personalclaw.embedding_providers import base
from personalclaw.embedding_providers.base import Embedded, embed_within

pytestmark = pytest.mark.quick

RAN_OUT = Embedded(None, timed_out=True)
#: Longer than any test may take: a call that waited this long would be seen as a hang.
LONG = 60.0


class _Silent:
    """A model that answers nothing until it is let go, and what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.let_go = threading.Event()

    def one(self, text: str) -> list[float]:
        self.asked.append(text)
        self.let_go.wait(LONG)
        return [1.0]


@pytest.fixture
def silent(monkeypatch) -> Iterator[_Silent]:
    monkeypatch.setattr(base, "_late", {})
    model = _Silent()
    with held_workers():
        yield model
        model.let_go.set()


def test_a_model_with_a_question_out_is_not_asked_another(silent):
    """🔴 Red before: each question went to the model, and waited out its own time.

    Closest test: ``test_a_turn_does_not_wait_out_an_embedding_server_that_does_not_answer``, about
    one question alone."""
    first = embed_within(silent.one, "the lease", within=0.05, model="local:small")
    then = [
        embed_within(silent.one, text, within=0.05, model="local:small")
        for text in ("the garden", "the shed")
    ]

    assert [first, *then] == [RAN_OUT] * 3
    assert silent.asked == ["the lease"]


def test_a_caller_with_more_time_waits_for_the_late_answer_and_then_asks(silent, monkeypatch):
    """A model that always needs longer than a skill match waits runs out on one every turn. The
    memory search that comes after it has the time, and would go by words on every turn.

    Closest test: ``test_a_model_with_a_question_out_is_not_asked_another``, whose callers all have
    the same time."""
    waited = base.wait

    def answers_meanwhile(calls, timeout):
        silent.let_go.set()
        return waited(calls, timeout)

    monkeypatch.setattr(base, "wait", answers_meanwhile)
    first = embed_within(silent.one, "the lease", within=0.05, model="local:small")
    then = embed_within(silent.one, "the garden", within=LONG, model="local:small")

    assert (first, then) == (RAN_OUT, Embedded([1.0]))
    assert silent.asked == ["the lease", "the garden"]


def test_the_wait_for_a_late_answer_counts_from_when_it_was_asked(silent, monkeypatch):
    """So a silent model costs a turn the longest of its waits once, not one after the other.

    Closest test: ``test_a_caller_with_more_time_waits_for_the_late_answer_and_then_asks``, whose
    model answers."""
    waits: list[float] = []
    monkeypatch.setattr(base, "wait", lambda _calls, timeout: waits.append(timeout))
    embed_within(silent.one, "the lease", within=0.05, model="local:small")
    call, asked = base._late["local:small"]
    base._late["local:small"] = (call, asked - 2 * LONG)

    then = embed_within(silent.one, "the garden", within=LONG, model="local:small")

    assert (then, waits) == (RAN_OUT, [0.0]), "it was asked longer ago than this one can wait"
    assert silent.asked == ["the lease"]


def test_it_is_asked_again_once_that_one_has_ended(silent):
    """Closest test: ``test_a_model_with_a_question_out_is_not_asked_another``, where it has not."""
    embed_within(silent.one, "the lease", within=0.05, model="local:small")
    silent.let_go.set()
    base._late["local:small"][0].result(timeout=LONG)

    again = embed_within(silent.one, "the garden", within=LONG, model="local:small")

    assert again == Embedded([1.0])
    assert silent.asked == ["the lease", "the garden"]


def test_another_model_is_asked_meanwhile(silent):
    """Closest test: ``test_a_model_with_a_question_out_is_not_asked_another``, about one model."""
    embed_within(silent.one, "the lease", within=0.05, model="local:small")

    assert embed_within(lambda _t: [2.0], "the lease", within=LONG, model="cloud:large") == (
        Embedded([2.0])
    )


def test_a_model_that_fails_in_time_leaves_nothing_out(silent):
    """Closest test: ``test_it_is_asked_again_once_that_one_has_ended``, whose first one ran out."""

    def fails(_text: str) -> list[float]:
        raise OSError("connection refused")

    assert embed_within(fails, "the lease", within=LONG, model="local:small") == Embedded(None)
    assert base._late == {}
