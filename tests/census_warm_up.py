"""The suite's whole-package censuses, each read before the first test that reads it, outside that
test's timeout.

Two censuses parse every module of the package and keep what they read for the process:

- the route census (``tests/route_census.py``), every route the package registers, about 9 s a
  read on a loaded machine;
- the structural ratchets' scans (``scripts/generate_structural_baseline.py``'s ``scan``, and the
  per-file facts every scan reads through ``_facts``).

The first read in a worker landed inside the first reader's own limit. The route test ran 4.9 to
8.7 s in 8 of 11 CI macOS shard runs and 22.0 to 30.1 s in the other three, and the structural
vacuity rail ran 3.8 s warm and past 30 s cold on a pull request's rails leg, so each carried a
70 s mark. :class:`WarmUp` reads each census before the first test whose module reads it, wrapped
outside pytest-timeout's own hook the way ``source_index.WarmUp`` warms the source index, so no
reader pays the parse inside its limit and neither needs a mark of its own.

A module reads the route census by ``source_index.reads``'s rule: it holds ``route_census`` or
one of its names, or its own code names the module. It reads the structural scans when its source
calls, through the script, one of the script's functions that parses (:func:`parsing_functions`)
and does not replace it (:func:`calls_a_parse`). ``tests/test_gate_report.py`` takes the
ratchets' keys and stubs every scan it reaches, so it never pays for the scans. A process that
runs no reader of a census never reads it.

A read that raises is left to the reader: the census keeps nothing it failed to read, so the
reader reads it again inside its own test and fails there, with its traceback, rather than
stopping the whole run inside this hook.
"""

from __future__ import annotations

import ast
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import FunctionType, ModuleType

import pytest
import source_index

#: The structural script, by the name a reader holds it under.
STRUCTURAL = "scripts.generate_structural_baseline"


@dataclass(frozen=True)
class Census:
    """One census: its name in the run's summary, the module a reader holds, the read, and the
    rule that says whether a test module reads it (none: ``source_index.reads`` of the module)."""

    name: str
    module: str
    read: Callable[[], object]
    reader: Callable[[ModuleType], bool] | None = None


def _route_census() -> None:
    import route_census

    route_census.routes()


def _structural() -> ModuleType:
    from scripts import generate_structural_baseline

    return generate_structural_baseline


def _structural_scans() -> None:
    gen = _structural()
    for ratchet in gen.RATCHETS:
        gen.scan(ratchet)


def parsing_functions(script: ModuleType) -> frozenset[str]:
    """The functions of *script* that parse the package: ``_parse``, and each of its functions
    whose code names one that does. Read off the script as it is, so a new scan or entry point
    joins with no list to keep."""
    functions = {
        name: value
        for name, value in vars(script).items()
        if isinstance(value, FunctionType) and value.__module__ == script.__name__
    }
    calls = {
        name: set(source_index._names_in(f.__code__)) & functions.keys()
        for name, f in functions.items()
    }
    parsing = {"_parse"} & functions.keys()
    grew = True
    while grew:
        grew = False
        for name, called in calls.items():
            if name not in parsing and called & parsing:
                parsing.add(name)
                grew = True
    return frozenset(parsing)


