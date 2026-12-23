"""Rows of the security log leave this process one way.

``personalclaw/sel.py`` hands a row out through ``row_for_outside``: the forward callback, the
Audit page, ``rows_since`` and ``SecurityEventLog.recent`` all give rows as it writes them. The rows
as stored are read only inside that module (``SecurityEventLog._stored_rows`` and the tail readers
under it). Two censuses keep it so:

* the source: no module under ``src/personalclaw`` but ``sel.py`` names a stored-row reader, and
  the few that spell the log's file name for another reason (a backup that copies its bytes, the
  state inventory, the owner-only fence, the pack deny list) are pinned with that reason;
* the router: the routes the gateway serves whose handler reaches a reader that hands rows out,
  followed into the functions it calls under ``personalclaw`` and in its own module, and through
  the investigate registry to every resolver in it. That set is pinned, so a new route that serves
  the log's rows is named here and gets its own check of what it shows.

Both read calls by their names, so a reader bound to a local first (``log = sel()``) is not seen.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import textwrap
import types
from collections.abc import Callable, Iterable
from typing import Any

import pytest
import source_index
from aiohttp import web
from rails_repo import REPO

import personalclaw.sel as sel_mod
from personalclaw import investigate as inv

pytestmark = pytest.mark.deep

SRC = REPO / "src" / "personalclaw"

#: Names only ``sel.py`` uses: the stored-row reader, the tail readers under it, the file's name.
STORED_READERS = frozenset(
    {"_stored_rows", "_tail_lines", "_lines_backward", "_backward_lines", "_SEL_FILE"}
)

#: A name one other module may use, and that module.
NAMED_ONLY_IN = {"AUDIT_LOG": "owner_only.py"}

LOG_FILE = "security_events.jsonl"

#: Each module but ``sel.py`` that spells :data:`LOG_FILE`: how often, and why.
FILE_SPELLED = {
    "snapshot.py": (3, "a backup copies the file's bytes whole and merges it back on restore"),
    "durability/inventory.py": (1, "the state inventory declares the file"),
    "owner_only.py": (1, "the owner-only fence names the file the agent may not touch"),
    "packs/deny.py": (1, "a pack may not ship the file"),
}


# ── the source ────────────────────────────────────────────────────────────────


def stored_row_names(source: str) -> tuple[list[tuple[str, int]], int]:
    """``(each reader name *source* uses and its line, how often it spells the log's file)``."""
    names: list[tuple[str, int]] = []
    spelled = 0
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Attribute):
            name = node.attr
        elif isinstance(node, ast.Name):
            name = node.id
        elif isinstance(node, ast.alias):
            name = node.name.rpartition(".")[2]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value == LOG_FILE:
                spelled += 1
                continue
            name = node.value
        else:
            continue
        if name in STORED_READERS or name in NAMED_ONLY_IN:
            names.append((name, getattr(node, "lineno", 0)))
    return names, spelled


def source_census(modules: Iterable[tuple[str, str]]) -> list[str]:
    """What each module but ``sel.py`` names of the stored rows that it may not."""
    found: list[str] = []
    for rel, source in modules:
        if rel == "sel.py":
            continue
        names, spelled = stored_row_names(source)
        found += [
            f"{rel} names {name} at line {line}"
            for name, line in names
            if NAMED_ONLY_IN.get(name) != rel
        ]
        pinned = FILE_SPELLED.get(rel, (0, ""))[0]
        if spelled != pinned:
            found.append(f"{rel} spells {LOG_FILE} {spelled} time(s), pinned at {pinned}")
    return found


def tree_modules() -> list[tuple[str, str]]:
    return [
        (path.relative_to(SRC).as_posix(), source_index.text(path))
        for path in source_index.package_files()
    ]


# closest: test_the_fence_holds_every_file_the_audit_log_declares (tests/rails/test_the_home_fence_holds_its_names_tree.py); not extended because it reads only the log's two keeper modules, for the names they keep under a home, and this reads every module, for the names of the log's stored-row readers  # noqa: E501
def test_only_sel_names_the_stored_rows() -> None:
    modules = tree_modules()
    assert source_census(modules) == []
    # The floor: the census read the real tree, and sel.py's own reader and file name in it.
    own, spelled = stored_row_names(dict(modules)["sel.py"])
    assert {"_stored_rows", "_SEL_FILE"} <= {name for name, _ in own}
    assert spelled >= 1
    assert set(FILE_SPELLED) <= set(dict(modules))


