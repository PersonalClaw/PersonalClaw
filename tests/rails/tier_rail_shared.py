"""What the tier rails share: a planted tree where the tier rule holds, and the shape of a plant.

``tests/rails/test_every_test_module_names_its_tier_tree.py`` (the quick rule) and
``tests/rails/test_every_security_closure_is_complete_tree.py`` (the closure rule, deep) both plant
their controls in a tree :func:`scaffold` lays out.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from tools.ci import tier

PYPROJECT = (
    "[tool.pytest.ini_options]\n"
    'addopts = ["--timeout=30"]\n'
    'markers = ["security: s", "quick: q", "deep: d"]\n'
)
_CONTRACT = (
    "import pytest\n\npytestmark = pytest.mark.deep\n\n"
    "SLEEPS_THAT_STAY: dict[tuple[str, str], str] = {\n"
    '    ("tests/test_waits.py", "test_it_waits"): "the wait is the subject",\n'
    "}\n"
)
_TIMEOUTS = '[[mark]]\nsite = "tests/test_slow.py::test_it"\ncap = 60\nreason = "a slow one"\n'


def module(mark: str, body: str = "def test_it():\n    pass\n", head: str = "") -> str:
    return f"import pytest\n{head}\npytestmark = {mark}\n\n\n{body}"


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def scaffold(root: Path) -> None:
    """A tree where the rule holds: one module of each tier, and the deep modules the lists name."""
    write(root, "pyproject.toml", PYPROJECT)
    write(root, tier.CONTRACT, _CONTRACT)
    write(root, tier.TIMEOUT_MARKS, _TIMEOUTS)
    write(root, tier.QUARANTINE, "")
    write(root, "tests/test_fine.py", module("pytest.mark.quick"))
    write(
        root, "tests/test_waits.py", module("pytest.mark.deep", "def test_it_waits():\n    pass\n")
    )
    write(root, "tests/test_slow.py", module("pytest.mark.deep"))


class Control(NamedTuple):
    name: str
    plant: Callable[[Path], None]
    fails: bool = True


def plant(rel: str, text: str) -> Callable[[Path], None]:
    return lambda root: write(root, rel, text)


def empty(root: Path) -> None:
    for path in sorted((root / "tests").rglob("test_*.py")):
        path.unlink()
