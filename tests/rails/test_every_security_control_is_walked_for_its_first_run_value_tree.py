"""Every module that declares a security control is one the first-run walk reads.

``tests/test_every_security_control_falls_back_to_its_declared_first_run_value.py`` holds each
``SecurityControl`` to the value it declares for a home that never set it, and it reads the
controls where they are declared: the editable config's fields, an automation step's posture keys,
an agent's fields and a run's policy overlay. A control declared anywhere else would never be
walked, so this reads the source tree for every place one is made and holds it to those modules: a
new one reds here until the walk reads it.

The web's fallbacks on a control's name are walked with the controls, in the module named above.
"""

from __future__ import annotations

import ast

import pytest
import source_index

pytestmark = pytest.mark.deep


#: The modules the walk reads, by their path in the package.
WALKED = {
    "config/editable.py",
    "automation_posture.py",
    "dashboard/handlers/agents.py",
    "workflows/supervisor_policy.py",
}


def _declaring() -> dict[str, int]:
    """Each module of the package that makes a ``SecurityControl``, and how many it makes."""
    found: dict[str, int] = {}
    for path, tree in source_index.package_trees():
        rel = path.as_posix().split("/src/personalclaw/", 1)[-1]
        made = sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Name) and node.func.id == "SecurityControl")
                or (isinstance(node.func, ast.Attribute) and node.func.attr == "SecurityControl")
            )
        )
        if made:
            found[rel] = made
    return found


def test_every_module_that_declares_a_security_control_is_walked():
    declaring = _declaring()
    unwalked = sorted(set(declaring) - WALKED)
    assert not unwalked, (
        "a security control is declared where the first-run walk does not read it, so a home "
        f"that never set it is held to nothing: {unwalked}"
    )


def test_the_read_finds_the_controls_it_walks():
    """Vacuity: the read finds the editable config's controls, the step's two, an agent's three
    and the overlay's one, and each walked module still declares some."""
    declaring = _declaring()
    assert set(declaring) == WALKED, sorted(set(declaring) ^ WALKED)
    assert declaring["config/editable.py"] >= 30 and declaring["automation_posture.py"] == 2
    assert declaring["dashboard/handlers/agents.py"] == 3
    assert declaring["workflows/supervisor_policy.py"] == 1
