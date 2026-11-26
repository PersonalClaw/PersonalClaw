"""The chat turn's engine, as a rail reads it: ``chat_runner.run_chat`` and its phases (#4016).

``run_chat`` runs a turn as phases over one record (``dashboard/turn_state.py``): what it did in
one function is done by the functions of the modules below, each reading and writing the turn's
locals as ``turn.<name>``. A rail that reads what a chat turn does reads every one of them, so a
moved line is still found where the turn runs it, and a line a phase adds is still caught.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterable
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DASHBOARD = REPO / "src" / "personalclaw" / "dashboard"

#: The runner first, then the record and the phases in the order a turn runs them.
MODULES = (
    "chat_runner",
    "turn_state",
    "turn_prepare",
    "turn_stream",
    "turn_events",
    "turn_permission",
    "turn_settle",
    "turn_say",
    "turn_persist",
)
PATHS = tuple(DASHBOARD / f"{name}.py" for name in MODULES)
#: Each module's path from the package root (``dashboard/turn_prepare.py``), as sites name it.
RELS = tuple(f"dashboard/{name}.py" for name in MODULES)


def holds(rel: str) -> bool:
    """Whether *rel*, a path from the package root, is one of the engine's modules."""
    return rel in RELS


def source() -> str:
    """Every module of the engine, in the order above, as one text."""
    return "\n".join(path.read_text(encoding="utf-8") for path in PATHS)


#: The phases' modules: every function in them is a part of ``run_chat``'s body.
PHASES = tuple(
    rel for rel in RELS if rel not in ("dashboard/chat_runner.py", "dashboard/turn_state.py")
)
RUNNER = "dashboard/chat_runner.py"
#: The site a census names a chat's turn by.
SITE = (RUNNER, "run_chat")


def site_of(rel: str, qualname: str) -> tuple[str, str]:
    """A census site, a part of a phase named as the turn it is part of: a phase's own function
    is ``run_chat``, a function defined in it ``run_chat.<name>``, as before the split."""
    if rel not in PHASES:
        return (rel, qualname)
    _, _, inner = qualname.partition(".")
    return (RUNNER, f"run_chat.{inner}" if inner else "run_chat")


@functools.cache
def folded_runner() -> ast.Module:
    """``chat_runner.py``'s tree, with each phase's body read into ``run_chat``'s, in the order of
    the modules above: the turn as one function, which is how a census reads a site. A function
    a phase defines is a function ``run_chat`` defines. What a phase runs as its module loads (an
    import, a constant, a class, a function's decorators and defaults) is the runner's module
    code, as it was before the split: every statement of every phase is in the tree, so a census
    of it reads at least what it read of the runner before. Read once; nothing may change it."""
    tree = ast.parse((DASHBOARD / "chat_runner.py").read_text(encoding="utf-8"))
    (run_chat,) = [
        node
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_chat"
    ]
    for rel in PHASES:
        phase = ast.parse((REPO / "src" / "personalclaw" / rel).read_text(encoding="utf-8"))
        for node in phase.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                run_chat.body.extend(node.body)
                tree.body.extend(ast.Expr(value=expr) for expr in _loaded_with(node))
            else:
                tree.body.append(node)
    return tree


def _loaded_with(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.expr]:
    """What runs when *function* is defined: its decorators and its arguments' defaults."""
    defaults = [*function.args.defaults, *(d for d in function.args.kw_defaults if d)]
    return [*function.decorator_list, *defaults]


def folded(trees: Iterable[tuple[str, ast.Module]]) -> list[tuple[str, ast.Module]]:
    """*trees*, ``(rel, tree)`` pairs of the package, with the runner's tree :func:`folded_runner`
    and the phases' trees left out (they are in it)."""
    out: list[tuple[str, ast.Module]] = []
    for rel, tree in trees:
        if rel in PHASES:
            continue
        out.append((rel, folded_runner() if rel == RUNNER else tree))
    return out


def module_of(rel: str) -> str:
    """The module a census names *rel* by: a phase's module is the runner's, whose turn it runs."""
    return RUNNER if rel in PHASES else rel
