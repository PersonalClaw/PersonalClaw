"""Readiness and its producers import nothing from the dashboard, so agents and the Doctor read it
without the dashboard loaded (shared contracts §7.1).

The dashboard hands ``readiness`` its frame sender at start (``send_frames_through``), and each
producer hands it the display mask its reasons pass. ``readiness.py`` itself imports only the
standard library and the units listed here, all outside the package's biggest import cycle:
modules the dashboard imports to embed readiness in its rows, so one import back into the cycle
would pull readiness into it, and the cycle's size is held release by release (the structural
baseline's ``structural-import-cycle``).

Every import counts, wherever it is written: at the top, inside a function, relative or absolute.
The check is a function proven red on planted sources.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import source_index
from rails_repo import REPO

pytestmark = pytest.mark.quick


PACKAGE = REPO / "src" / "personalclaw"

#: The readiness modules: the function, and its producers as their issues add them.
READINESS_MODULES = ("readiness.py", "mcp_readiness.py", "app_readiness.py")

#: What ``readiness.py`` may import from the package: units outside the import cycle.
READINESS_MAY_IMPORT = frozenset({"personalclaw.instants"})


def imported(source: ast.Module, path: Path) -> list[str]:
    """Every ``personalclaw`` module *source* (the module at *path*) imports, relative imports
    resolved, at any depth."""
    package = path.parent.relative_to(PACKAGE.parent).parts
    out = []
    for node in ast.walk(source):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names if a.name.split(".")[0] == "personalclaw"]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package[: len(package) - (node.level - 1)]
                module = ".".join([*base, *([node.module] if node.module else [])])
            else:
                module = node.module or ""
            if module.split(".")[0] != "personalclaw":
                continue
            if module == "personalclaw":
                out += [f"personalclaw.{a.name}" for a in node.names]
            else:
                out.append(module)
    return out


def dashboard_imports(source: ast.Module, path: Path) -> list[str]:
    return [
        m
        for m in imported(source, path)
        if m == "personalclaw.dashboard" or m.startswith("personalclaw.dashboard.")
    ]


def _planted(text: str, name: str = "readiness.py") -> tuple[ast.Module, Path]:
    return ast.parse(text), PACKAGE / name


def test_no_readiness_module_imports_the_dashboard():
    present = [PACKAGE / name for name in READINESS_MODULES if (PACKAGE / name).is_file()]
    assert PACKAGE / "readiness.py" in present, "readiness.py is missing: the rail reads nothing"
    found = {p.name: dashboard_imports(source_index.tree(p), p) for p in present}
    assert all(not names for names in found.values()), found


def test_readiness_imports_only_units_outside_the_import_cycle():
    path = PACKAGE / "readiness.py"
    names = set(imported(source_index.tree(path), path))
    assert names <= READINESS_MAY_IMPORT, sorted(names - READINESS_MAY_IMPORT)


def test_the_check_is_red_on_planted_imports_of_every_shape():
    planted = {
        "from personalclaw.dashboard import state\n": ["personalclaw.dashboard"],
        "import personalclaw.dashboard.ws_state\n": ["personalclaw.dashboard.ws_state"],
        "from personalclaw import dashboard\n": ["personalclaw.dashboard"],
        "from .dashboard.ws_state import frame_subject\n": ["personalclaw.dashboard.ws_state"],
        "def later():\n    from personalclaw.dashboard.state import DashboardState\n": [
            "personalclaw.dashboard.state"
        ],
        "from personalclaw import instants\nimport json\n": [],
    }
    for text, expected in planted.items():
        assert dashboard_imports(*_planted(text)) == expected, text
    inside = _planted("from .ws_state import frame_subject\n", "dashboard/readiness_rows.py")
    assert dashboard_imports(*inside) == ["personalclaw.dashboard.ws_state"]
    cycle = _planted("def mask():\n    from personalclaw.security import redact_for_display\n")
    assert set(imported(*cycle)) - READINESS_MAY_IMPORT == {"personalclaw.security"}