_PLANTED_SOURCE = """
from personalclaw.sel import sel


def newest():
    return sel()._stored_rows(5)


def where(home):
    return home / "security_events.jsonl"
"""


# closest: test_a_planted_route_fails_by_name_and_a_gone_or_covered_one_by_its_line (tests/rails/test_subresource_read_census.py); not extended because its plant is a route, and this one a source module  # noqa: E501
def test_a_stored_row_read_outside_sel_is_named() -> None:
    assert source_census([("planted.py", _PLANTED_SOURCE)]) == [
        "planted.py names _stored_rows at line 6",
        "planted.py spells security_events.jsonl 1 time(s), pinned at 0",
    ]
    # A pinned module that spells the file once more is named too, and sel.py never is.
    assert source_census([("packs/deny.py", 'A = "security_events.jsonl"\nB = A\n' * 2)]) == [
        "packs/deny.py spells security_events.jsonl 2 time(s), pinned at 1"
    ]
    assert source_census([("sel.py", _PLANTED_SOURCE)]) == []


# ── the router ────────────────────────────────────────────────────────────────

#: What hands the log's rows out of :mod:`personalclaw.sel`, called on ``sel()`` or the class.
ROW_READERS = ("recent", "audit_page", "rows_since")

#: Modules the router census does not follow, each with why a row read there leaves as no row.
NOT_FOLLOWED = {
    "personalclaw.guardrails.autonomy": "it reads rows to count outcomes and hands out counts",
}

#: Every route the gateway serves that hands out the log's rows.
SERVES_ROWS = {
    ("GET", "/api/security/audit"),
    ("POST", "/api/investigate"),
    ("GET", "/api/computer-use/live-view"),
}


def _namespace(fn: Any, tree: ast.AST) -> dict[str, Any]:
    """The names *fn*'s body can call: its module's, its closure's, and its own imports."""
    names: dict[str, Any] = dict(getattr(fn, "__globals__", {}))
    try:
        names.update(inspect.getclosurevars(fn).nonlocals)
    except (TypeError, ValueError):
        pass
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            try:
                module = importlib.import_module(node.module)
            except Exception:  # noqa: BLE001 - a module that will not import names nothing
                continue
            for alias in node.names:
                named = getattr(module, alias.name, None)
                if named is None:
                    # A submodule nothing has loaded yet is no attribute of its package.
                    try:
                        named = importlib.import_module(f"{node.module}.{alias.name}")
                    except Exception:  # noqa: BLE001 - it names no module either
                        pass
                names[alias.asname or alias.name] = named
    return names


def _resolve(expr: ast.expr, names: dict[str, Any]) -> Any:
    """What a called expression is: a name, or an attribute of a module or class it names."""
    if isinstance(expr, ast.Name):
        return names.get(expr.id)
    if isinstance(expr, ast.Attribute):
        base = _resolve(expr.value, names)
        if isinstance(base, (types.ModuleType, type)):
            return getattr(base, expr.attr, None)
    return None


def _reads_rows(call: ast.Call, names: dict[str, Any]) -> bool:
    log = sel_mod.SecurityEventLog
    if _resolve(call.func, names) in (sel_mod.rows_since, log.recent, log.audit_page):
        return True
    if not (isinstance(call.func, ast.Attribute) and call.func.attr in ROW_READERS):
        return False
    owner = call.func.value
    if isinstance(owner, ast.Call):
        owner = owner.func
    return _resolve(owner, names) in (sel_mod.sel, log)


_FACTS: dict[Any, tuple[bool, tuple[Any, ...]]] = {}

#: Per handler module, the functions already followed to their end with no row read on the way.
_CLEAR: dict[str | None, set[Any]] = {}


