"""The gateway wires two things the behaviour tests cannot reach without a running gateway.

* It starts the sweep of idle scratch folders as it runs and stops it as it shuts down
  (``run_bounds.start_scratch_sweep`` / ``stop_scratch_sweep``), which
  ``tests/test_a_runs_scratch_folder_is_removed_when_its_work_ends.py`` drives directly.
* The A2A door starts its runs on ``request.app["state"].workflows``: the gateway sets that on
  the state its dashboard serves (in the loops' auto-nudge, a mixin of the orchestrator), and the
  door is registered on that dashboard's app.
  ``tests/test_an_a2a_retry_after_a_restart_returns_its_task.py`` drives the door on a state of
  its own.

Read from the source tree, so they run in the rails job: the orchestrator's class and the
package's mixins it is built from, so a part of it moved into a mixin is read where it lives.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import source_index
from rails_repo import REPO

pytestmark = pytest.mark.quick


GATEWAY = REPO / "src" / "personalclaw" / "gateway.py"
ROUTES = REPO / "src" / "personalclaw" / "dashboard" / "routes.py"


def _class_in(path, name: str) -> ast.ClassDef:
    return next(
        node
        for node in source_index.tree(path).body
        if isinstance(node, ast.ClassDef) and node.name == name
    )


def _orchestrator() -> list[ast.ClassDef]:
    """The gateway's orchestrator and each mixin of the package it is built from, in its bases'
    order: a part of its body moved into a mixin of its own (the scheduler's jobs, the loops'
    auto-nudge) is still the orchestrator's, and is read where it now lives."""
    tree = source_index.tree(GATEWAY)
    orchestrator = _class_in(GATEWAY, "GatewayOrchestrator")
    imported = {
        alias.asname or alias.name: node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module
        for alias in node.names
    }
    mixins = []
    for base in orchestrator.bases:
        module = imported.get(ast.unparse(base), "")
        if module.startswith("personalclaw."):
            path = REPO / "src" / Path(*module.split(".")).with_suffix(".py")
            mixins.append(_class_in(path, ast.unparse(base)))
    return [orchestrator, *mixins]


def _method(name: str) -> ast.AST:
    return next(
        node
        for cls in _orchestrator()
        for node in cls.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def _calls(node: ast.AST) -> set[str]:
    """Each call under *node*, as written: ``run_bounds.start_scratch_sweep``."""
    return {ast.unparse(call.func) for call in ast.walk(node) if isinstance(call, ast.Call)}


def test_the_gateway_starts_the_scratch_sweep_as_it_runs_and_stops_it_as_it_shuts_down():
    assert "run_bounds.start_scratch_sweep" in _calls(_method("run"))
    assert "run_bounds.stop_scratch_sweep" in _calls(_method("_shutdown"))


def test_the_dashboard_state_the_a2a_door_reads_holds_the_gateways_workflow_supervisor():
    assigned = {
        ast.unparse(node)
        for cls in _orchestrator()
        for node in ast.walk(cls)
        if isinstance(node, ast.Assign)
    }
    assert "self.dashboard_state.workflows = self.workflow_watchdog" in assigned
    assert "_register_a2a" in _calls(source_index.tree(ROUTES))


def test_the_orchestrator_is_read_with_the_mixins_it_is_built_from():
    """Vacuity: the walk reads the orchestrator and each of its package mixins, the auto-nudge
    among them, which holds the workflow supervisor's wiring."""
    names = [cls.name for cls in _orchestrator()]
    assert names[0] == "GatewayOrchestrator" and "GatewayAutonudge" in names, names
