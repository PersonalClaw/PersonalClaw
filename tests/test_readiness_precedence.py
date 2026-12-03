"""Several facts about one subject resolve by one fixed order: the owner reads the first step.

A subject can be switched off and signed out at once, or failing three ways.
``capability_readiness`` answers the first state in the contract's order (§7.3), with that fact's
reason and action: the owner's own choices and absence first, then what this computer cannot do,
then what the owner sets up in the order it is done, then failures, limits and the two measurement
states. Facts of the winning state keep the first one's reason, "and N more". A reason is one
masked sentence, and empty for ready.
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any

import pytest
from readiness_rows import Board, display_mask, fresh_module, readiness

pytestmark = pytest.mark.quick


#: The contract's order (§7.3), first wins.
CONTRACT_ORDER = (
    "withdrawn",
    "switched_off",
    "waiting_for_allow",
    "not_installed",
    "unavailable",
    "needs_prerequisite",
    "needs_setup",
    "needs_sign_in",
    "needs_access",
    "stopped",
    "failed",
    "exhausted",
    "unknown",
    "checking",
    "ready",
)


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A registry, a frame sender and a memory of this test's own."""
    yield from fresh_module(monkeypatch)


def _answer(facts: list[Any], *, subject: str = "mcp:notes", mask: Any = None) -> Any:
    rd = readiness()
    board = Board(facts={subject.partition(":")[2].partition("/")[0]: ("notes", facts)})
    kind = subject.partition(":")[0]
    rd.register_producer(kind, board.producer, mask=mask or display_mask())
    return rd.capability_readiness(subject)


def test_the_order_is_the_contracts_and_holds_every_state_once():
    rd = readiness()
    assert rd.PRECEDENCE == CONTRACT_ORDER
    assert sorted(rd.PRECEDENCE) == sorted(rd.STATES)


def test_every_pair_of_states_resolves_to_the_one_earlier_in_the_order():
    rd = readiness()
    wrong = []
    for first, second in itertools.permutations(rd.STATES, 2):
        rd._PRODUCERS.clear()
        rd._SINCE.clear()
        facts = [
            rd.Fact(state=first, reason=f"First is {first}."),
            rd.Fact(state=second, reason=f"Second is {second}."),
        ]
        answer = _answer(facts)
        winner = min(first, second, key=CONTRACT_ORDER.index)
        reason = (
            "" if winner == "ready" else f"{'First' if winner == first else 'Second'} is {winner}."
        )
        if (answer.state, answer.reason, answer.action.kind) != (
            winner,
            reason,
            rd.DEFAULT_ACTION[winner],
        ):
            wrong.append(f"{first} + {second} -> {answer.state} ({answer.reason!r})")
    assert wrong == []


def test_facts_of_the_winning_state_keep_the_first_reason_and_say_how_many_more():
    rd = readiness()
    answer = _answer(
        [
            rd.Fact(state="exhausted", reason="Its quota is used up."),
            rd.Fact(state="needs_setup", reason="Its URL is not set."),
            rd.Fact(state="needs_setup", reason="Its region is not set."),
            rd.Fact(state="needs_setup", reason="Its project is not set."),
        ]
    )
    assert (answer.state, answer.reason) == ("needs_setup", "Its URL is not set and 2 more.")
    rd._PRODUCERS.clear()
    one_more = _answer([rd.Fact(state="failed", reason="It exited"), rd.Fact(state="failed")])
    assert one_more.reason == "It exited and 1 more"


def test_no_fact_is_ready_with_no_reason_and_no_action():
    rd = readiness()
    answer = _answer([])
    assert answer.to_dict() == {
        "subject": "mcp:notes",
        "label": "notes",
        "state": "ready",
        "reason": "",
        "action": {"kind": "none", "label": "", "where": "", "until": ""},
        "since": answer.since,
    }
    rd._PRODUCERS.clear()
    assert _answer([rd.Fact(state="ready", reason="It answered in 3 ms.")]).reason == ""