def _facts(fn: Any) -> tuple[bool, tuple[Any, ...]]:
    """Whether *fn*'s own body reads the log's rows, and the functions it calls."""
    if fn in _FACTS:
        return _FACTS[fn]
    try:
        tree = ast.parse(textwrap.dedent(inspect.getsource(fn)))
    except (OSError, TypeError, SyntaxError):
        _FACTS[fn] = (False, ())
        return _FACTS[fn]
    names = _namespace(fn, tree)
    reads = False
    callees: list[Any] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if _reads_rows(node, names):
            reads = True
            continue
        target = _resolve(node.func, names)
        if target is inv.resolve:
            callees += list(inv._RESOLVERS.values())
        elif inspect.isfunction(target):
            callees.append(target)
    _FACTS[fn] = (reads, tuple(callees))
    return _FACTS[fn]


def _followed(fn: Any, origin: str | None) -> bool:
    module = getattr(fn, "__module__", "") or ""
    if module in NOT_FOLLOWED:
        return False
    return module == origin or module == "personalclaw" or module.startswith("personalclaw.")


def serves_rows(handler: Callable[..., Any]) -> bool:
    """Whether *handler*, or a function it calls that :func:`_followed` admits, reads the rows."""
    start = inspect.unwrap(getattr(handler, "func", handler))
    origin = getattr(start, "__module__", None)
    clear = _CLEAR.setdefault(origin, set())
    seen: set[Any] = set()
    todo = [start]
    while todo:
        fn = inspect.unwrap(todo.pop())
        if fn in seen or fn in clear:
            continue
        seen.add(fn)
        reads, callees = _facts(fn)
        if reads:
            return True
        todo += [callee for callee in callees if _followed(callee, origin)]
    # Followed to its end: nothing reachable from here reads a row, for this handler module.
    clear |= seen
    return False


def gateway_routes() -> web.Application:
    """An application holding every route the gateway serves, registered as ``server.py`` does."""
    from personalclaw.dashboard import server
    from personalclaw.dashboard.handlers.knowledge import setup_knowledge_routes
    from personalclaw.dashboard.routes import register_dashboard_routes
    from personalclaw.providers.entity_routes import register_entity_routes
    from personalclaw.providers.instance_routes import register_instance_routes
    from personalclaw.providers.routes import register_routes as register_extension_routes

    app = web.Application()
    server._register_mcp_routes(app)
    register_dashboard_routes(app, pages=False)
    register_extension_routes(app)
    register_instance_routes(app)
    register_entity_routes(app)
    setup_knowledge_routes(app)
    return app


def row_routes(app: web.Application) -> set[tuple[str, str]]:
    return {
        (route.method, route.resource.canonical)
        for route in app.router.routes()
        if route.resource is not None and route.method != "HEAD" and serves_rows(route.handler)
    }


# closest: test_every_selected_route_is_covered_or_listed_with_its_reason (tests/rails/test_subresource_read_census.py); not extended because it selects routes by path shape, not by reach to the log's rows  # noqa: E501
def test_every_route_that_hands_out_the_logs_rows_is_pinned() -> None:
    assert row_routes(gateway_routes()) == SERVES_ROWS


async def _planted_page(request: web.Request) -> web.Response:
    return web.json_response(sel_mod.sel().audit_page(limit=1))


def _planted_newest() -> list[dict]:
    return sel_mod.SecurityEventLog().recent(1)


async def _planted_through_a_helper(request: web.Request) -> web.Response:
    return web.json_response(_planted_newest())


async def _planted_investigation(request: web.Request) -> web.Response:
    context = await inv.resolve("audit_event", "e1", None)
    return web.json_response({"found": context is not None})


async def _planted_elsewhere(request: web.Request) -> web.Response:
    return web.json_response({"ok": True})


# closest: test_a_planted_route_fails_by_name_and_a_gone_or_covered_one_by_its_line (tests/rails/test_subresource_read_census.py); not extended because its route fails by path shape, and these by reach to the log's rows  # noqa: E501
def test_a_route_that_hands_out_the_logs_rows_is_named() -> None:
    app = web.Application()
    app.router.add_get("/api/planted/page", _planted_page)
    app.router.add_get("/api/planted/newest", _planted_through_a_helper)
    app.router.add_post("/api/planted/investigate", _planted_investigation)
    app.router.add_get("/api/planted/elsewhere", _planted_elsewhere)
    assert row_routes(app) == {
        ("GET", "/api/planted/page"),
        ("GET", "/api/planted/newest"),
        ("POST", "/api/planted/investigate"),
    }
