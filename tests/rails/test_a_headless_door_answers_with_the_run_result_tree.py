"""Every door that runs a chat turn for a caller headless answers with ``run_result`` (#4010).

Shared contracts §3.9: one result for every headless door, built from the turn document
(``run_result.of``). A door that builds a result of its own (a dict saying how the turn ended,
``outcome`` or ``ending``) is how the doors drifted before: ``personalclaw run`` printed one shape,
the chat-completions door answered another, and each read refusals and endings its own way.

The census finds a door by how it runs a turn: through the turn runner the composition root
injects (``TURN_RUNNER_KEY``), or by posting one and reading its stream (``/api/chat?ws=1``). Each
one found is named in :data:`DOORS`, calls ``run_result.of``, and builds no dict with an
``outcome`` or an ``ending`` key.
"""

from __future__ import annotations

import ast

import pytest
import source_index
from rails_repo import REPO

pytestmark = pytest.mark.deep


SRC = REPO / "src" / "personalclaw"

#: The headless doors that run a chat turn, by file under ``src/personalclaw``.
DOORS: dict[str, str] = {
    "cli_run.py": "personalclaw run",
    "inbound/openai_dialect.py": "the chat-completions door",
}

#: The keys a result of a door's own would say how its turn ended under.
_ENDING_KEYS = frozenset({"outcome", "ending"})


def _runs_a_turn(tree: ast.AST) -> bool:
    """Whether *tree* runs a chat turn for its caller: it reads the injected turn runner, or it
    posts a turn and reads its stream."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and any(
            isinstance(a, ast.Name) and a.id == "TURN_RUNNER_KEY" for a in node.args
        ):
            return True
        if isinstance(node, ast.Constant) and node.value == "/api/chat?ws=1":
            return True
        if isinstance(node, ast.JoinedStr) and "/api/chat?ws=1" in ast.unparse(node):
            return True
    return False


def _calls_of(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "of"
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "run_result"
        for node in ast.walk(tree)
    )


def _own_results(tree: ast.AST) -> list[int]:
    """Lines where *tree* builds a dict saying how a turn ended."""
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Dict)
        and any(isinstance(k, ast.Constant) and k.value in _ENDING_KEYS for k in node.keys)
    ]


def _doors() -> set[str]:
    return {
        path.relative_to(SRC).as_posix()
        for path, tree in source_index.package_trees()
        if _runs_a_turn(tree)
    }


def test_every_door_that_runs_a_turn_is_named() -> None:
    found = _doors()
    assert found == set(DOORS), (
        f"unnamed {sorted(found - set(DOORS))}, gone {sorted(set(DOORS) - found)}: a door that "
        "runs a chat turn for a caller answers with run_result.of; name it here once it does"
    )


def test_each_door_answers_with_the_run_result() -> None:
    for rel in DOORS:
        tree = source_index.tree(SRC / rel)
        assert _calls_of(tree), f"{rel} builds no run_result: it answers its own way"
        assert _own_results(tree) == [], f"{rel} builds its own result at {_own_results(tree)}"


def test_a_planted_door_of_its_own_is_found() -> None:
    planted = ast.parse(
        "async def door(request):\n"
        "    runner = request.app.get(TURN_RUNNER_KEY)\n"
        "    return {'text': '', 'outcome': 'complete'}\n"
    )
    assert _runs_a_turn(planted) and not _calls_of(planted)
    assert _own_results(planted) == [3]
