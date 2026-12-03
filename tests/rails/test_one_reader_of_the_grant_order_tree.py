"""Only ``approval_decision.decide`` reads the order a tool call is decided in.

The order was written out in several places, and copies drift (#4050). ``decide`` is the one
order; the gates act on its decision. So the two readers that are the order's grant steps,
``approval_grants.stands_for_call`` (a grant, held to the allowed hosts, the protected folders,
the asker rule and the ceiling) and ``approval_grants.declared_answer`` (what the call declares),
are called only by ``approval_decision``. The modules that still call them are :data:`BASELINE`,
which may only shrink: each module that moves onto ``decide`` leaves it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.deep


SRC = Path(__file__).resolve().parents[2] / "src" / "personalclaw"

#: The readers of the grant order.
READERS = frozenset({"stands_for_call", "declared_answer"})
#: The one module that reads them.
ALLOWED = frozenset({"approval_decision.py"})
#: The modules that still read them, as of #4050a. Shrink only: the chat gate and a channel's turn
#: move onto ``decide`` next (#4050b, #4050c), then the built-in runtime (#4051) and the helpers,
#: rooms and evaluations (#4052). The chat gate's reads are in ``dashboard/turn_permission.py``,
#: where the turn engine's split put the gate (#4016); ``chat_runner.py`` reads none of them.
BASELINE = frozenset(
    {
        "chat_trust.py",
        "dashboard/turn_permission.py",
        "eval/runner.py",
        "llm_helpers.py",
        "rooms/posture.py",
        "subagent.py",
    }
)


def readers_in(source: str) -> set[str]:
    """The grant-order readers *source* calls, by name or as an attribute."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in READERS:
                found.add(name)
    return found


def calling_modules() -> set[str]:
    return {
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if path.name != "approval_grants.py" and readers_in(path.read_text(encoding="utf-8"))
    }


def test_only_decide_reads_the_grant_order() -> None:
    stray = sorted(calling_modules() - ALLOWED - BASELINE)
    assert not stray, (
        "These modules decide a call with the grant order's own readers. Ask "
        f"approval_decision.decide instead: {stray}"
    )


def test_the_baseline_only_shrinks() -> None:
    """A module that no longer reads the order leaves the baseline, so it cannot come back."""
    gone = sorted(BASELINE - calling_modules())
    assert not gone, f"no longer read the grant order; drop them from BASELINE: {gone}"


def test_decide_is_the_reader() -> None:
    """Vacuity: the scan sees the one reader it allows."""
    assert readers_in((SRC / "approval_decision.py").read_text(encoding="utf-8")) == {
        "declared_answer"
    }


def test_a_planted_reader_is_found() -> None:
    planted = (
        "from personalclaw import approval_grants\n"
        "def gate(event):\n"
        "    return approval_grants.stands_for_call('trust', session_key='', event=event, cwd='')\n"
    )
    assert readers_in(planted) == {"stands_for_call"}
    assert readers_in(
        "from personalclaw.approval_grants import declared_answer\n" "declared_answer(None)\n"
    ) == {"declared_answer"}
