"""No module removes a path a sandbox wrap handed back, but through ``sandbox.remove_wrap``.

A wrap on macOS hands back its profile's path, and each run has a temp folder of its own named by
that profile (``sandbox._scratch_of``). ``sandbox.remove_wrap`` removes both; a caller that
unlinked the profile itself would leave the folder. This reads every package module, so it is a
rail: it runs once per CI run, in the rails job. The tests that drive the folder itself are in
``tests/test_a_sandboxed_run_reaches_no_other_programs_socket_or_the_keychain.py``.
"""

from __future__ import annotations

import ast

import pytest
import source_index

pytestmark = pytest.mark.quick

_WRAPS = frozenset(
    {
        "wrap_argv",
        "wrap_program_argv",
        "egress_bound_argv",
        "sandbox_exec_argv",
        "sandbox_wrap_argv",
    }
)
_REMOVERS = frozenset({"unlink", "remove", "rmtree", "rmdir"})
_WRAPPING_MODULES = {
    "src/personalclaw/action_providers/bash_provider.py",
    "src/personalclaw/agents/native/builtin_tools.py",
    "src/personalclaw/knowledge_providers/pack_parse.py",
    "src/personalclaw/loop/gates.py",
    "src/personalclaw/sandbox_providers/none.py",
    "src/personalclaw/schedule_script.py",
    "src/personalclaw/workflows/effects.py",
    "src/personalclaw/workflows/provisioning.py",
}
_PLANTED = (
    "def run(argv, out):\n"
    "    wrapped, cleanup = sandbox.wrap_argv(argv)\n"
    "    try:\n"
    "        return subprocess.run(wrapped)\n"
    "    finally:\n"
    "        {removal}\n"
)


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _names(node: ast.AST) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


class _HandRemovals(ast.NodeVisitor):
    """The wraps a module makes, and each line outside ``remove_wrap`` that removes a path a wrap
    handed back in its function or one around it, or a name a loop there binds to one."""

    def __init__(self) -> None:
        self.wraps = 0
        self.found: list[int] = []
        self._scopes: list[tuple[str, set[str]]] = [("", set())]

    def _held(self) -> set[str]:
        return set().union(*(held for _name, held in self._scopes))

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._scopes.append((node.name, set()))
        self.generic_visit(node)
        self._scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Assign(self, node: ast.Assign) -> None:
        target = node.targets[0]
        if (
            isinstance(node.value, ast.Call)
            and _call_name(node.value) in _WRAPS
            and isinstance(target, ast.Tuple)
            and len(target.elts) == 2
            and isinstance(target.elts[1], ast.Name)
        ):
            self.wraps += 1
            self._scopes[-1][1].add(target.elts[1].id)
        self.generic_visit(node)

    def visit_For(self, node: ast.For) -> None:
        if isinstance(node.target, ast.Name) and _names(node.iter) & self._held():
            self._scopes[-1][1].add(node.target.id)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        inside = {name for name, _held in self._scopes}
        removes = _call_name(node) in _REMOVERS and "remove_wrap" not in inside
        if removes and _names(node) & self._held():
            self.found.append(node.lineno)
        self.generic_visit(node)


def _hand_removals(tree: ast.Module) -> _HandRemovals:
    walk = _HandRemovals()
    walk.visit(tree)
    return walk


# closest: test_stopping_a_sandboxed_backend_removes_what_its_wrap_left (tests/test_app_sandbox_manifest_mapping.py); not extended because it runs one tier's supervisor, and this reads every module  # noqa: E501
def test_no_module_removes_a_wraps_path_but_through_remove_wrap():
    """A run's folder goes with its profile only through ``sandbox.remove_wrap``, so no module
    removes a path a wrap handed back itself, and every module that wraps is read."""
    wrapping: set[str] = set()
    found: list[str] = []
    for path, tree in source_index.package_trees():
        walk = _hand_removals(tree)
        if walk.wraps:
            wrapping.add(source_index.rel(path))
        found += [f"{source_index.rel(path)}:{line}" for line in walk.found]
    assert found == []
    assert _WRAPPING_MODULES <= wrapping, sorted(_WRAPPING_MODULES - wrapping)


# closest: test_no_module_removes_a_wraps_path_but_through_remove_wrap; not extended because it reads the tree as it is, and this a module planted to remove a path itself  # noqa: E501
@pytest.mark.parametrize(
    "removal",
    [
        "os.unlink(cleanup)",
        "Path(cleanup).unlink(missing_ok=True)",
        "for path in (out, cleanup):\n            os.remove(path)",
        "def done():\n            os.unlink(cleanup)\n        done()",
    ],
)
def test_planted_red_a_module_that_removes_a_wraps_path_itself_is_named(removal):
    """The walk names a wrap's path removed by hand, by a loop over it or in a function inside
    the one that wrapped, and passes the same path handed to ``remove_wrap``."""
    assert _hand_removals(ast.parse(_PLANTED.format(removal=removal))).found != []
    kept = _hand_removals(ast.parse(_PLANTED.format(removal="sandbox.remove_wrap(cleanup)")))
    assert (kept.wraps, kept.found) == (1, [])
