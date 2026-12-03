"""Every module that runs a part of a chat's turn is one the rails read as the turn (#4016).

``tests/turn_engine.py`` names the modules ``run_chat`` runs a turn through, and each census of
what a chat turn does reads those modules as the turn. A phase outside that list would be a part
of the turn that no census sees. A phase reads and writes the turn's record
(``dashboard/turn_state.py``), so a module that imports the record is one of the engine's, whatever
it is called. Held both ways: each reader of the record is named, and each module named is the
record or reads it. A ``dashboard/turn_*.py`` that reads no record (``turn_rows``, ``turn_endings``,
…) is a helper the turn calls, read by its own rails as before the split.
"""

from __future__ import annotations

import ast
from collections import Counter

import pytest
import source_index
import turn_engine

pytestmark = pytest.mark.deep


#: The record a phase runs over, as a module path.
RECORD = "personalclaw.dashboard.turn_state"
RECORD_REL = "dashboard/turn_state.py"


def _package_of(rel: str) -> list[str]:
    """The package *rel* (a path from the package root) sits in, as module parts."""
    return ["personalclaw", *rel.split("/")[:-1]]


def _imported(rel: str, node: ast.ImportFrom) -> str:
    """The module an ``ImportFrom`` in *rel* reads from, its relative form resolved."""
    if not node.level:
        return node.module or ""
    parts = _package_of(rel)
    base = parts[: len(parts) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _reads_the_record(rel: str, tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import) and any(a.name == RECORD for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom):
            module = _imported(rel, node)
            if module == RECORD:
                return True
            if any(f"{module}.{a.name}" == RECORD for a in node.names):
                return True
    return False


def readers(trees: list[tuple[str, ast.AST]]) -> set[str]:
    """Each module of *trees* (``(rel, tree)``) that reads the turn's record."""
    return {rel for rel, tree in trees if _reads_the_record(rel, tree)}


def _package() -> list[tuple[str, ast.AST]]:
    root = turn_engine.REPO / "src" / "personalclaw"
    return [
        (path.relative_to(root).as_posix(), tree) for path, tree in source_index.package_trees()
    ]


def test_every_module_that_reads_the_turn_record_is_the_engines() -> None:
    package = _package()
    assert len(package) > 1000, "read too little of the package — vacuous"
    found = readers(package) | {RECORD_REL}
    named = set(turn_engine.RELS)
    assert found == named, (
        f"unnamed {sorted(found - named)}, reads no record {sorted(named - found)}: a module "
        "that runs a part of a chat's turn is named in tests/turn_engine.py MODULES, so every "
        "census of the turn reads it"
    )


def test_each_named_module_is_there() -> None:
    assert all(path.is_file() for path in turn_engine.PATHS), turn_engine.PATHS


def _missing_from_the_fold(folded: ast.Module) -> list[str]:
    """Each statement of a phase the folded runner does not hold, as ``<rel>: <statement>``:
    a function's body belongs in ``run_chat``, and everything else of the phase (an import, a
    constant, a function's decorators and defaults) at the runner's module level."""
    (run_chat,) = [
        node
        for node in folded.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "run_chat"
    ]
    in_turn = Counter(ast.dump(stmt) for stmt in run_chat.body)
    at_top = Counter(ast.dump(stmt) for stmt in folded.body)
    missing: list[str] = []
    for rel in turn_engine.PHASES:
        phase = ast.parse((turn_engine.REPO / "src" / "personalclaw" / rel).read_text())
        for node in phase.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                wanted = [(in_turn, stmt) for stmt in node.body]
                loaded = [*node.decorator_list, *node.args.defaults]
                loaded += [d for d in node.args.kw_defaults if d]
                wanted += [(at_top, ast.Expr(value=expr)) for expr in loaded]
            else:
                wanted = [(at_top, node)]
            for where, stmt in wanted:
                if where[ast.dump(stmt)] > 0:
                    where[ast.dump(stmt)] -= 1
                else:
                    missing.append(f"{rel}: {ast.unparse(stmt)[:80]}")
    return missing


def test_the_folded_runner_holds_every_statement_of_every_phase() -> None:
    """A census of the turn reads the folded runner, so each statement a phase holds is in it:
    one left out is code of the turn no census reads."""
    assert _missing_from_the_fold(turn_engine.folded_runner()) == []


# ── the planted cases ────────────────────────────────────────────────────────────────────────


def test_a_planted_phase_is_found_however_it_imports_the_record() -> None:
    planted = [
        ("dashboard/turn_review.py", "from personalclaw.dashboard.turn_state import TurnRecord\n"),
        ("dashboard/turn_check.py", "from .turn_state import Next\n"),
        ("dashboard/turn_more.py", "from personalclaw.dashboard import turn_state\n"),
        ("dashboard/turn_last.py", "import personalclaw.dashboard.turn_state as record\n"),
        ("dashboard/turn_rows.py", "from personalclaw.turn_claims import TurnRecord\n"),
    ]
    trees = [(rel, ast.parse(text)) for rel, text in planted]
    assert readers(trees) == {
        "dashboard/turn_review.py",
        "dashboard/turn_check.py",
        "dashboard/turn_more.py",
        "dashboard/turn_last.py",
    }


def test_a_fold_that_leaves_a_phases_module_code_out_is_found() -> None:
    """The positive control: the runner alone, with no phase folded in, misses each phase's
    module code and its functions' bodies."""
    alone = ast.parse((turn_engine.DASHBOARD / "chat_runner.py").read_text(encoding="utf-8"))
    missing = _missing_from_the_fold(alone)
    assert any("logger = logging.getLogger" in line for line in missing), missing[:5]
    assert {line.partition(":")[0] for line in missing} == set(turn_engine.PHASES)
