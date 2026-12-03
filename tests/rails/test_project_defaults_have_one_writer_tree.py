"""Only the owner's route writes a project's defaults: no agent tool, app or other door writes them.

A project's defaults decide how every new chat in it starts: its agent, its model, its permission
mode and the folders it reaches without asking (``tasks.project_defaults``). Their one writer is
``HierarchyStore.set_project_defaults``, and its one caller is the owner's route
(``dashboard/handlers/project_defaults.py``), which no app reaches and which refuses an agent's
tools. A second caller would be a door that could loosen them without the owner's yes, so the check
reads every module of the package, the native apps' and the agent tools' included, for any call or
reference to the writer outside those two files. It is a function proven red on a planted source.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from pathlib import Path

import pytest
import source_index
from rails_repo import REPO

pytestmark = pytest.mark.deep


WRITER = "set_project_defaults"
#: Where the writer may be named: its definition, and its one caller.
ALLOWED = frozenset(
    {
        "src/personalclaw/tasks/hierarchy.py",
        "src/personalclaw/dashboard/handlers/project_defaults.py",
    }
)


def callers(trees: Iterable[tuple[str, ast.Module]]) -> list[str]:
    """``<file>:<line>`` for each place outside :data:`ALLOWED` that names the writer: an attribute
    (``store.set_project_defaults``), a bare name, or the name as text (``getattr``)."""
    found = []
    for rel, tree in trees:
        if rel in ALLOWED:
            continue
        for node in ast.walk(tree):
            named = (
                (isinstance(node, ast.Attribute) and node.attr == WRITER)
                or (isinstance(node, ast.Name) and node.id == WRITER)
                or (isinstance(node, ast.Constant) and node.value == WRITER)
            )
            if named:
                found.append(f"{rel}:{node.lineno}")
    return found


def test_no_agent_tool_writes_project_defaults() -> None:
    trees = [(source_index.rel(p), t) for p, t in source_index.package_trees()]
    assert {rel for rel, _ in trees} >= ALLOWED
    assert callers(trees) == []


def test_the_check_is_red_on_a_planted_source() -> None:
    planted = ast.parse(
        "from personalclaw.tasks.hierarchy import HierarchyStore\n"
        "async def _t_project_defaults(self, a):\n"
        "    store = HierarchyStore()\n"
        "    return store.set_project_defaults(a['id'], a['defaults'], by='agent')\n"
        "def _later(store):\n"
        "    return getattr(store, 'set_project_defaults')\n"
    )
    assert callers([("src/personalclaw/agents/native/builtin_tools.py", planted)]) == [
        "src/personalclaw/agents/native/builtin_tools.py:4",
        "src/personalclaw/agents/native/builtin_tools.py:6",
    ]
    assert callers([("src/personalclaw/dashboard/handlers/project_defaults.py", planted)]) == []
    assert isinstance(REPO, Path)
