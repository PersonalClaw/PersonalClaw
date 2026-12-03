"""The words a decision is audited by are closed: every word ``approval_decision.decide`` returns
is in its set.

``decided_by`` is in the grant words (``approval_grants.DECIDED_BY_WORDS``) or the gate's refusal
words (``approval_decision.REFUSAL_WORDS``), a refusal's ``refused_by`` in the gates' words
(``llm.events.REFUSED_BY_WORDS``) or the deny-list screen's controls, and an ask's reason in
``approval_decision.ASKS_BECAUSE``, with its sentence. The other way, that every word in a set has
a producer, reads the source tree: ``tests/rails/test_each_decision_word_has_a_producer_tree.py``.
"""

from __future__ import annotations

import asyncio

import pytest
from test_posture_equals_the_gate import ROWS, _id, decision_for

from personalclaw import approval_decision as D
from personalclaw import approval_grants
from personalclaw.llm import events

pytestmark = pytest.mark.deep


@pytest.mark.parametrize("row", ROWS, ids=[_id(r) for r in ROWS])
def test_every_word_decide_returns_is_in_its_set(row, tmp_path) -> None:
    decision = asyncio.run(decision_for(row, tmp_path))
    assert decision.verdict in (D.RUN, D.ASK, D.REFUSE)
    if decision.verdict == D.RUN:
        assert decision.decided_by in approval_grants.DECIDED_BY_WORDS
    if decision.verdict == D.REFUSE:
        assert decision.decided_by in D.REFUSAL_WORDS
        assert decision.refused_by in events.REFUSED_BY_WORDS | D.SCREEN_CONTROLS
    if decision.verdict == D.ASK:
        assert decision.decided_by == "" and decision.asks_because in D.ASKS_BECAUSE
    assert (
        set(decision.ceiling_refused) | set(decision.held_for) <= approval_grants.DECIDED_BY_WORDS
    )


def test_every_ask_word_has_a_producer() -> None:
    """Each of ASKS_BECAUSE is what some decision returns (``tests/test_approval_decision.py``
    drives each), and has its sentence."""
    for word in D.ASKS_BECAUSE:
        assert D.ask_sentence(
            word, app="Notes", asked_by={"source_user": "U0SAM", "source_channel": ""}
        )
