"""Every word in a decision's closed vocabularies has a producer.

``approval_grants.DECIDED_BY_WORDS`` and ``llm.events.REFUSED_BY_WORDS`` are read both ways: the
words ``approval_decision.decide`` returns are each in a set (``tests/test_decision_words_both_
ways.py``), and here, each word in a set is written by some module other than the one that defines
it (or returned by that module's own reader, as ``approval_grants.declared_answer`` returns
``declared_read``), so a set never carries a word nothing says.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from personalclaw import approval_grants
from personalclaw.llm import events

pytestmark = pytest.mark.deep


SRC = Path(__file__).resolve().parents[2] / "src" / "personalclaw"


def _said_elsewhere(defining: Path) -> tuple[set[str], set[str]]:
    """The names read off ``approval_grants`` (``approval_grants.X``, ``from … import X``) and
    the string literals written, in every module of ``src`` but *defining*."""
    names: set[str] = set()
    literals: set[str] = set()
    for path in SRC.rglob("*.py"):
        if path == defining:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                names.add(node.attr)
            elif isinstance(node, ast.ImportFrom):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                literals.add(node.value)
    return names, literals


def test_every_grant_word_has_a_producer() -> None:
    names, literals = _said_elsewhere(SRC / "approval_grants.py")
    constants = {
        getattr(approval_grants, n): n
        for n in dir(approval_grants)
        if n.isupper() and isinstance(getattr(approval_grants, n), str)
    }
    # A word approval_grants' own readers return is produced there (``declared_answer``).
    returned = {
        name.id
        for ret in ast.walk(ast.parse((SRC / "approval_grants.py").read_text(encoding="utf-8")))
        if isinstance(ret, ast.Return) and ret.value is not None
        for name in ast.walk(ret.value)
        if isinstance(name, ast.Name)
    }
    unsaid = sorted(
        word
        for word in approval_grants.DECIDED_BY_WORDS
        if constants.get(word) not in names | returned and word not in literals
    )
    assert not unsaid, f"grant words nothing outside approval_grants writes: {unsaid}"


def test_every_refusal_word_has_a_producer() -> None:
    _names, literals = _said_elsewhere(SRC / "llm" / "events.py")
    # A gate names its refusal by the word as written, or (decide's) through REFUSED_BY_WORDS's
    # own members; the built-in runtime writes the rest.
    unsaid = sorted(w for w in events.REFUSED_BY_WORDS if w not in literals)
    assert not unsaid, f"refusal words nothing writes: {unsaid}"
