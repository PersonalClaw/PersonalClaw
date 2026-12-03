"""A gateway one test started leaves no change listener behind for the next test.

A gateway's start wires the artifact knowledge mirror (``dashboard.server`` →
``knowledge.artifact_ingest.start``), which subscribes its indexer's listener to
``artifacts.changes`` and is never unsubscribed. Before the conftest's ``_restore_change_listeners``
put each module-level listener list back after every test, each test that started a gateway left
its mirror subscribed for the rest of its worker's life, still indexing into that test's removed
home, and every later artifact save called each one: thousands of tests into a loaded macOS worker,
``test_artifacts_entity.py``'s prune row passed pytest-timeout's 30 s.

- Two planted tests each start the real gateway, through this suite's own conftest in a fresh
  pytest: the second starts with no mirror subscribed and runs with exactly its own.
- ``state_leak_guard.CHANGE_LISTENERS``, the lists the fence puts back, names each module-level
  list in ``src`` that a module function adds a caller's listener to, so a new one is fenced or
  named here as a registry with the reason.
"""

from __future__ import annotations

import ast
import os
import subprocess
import textwrap
from pathlib import Path

import nested_pytest
import pytest
import state_leak_guard

pytestmark = pytest.mark.deep


_TESTS_DIR = Path(__file__).resolve().parent
_SRC = _TESTS_DIR.parent / "src"

_PLANTED = """
import pytest
from test_a_standing_grant_answers_only_the_owners_own_asks import (  # noqa: F401 - autouse
    _a_shared_channel,
    _gateway,
)


def _mirrors():
    from personalclaw.artifacts import changes

    return [
        listener
        for listener in changes._listeners
        if type(getattr(listener, "__self__", None)).__name__ == "ArtifactIndexer"
    ]


@pytest.mark.asyncio
async def test_a_first_gateway_subscribes_its_mirror(tmp_path, monkeypatch):
    async with _gateway(tmp_path, monkeypatch):
        assert len(_mirrors()) == 1


@pytest.mark.asyncio
async def test_a_second_gateway_runs_with_only_its_own_mirror(tmp_path, monkeypatch):
    assert _mirrors() == [], "the first test's mirror is still subscribed"
    async with _gateway(tmp_path, monkeypatch):
        assert len(_mirrors()) == 1
"""

#: Module-level lists a module function adds to that are registries filled as their modules are
#: imported, not listeners a running gateway subscribes: a per-test restore would drop what an
#: import put there, so no fence covers them.
IMPORT_TIME_REGISTRIES = {
    # providers.capability_settings_move registers its mover and remover as it is imported.
    ("personalclaw.apps.capability_lifecycle", "_MOVERS"),
    ("personalclaw.apps.capability_lifecycle", "_REMOVERS"),
    # resilience.doctor registers its built-in probes as it is imported.
    ("personalclaw.resilience.doctor", "_PROBES"),
}


def _added_to_lists(src: Path = _SRC) -> set[tuple[str, str]]:
    """Each ``(module, name)`` under *src* where ``name`` is a module-level empty list and a
    module-level function appends one of its own parameters to it."""
    found: set[tuple[str, str]] = set()
    for path in sorted(src.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        lists: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                targets, value = [node.target], node.value
            else:
                continue
            if isinstance(value, ast.List) and not value.elts:
                lists |= {t.id for t in targets if isinstance(t, ast.Name)}
        module = ".".join(path.relative_to(src).with_suffix("").parts)
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            params = {a.arg for a in node.args.posonlyargs + node.args.args + node.args.kwonlyargs}
            for call in ast.walk(node):
                if (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr == "append"
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id in lists
                    and call.args
                    and isinstance(call.args[0], ast.Name)
                    and call.args[0].id in params
                ):
                    found.add((module, call.func.value.id))
    return found


def test_the_fence_puts_back_each_listener_list_src_has() -> None:
    fenced = set(state_leak_guard.CHANGE_LISTENERS)
    assert len(fenced) == len(state_leak_guard.CHANGE_LISTENERS)
    assert not fenced & IMPORT_TIME_REGISTRIES
    assert _added_to_lists() == fenced | IMPORT_TIME_REGISTRIES, (
        "a module-level list a function adds a listener to: put it in "
        "state_leak_guard.CHANGE_LISTENERS, or here as a registry filled on import, with why"
    )


def test_the_scan_finds_a_listener_list(tmp_path: Path) -> None:
    """The scan's own row: the shape a listener list has is found, and a filled list is not."""
    package = tmp_path / "src" / "personalclaw"
    package.mkdir(parents=True)
    (package / "planted.py").write_text(
        textwrap.dedent("""
            _listeners: list = []
            _seeded = [1]


            def subscribe(listener):
                _listeners.append(listener)


            def seed(value):
                _seeded.append(value)
            """),
        encoding="utf-8",
    )
    assert _added_to_lists(tmp_path / "src") == {("personalclaw.planted", "_listeners")}


def test_a_second_gateway_finds_no_mirror_the_first_left(tmp_path: Path) -> None:
    (tmp_path / "test_two_gateways.py").write_text(_PLANTED, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "PERSONALCLAW_"))}
    env["PYTHONPATH"] = os.pathsep.join([str(_TESTS_DIR), env.get("PYTHONPATH", "")]).rstrip(
        os.pathsep
    )
    (tmp_path / "tmp").mkdir()
    env["TMPDIR"] = str(tmp_path / "tmp")
    proc = subprocess.run(
        [
            *nested_pytest.argv(tmp_path / "tmp"),
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:xdist",
            "-p",
            "conftest",
            "-q",
            "--color=no",
            "test_two_gateways.py",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=240,
    )
    out = proc.stdout[-4000:] + proc.stderr[-2000:]
    assert proc.returncode == 0, out
    assert "2 passed" in proc.stdout, out
