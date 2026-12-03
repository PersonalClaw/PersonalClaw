"""The source-tree checks split from
``tests/test_acp_effective_risk_correlation.py``.

They run once per CI run, in the rails job. The module named above says what they
hold to.
"""

from __future__ import annotations

import ast

import pytest
from turn_engine import folded_runner

pytestmark = pytest.mark.quick


class TestTheProductionCallShapes:
    """Pin the two call sites these tests replicate, so the replication cannot drift."""

    @staticmethod
    def _chat_runner() -> ast.Module:
        """The chat runner as one tree: ``run_chat`` with the phases it runs a turn as read into
        it (#4016, ``tests/turn_engine.py``), so a call site that moved to a phase is still the
        runner's, and a second one a phase adds is still counted."""
        return folded_runner()

    @staticmethod
    def _bound(target: ast.expr, name: str) -> bool:
        """Whether *target* binds the turn's local *name*: ``name``, or ``turn.name``, the record
        field a local used by more than one phase became."""
        if isinstance(target, ast.Name):
            return target.id == name
        return (
            isinstance(target, ast.Attribute)
            and target.attr == name
            and isinstance(target.value, ast.Name)
            and target.value.id == "turn"
        )

    def test_the_card_and_the_sel_row_share_one_risk_vocabulary(self):
        """Requirement: the SEL row and the approval notification derive from ONE place.

        Both read the local ``effective_risk``, and that name is bound from
        ``resolve_effective_risk`` — ``task_modes``' resolver, which is itself the only
        consumer of ``classify_invocation``. No second risk vocabulary.
        """
        tree = self._chat_runner()
        bound_from_resolver = [
            t
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            for t in node.targets
            if isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "resolve_effective_risk"
        ]
        assert any(self._bound(t, "effective_risk") for t in bound_from_resolver)

        # The approval's one publication — the registry entry every surface (the card, the
        # listing, the Inbox row and its notification) reads its risk from.
        holds = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "hold_session_approval"
        ]
        assert len(holds) == 1, "one publication call site"
        risk_arg = next(kw.value for kw in holds[0].keywords if kw.arg == "risk")
        assert isinstance(risk_arg, ast.Name) and risk_arg.id == "effective_risk"

    def test_the_task_mode_gate_is_not_handed_the_declared_kind(self):
        """The recorded decision: the carried kind informs the LABEL, never the gate.

        A CLI that labels its own mutation "read" must not be able to turn the gate's
        deny-by-default into an allow. This asserts the gate call still passes a literal
        empty kind — if that ever changes, ``_production_gate`` above is measuring a path
        production no longer takes.
        """
        tree = self._chat_runner()
        calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "task_mode_denies"
        ]
        assert len(calls) == 1
        # (session, declared, title, tool_kind, tool_input)
        kind_arg = calls[0].args[3]
        assert isinstance(kind_arg, ast.Constant) and kind_arg.value == ""
