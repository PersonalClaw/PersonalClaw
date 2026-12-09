# closest: tests/rails/test_one_reader_of_the_grant_order_tree.py; not extended: it reads who reads the grant order, not who answers a call  # noqa: E501
"""Every approval callback ``src`` hands over is a person's relay or is listed as unattended.

A call only a person may answer (``run_bounds.put_to_a_person``) is handed only to a callback that
declared itself a person's relay (``approval_grants.person_relay``), and is refused before any
other callback is asked (``llm_helpers._resolve_permission``, ``subagent.SubagentManager``). This
census reads every ``on_tool_approval`` and ``on_tool_approval_factory`` handed over in
``src/personalclaw``, by keyword, by a ``**`` mapping into a callee that takes them, or by place
(:data:`POSITIONS`), and holds each to :data:`HANDED_OVER`:

- a :data:`RELAY` is bound from a call to one of :data:`RELAY_MAKERS`, each of which marks what it
  returns, and is the only place a mark is set;
- an :data:`UNATTENDED` callback answers by itself, so every call only a person may answer is
  refused before it is asked.

A callback handed on under its own parameter's name is its caller's, and is read where that caller
hands it over.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.quick

SRC = Path(__file__).resolve().parents[2] / "src" / "personalclaw"

#: The parameters an approval callback is handed over as.
PARAMS = frozenset({"on_tool_approval", "on_tool_approval_factory"})
#: The callees that take them, and the place each takes by position.
POSITIONS: dict[str, dict[int, str]] = {
    "SubagentManager": {6: "on_tool_approval", 7: "on_tool_approval_factory"},
    "_resolve_permission": {4: "on_tool_approval"},
    "stream_and_collect": {},
}

RELAY = "a person's relay"
UNATTENDED = "answers by itself: refused every call only a person may answer"

#: Every callback handed over in src: (module, parameter, the callback as written) and what it is.
HANDED_OVER: dict[tuple[str, str, str], str] = {
    ("gateway.py", "on_tool_approval", "_approve_subagent"): RELAY,
    ("gateway.py", "on_tool_approval", "_the_tasks_allow"): UNATTENDED,
    ("rooms/turn.py", "on_tool_approval", "gate"): RELAY,
}

#: The functions that build a person's relay, by module: the only ones that mark one.
RELAY_MAKERS: dict[str, str] = {
    "gateway.py": "_interactive_approval",
    "rooms/posture.py": "approval_channel",
}

MARK = "person_relay"


def _called(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def handed_over(tree: ast.AST) -> set[tuple[str, str]]:
    """Each (parameter, callback as written) *tree* hands over. ``None`` is no callback, and one
    handed on under its own parameter's name is read at its caller."""
    found: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = _called(node)
        given = [(kw.arg, kw.value) for kw in node.keywords if kw.arg in PARAMS]
        if callee in POSITIONS:
            given += [("**", kw.value) for kw in node.keywords if kw.arg is None]
            given += [
                (param, node.args[i])
                for i, param in POSITIONS[callee].items()
                if i < len(node.args)
            ]
            given += [("*", arg) for arg in node.args if isinstance(arg, ast.Starred)]
        for param, value in given:
            if isinstance(value, ast.Constant) and value.value is None:
                continue
            if isinstance(value, ast.Name) and value.id == param:
                continue
            found.add((str(param), ast.unparse(value)))
    return found


def _bound_from_a_maker(tree: ast.AST, name: str) -> bool:
    makers = set(RELAY_MAKERS.values())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            if _called(node.value) in makers and any(
                isinstance(t, ast.Name) and t.id == name
                for target in node.targets
                for t in ast.walk(target)
            ):
                return True
    return False


def _marks(node: ast.AST) -> list[ast.Call]:
    return [n for n in ast.walk(node) if isinstance(n, ast.Call) and _called(n) == MARK]


def census(sources: dict[str, str]) -> list[str]:
    """What breaks the rule in *sources* (each module of src, relative to it, and its text)."""
    problems: list[str] = []
    trees = {module: ast.parse(text) for module, text in sources.items()}
    seen: set[tuple[str, str, str]] = set()
    for module, tree in sorted(trees.items()):
        for param, callback in sorted(handed_over(tree)):
            seen.add((module, param, callback))
            what = HANDED_OVER.get((module, param, callback))
            if what is None:
                problems.append(
                    f"{module}: {param}={callback} is handed over, and is neither a person's "
                    "relay nor listed as unattended in HANDED_OVER"
                )
            elif what == RELAY and not _bound_from_a_maker(tree, callback):
                problems.append(
                    f"{module}: {callback} is listed as a person's relay, but is not bound from "
                    f"a relay maker ({sorted(RELAY_MAKERS.values())})"
                )
    for gone in sorted(set(HANDED_OVER) - seen):
        problems.append(f"{gone} is listed in HANDED_OVER but no longer handed over")
    for module, tree in sorted(trees.items()):
        if module == "approval_grants.py":
            continue
        maker = RELAY_MAKERS.get(module, "")
        inside: set[int] = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == maker:
                returned = [r for r in ast.walk(node) if isinstance(r, ast.Return)]
                if not any(_marks(r) for r in returned):
                    problems.append(f"{module}: {maker} returns a relay it does not mark")
                inside |= {id(call) for call in _marks(node)}
        if maker and not any(
            isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == maker
            for n in ast.walk(tree)
        ):
            problems.append(f"{module}: the relay maker {maker} is gone")
        for call in _marks(tree):
            if id(call) not in inside:
                problems.append(
                    f"{module}:{call.lineno}: marks a person's relay outside a relay maker"
                )
    return problems


def _tree() -> dict[str, str]:
    return {
        path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8")
        for path in SRC.rglob("*.py")
    }


def test_every_approval_callback_is_a_persons_relay_or_unattended() -> None:
    problems = census(_tree())
    assert not problems, "\n".join(problems)


def test_the_census_sees_every_callback_it_lists() -> None:
    """Vacuity: the scan reads the handovers the table names, each where it is."""
    sources = _tree()
    for module, param, callback in HANDED_OVER:
        assert (param, callback) in handed_over(ast.parse(sources[module]))


def test_a_planted_callback_that_is_no_persons_relay_is_found() -> None:
    planted = {
        **_tree(),
        "planted.py": (
            "async def mine(event):\n"
            "    return True\n"
            "async def run(p, sessions, ctx, extra):\n"
            "    await stream_and_collect(p, 'go', on_tool_approval=mine)\n"
            "    SubagentManager(sessions, ctx, None, 3, 100, 1800, mine)\n"
            "    SubagentManager(sessions, ctx, **extra)\n"
            "    approval_grants.person_relay(mine)\n"
        ),
    }
    found = [p for p in census(planted) if p.startswith("planted.py")]
    assert found == [
        "planted.py: **=extra is handed over, and is neither a person's relay nor listed as "
        "unattended in HANDED_OVER",
        "planted.py: on_tool_approval=mine is handed over, and is neither a person's relay nor "
        "listed as unattended in HANDED_OVER",
        "planted.py:7: marks a person's relay outside a relay maker",
    ]


def test_a_relay_maker_that_stops_marking_is_found() -> None:
    sources = _tree()
    marked = "approval_grants.person_relay(gate)"
    assert marked in sources["rooms/posture.py"]
    unmarked = {**sources, "rooms/posture.py": sources["rooms/posture.py"].replace(marked, "gate")}
    assert census(unmarked) == [
        "rooms/posture.py: approval_channel returns a relay it does not mark"
    ]