def _dotted(node: ast.expr) -> str | None:
    """``a.b.c`` for a chain of names and attributes, else None."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        head = _dotted(node.value)
        return None if head is None else f"{head}.{node.attr}"
    return None


def calls_a_parse(module: ModuleType) -> bool:
    """Whether the test module *module* calls one of the structural script's functions that
    parses, read off its source: each name it takes through the script (``gen.scan``, ``from
    <script> import scan``), less each it replaces on the script (``monkeypatch.setattr(gen,
    "scan", ...)``, or the dotted-string form), meets :func:`parsing_functions`. Names are read
    through the script itself, so another module's ``main`` is not the script's. A module without
    a source file reads none; a name it replaces anywhere counts as replaced in all of its tests."""
    path = getattr(module, "__file__", None)
    if not path or not path.endswith(".py"):
        return False
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    script = STRUCTURAL
    package, _, leaf = script.rpartition(".")
    aliases: set[str] = set()
    reached: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases |= {a.asname for a in node.names if a.name == script and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module == package:
                aliases |= {a.asname or a.name for a in node.names if a.name == leaf}
            elif node.module == script:
                reached |= {a.name for a in node.names}

    def is_script(node: ast.expr) -> bool:
        return (isinstance(node, ast.Name) and node.id in aliases) or _dotted(node) == script

    replaced: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and is_script(node.value):
            reached.add(node.attr)
        elif (
            isinstance(node, ast.Call)
            and (_dotted(node.func) or "").rpartition(".")[2] == "setattr"
            and len(node.args) >= 2
        ):
            target, name = node.args[0], node.args[1]
            if is_script(target) and isinstance(name, ast.Constant) and isinstance(name.value, str):
                replaced.add(name.value)
            elif isinstance(target, ast.Constant) and str(target.value).startswith(f"{script}."):
                replaced.add(str(target.value)[len(script) + 1 :])
    called = reached - replaced
    return bool(called) and bool(called & parsing_functions(_structural()))


CENSUSES: tuple[Census, ...] = (
    Census("route census", "route_census", _route_census),
    Census("structural scans", STRUCTURAL, _structural_scans, reader=calls_a_parse),
)

#: Each census this process has read (or tried to), by name, with the seconds it took.
WARMED: dict[str, float] = {}
#: Each census whose read raised here, by name, with the error, for the run's summary.
FAILED: dict[str, str] = {}
#: Whether each test module reads each census, by module name and census name.
_ASKED: dict[tuple[str, str], bool] = {}
#: The warm-ups' key in an xdist worker's output, which the controller reads as the worker ends.
_WORKER_KEY = "census_warm_ups"
#: Each process's warm-ups by worker id ("main" without xdist), for the summary: each census's
#: seconds, and the error of each whose read raised.
WARM_UPS = pytest.StashKey[dict[str, dict[str, object]]]()


def reads(module: ModuleType | None, census: Census) -> bool:
    """Whether the test module *module* reads *census* (the module docstring's rule)."""
    if module is None:
        return False
    key = (module.__name__, census.name)
    if key not in _ASKED:
        if census.reader is None:
            _ASKED[key] = source_index.reads(module, census.module)
        else:
            _ASKED[key] = census.reader(module)
    return _ASKED[key]


def warm(census: Census) -> float:
    """Read *census* once for this process, with the collector paused (``source_index.paused``);
    return the seconds it took. A read that raises is kept in :data:`FAILED` for the summary and
    left to its reader, which reads it again inside its own test and fails there."""
    if census.name not in WARMED:
        started = time.perf_counter()
        try:
            source_index.paused(census.read)
        except Exception as exc:
            FAILED[census.name] = f"{type(exc).__name__}: {exc}"
        WARMED[census.name] = time.perf_counter() - started
    return WARMED[census.name]


class WarmUp:
    """Reads each census before the first test whose module reads it, outside that test's timeout.

    pytest-timeout arms its timer inside its own ``pytest_runtest_protocol`` wrapper; ``tryfirst``
    puts this wrapper outside that one, so the parse runs before the timer starts. The seconds are
    kept for the run's summary, since they fall outside every test's junit time.
    """

    def __init__(self, censuses: tuple[Census, ...] = CENSUSES) -> None:
        self.censuses = censuses

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item: pytest.Item):
        module = getattr(item, "module", None)
        for census in self.censuses:
            if census.name not in WARMED and reads(module, census):
                seconds = warm(census)
                workeroutput = getattr(item.config, "workeroutput", None)
                if workeroutput is not None:
                    kept = workeroutput.setdefault(_WORKER_KEY, {})
                else:
                    kept = item.config.stash.setdefault(WARM_UPS, {}).setdefault("main", {})
                kept[census.name] = FAILED.get(census.name, round(seconds, 2))
        yield

    @pytest.hookimpl(optionalhook=True)
    def pytest_testnodedown(self, node, error) -> None:  # noqa: ARG002 — xdist hook signature
        kept = getattr(node, "workeroutput", {}).get(_WORKER_KEY)
        if kept:
            node.config.stash.setdefault(WARM_UPS, {})[node.gateway.id] = dict(kept)


def report(terminalreporter) -> None:
    """Print each process's census warm-ups, if any process read a census: each census's seconds,
    or the error its read raised."""
    warm_ups = terminalreporter.config.stash.get(WARM_UPS, None)
    if warm_ups:
        terminalreporter.write_sep("-", "census warm-ups (outside every test's time)")
        for worker, censuses in sorted(warm_ups.items()):
            line = ", ".join(
                f"{name} {kept:.2f}s" if isinstance(kept, float) else f"{name} raised {kept}"
                for name, kept in sorted(censuses.items())
            )
            terminalreporter.write_line(f"{worker}: {line}")
