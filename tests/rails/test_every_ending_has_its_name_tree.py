"""Every way a headless turn ends has one ending, and every ending has what produces it (#4010).

``run_result.ENDINGS`` is closed. Held both ways:

* every ending is produced somewhere: by the outcome a turn ends with in the gateway
  (``run_result.BY_OUTCOME``), by why a door stopped waiting for it (``run_result.BY_RUN_STOP``),
  or by a door that names it as the ending of the result it builds (``ending=run_result.X``);
* every way a turn ends has an ending: each outcome a chat turn can end with
  (``turns.Outcome``), and each reason ``personalclaw run`` stops a turn for (``ending.stop(...)``
  in ``cli_run``).

A change that produces a new ending adds the member with its producer, and one that adds a way
for a turn to end gives it its ending; either alone reds here. The planted cases show each check
can fail.
"""

from __future__ import annotations

import ast
import typing
from collections.abc import Iterable

import pytest
import source_index
from rails_repo import REPO

from personalclaw import cli_run, run_result, turns

pytestmark = pytest.mark.deep


SRC = REPO / "src" / "personalclaw"
#: The ending constants, by name (``ANSWERED`` → ``answered``).
CONSTANTS = {
    name: value
    for name, value in vars(run_result).items()
    if name.isupper() and isinstance(value, str) and value in run_result.ENDINGS
}


def _named(node: ast.AST) -> set[str]:
    """The endings *node* names, as ``run_result.X`` or, in ``run_result`` itself, ``X``."""
    found: set[str] = set()
    for sub in ast.walk(node):
        name = (
            sub.attr
            if isinstance(sub, ast.Attribute)
            and isinstance(sub.value, ast.Name)
            and sub.value.id == "run_result"
            else sub.id if isinstance(sub, ast.Name) else ""
        )
        if name in CONSTANTS:
            found.add(CONSTANTS[name])
    return found


#: What builds a result: ``RunResult(...)`` and ``run_result.of(...)``.
_BUILDERS = frozenset({"RunResult", "of"})


def _builds_a_result(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Attribute):
        return (
            func.attr in _BUILDERS
            and isinstance(func.value, ast.Name)
            and func.value.id == "run_result"
        )
    return isinstance(func, ast.Name) and func.id == "RunResult"


def _endings_given(trees: Iterable[ast.AST]) -> Iterable[ast.expr]:
    """Each ``ending=`` handed to what builds a result."""
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _builds_a_result(node):
                yield from (kw.value for kw in node.keywords if kw.arg == "ending")


def produced(trees: Iterable[ast.AST]) -> set[str]:
    """Every ending something produces: the two maps' endings, and each ending a result is built
    with (``ending=``)."""
    out = set(run_result.BY_OUTCOME.values()) | set(run_result.BY_RUN_STOP.values())
    for given in _endings_given(trees):
        out |= _named(given)
    return out


def _package() -> list[ast.AST]:
    return [tree for _path, tree in source_index.package_trees()]


def run_stops(tree: ast.AST, module: object) -> set[str]:
    """Each reason a door's stop of its turn is given in *tree* (``….stop(REASON)``), read as
    *module*'s value of that name."""
    out: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "stop"
            and len(node.args) == 1
            and isinstance(node.args[0], ast.Name)
        ):
            value = getattr(module, node.args[0].id, None)
            if isinstance(value, str):
                out.add(value)
    return out


def unproduced(endings: Iterable[str], trees: Iterable[ast.AST]) -> list[str]:
    return sorted(set(endings) - produced(trees))


def unnamed(outcomes: Iterable[str], stops: Iterable[str]) -> list[str]:
    return sorted(
        {f"outcome {o}" for o in outcomes if o not in run_result.BY_OUTCOME}
        | {f"run stop {s}" for s in stops if s not in run_result.BY_RUN_STOP}
    )


def _cli_run_tree() -> ast.AST:
    return ast.parse((SRC / "cli_run.py").read_text(encoding="utf-8"))


def test_every_ending_has_a_producer() -> None:
    trees = _package()
    assert len(trees) > 1000, "read too little of the package — vacuous"
    assert (
        unproduced(run_result.ENDINGS, trees) == []
    ), "an ending nothing produces: add it with its producer, or drop it"


def test_every_way_a_turn_ends_has_its_ending() -> None:
    stops = run_stops(_cli_run_tree(), cli_run)
    assert stops == {cli_run.TIMED_OUT, cli_run.CANCELLED, cli_run.CONNECTION_LOST}, stops
    assert unnamed(typing.get_args(turns.Outcome), stops) == []


def test_each_door_named_ending_is_one_of_the_list() -> None:
    """A result is built with only the closed list's endings: a word of a door's own would be an
    ending no reader knows."""
    given = list(_endings_given(_package()))
    assert given, "found no result built: the census reads nothing"
    for value in given:
        if isinstance(value, ast.Constant):
            assert value.value in run_result.ENDINGS, ast.unparse(value)


# ── the planted cases ────────────────────────────────────────────────────────────────────────


def test_a_planted_ending_with_no_producer_is_found() -> None:
    assert unproduced((*run_result.ENDINGS, "abandoned"), _package()) == ["abandoned"]


def test_a_planted_way_to_end_with_no_ending_is_found() -> None:
    planted = ast.parse("def gave_up(ending):\n    ending.stop(GAVE_UP)\n")

    class Module:
        GAVE_UP = "gave_up"

    stops = run_stops(planted, Module)
    assert unnamed((*typing.get_args(turns.Outcome), "abandoned"), stops) == [
        "outcome abandoned",
        "run stop gave_up",
    ]


def test_a_door_naming_an_ending_is_a_producer() -> None:
    """The positive control: ``ending=run_result.X`` counts, wherever it is written."""
    planted = ast.parse("run_result.RunResult(ending=run_result.NEEDS_APPROVAL)\n")
    assert run_result.NEEDS_APPROVAL in produced([planted])