def test_the_winning_facts_action_label_place_and_time_are_kept():
    rd = readiness()
    answer = _answer(
        [
            rd.Fact(
                state="needs_prerequisite",
                reason="The program ffmpeg is not on this computer.",
                action="install",
                label="Install ffmpeg",
            ),
            rd.Fact(state="failed", reason="It exited."),
        ]
    )
    assert answer.action == rd.Action(
        kind="install", label="Install ffmpeg", where="#/tools/mcp/notes"
    )
    rd._PRODUCERS.clear()
    spent = _answer(
        [
            rd.Fact(
                state="exhausted",
                reason="Today's spend cap is reached.",
                until="2026-12-01T08:00:00+00:00",
                where=rd.where_for("usage", "", "wait_until"),
            )
        ],
        subject="model:bedrock:large",
    )
    assert spent.action == rd.Action(
        kind="wait_until", label="", where="#/settings/usage", until="2026-12-01T08:00:00+00:00"
    )
    rd._PRODUCERS.clear()
    not_a_wait = _answer([rd.Fact(state="failed", reason="It exited.", until="2026-12-01")])
    assert not_a_wait.action.until == ""


def test_every_reason_and_action_label_passes_the_producers_mask():
    rd = readiness()
    seen = []

    def mask(text: str) -> str:
        seen.append(text)
        return text.replace("fake-secret-value", "[masked]")

    answer = _answer(
        [
            rd.Fact(
                state="needs_setup",
                reason="It was started with fake-secret-value.",
                label="Set fake-secret-value",
            )
        ],
        mask=mask,
    )
    assert answer.reason == "It was started with [masked]."
    assert answer.action.label == "Set [masked]"
    assert "It was started with fake-secret-value." in seen


def test_a_mask_that_fails_shows_no_reason_rather_than_an_unmasked_one():
    rd = readiness()

    def broken(text: str) -> str:
        raise RuntimeError("mask unavailable")

    answer = _answer([rd.Fact(state="failed", reason="It said fake-secret-value.")], mask=broken)
    assert (answer.state, answer.reason, answer.action.label) == ("failed", "", "Retry")


def test_the_display_mask_takes_a_credential_out_of_a_reason():
    rd = readiness()
    reason = "It exited: the server says password=fake-test-password-value is wrong."
    answer = _answer([rd.Fact(state="failed", reason=reason)])
    assert answer.reason == "It exited: the server says [REDACTED: credential] is wrong."


def test_the_subjects_label_passes_the_producers_mask_too():
    rd = readiness()

    def mask(text: str) -> str:
        return text.replace("fake-secret-value", "[masked]")

    board = Board(facts={"notes": ("notes fake-secret-value", [])})
    rd.register_producer("mcp", board.producer, mask=mask)
    answer = rd.capability_readiness("mcp:notes")
    assert answer.label == "notes [masked]"
    rd._PRODUCERS.clear()

    def broken(text: str) -> str:
        raise RuntimeError("mask unavailable")

    rd.register_producer("mcp", board.producer, mask=broken)
    assert rd.capability_readiness("mcp:notes").label == "notes", "the subject's own name"


def test_a_facts_place_is_one_readiness_builds_and_carries_no_text_of_its_own():
    rd = readiness()
    for where in (
        "#/tools/mcp/notes/fake-secret-value",
        "#/tools?fake-secret-value",
        "#/tools/mcp/another-server",
        "#/apps/notes",
    ):
        answer = _answer([rd.Fact(state="needs_setup", where=where)])
        assert answer.action.where == "#/tools/mcp/notes/edit", where
        rd._PRODUCERS.clear()
        rd._SINCE.clear()
    for where in ("#/settings/security", "#/settings/usage", "#/tools/mcp/notes/sign-in"):
        assert _answer([rd.Fact(state="needs_setup", where=where)]).action.where == where
        rd._PRODUCERS.clear()
        rd._SINCE.clear()
