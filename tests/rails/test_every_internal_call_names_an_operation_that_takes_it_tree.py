"""The source-tree checks split from
``tests/test_every_internal_call_names_an_operation_that_takes_it.py``.

They run once per CI run, in the rails job. The module named above says what they
hold to.
"""

from __future__ import annotations

import ast
import functools
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import source_index
from every_internal_call_names_an_operation_that_takes_it_shared import _routes

import personalclaw
from personalclaw import schedule_script

SRC = Path(personalclaw.__file__).resolve().parent


HEADER = "X-Internal-Secret"


#: ``mcp_core``'s helpers, by the method each sends.
HELPERS = {"_get": "GET", "_post": "POST", "_delete": "DELETE"}


#: The scheduled-script launcher runs as its own program, from source held in a string.
LAUNCHER = "schedule_script.py:_LAUNCHER_SRC"


#: What a path parameter is filled with. One segment, as the router reads it.
SAMPLE = "x"


#: Where the credential is put on a request, by file and function, and so where its calls are.
SENDERS = {
    ("mcp_core.py", "_internal_headers"): "mcp_core's _get/_post/_delete, and every call of them",
    ("mcp_shared.py", "_resolve_excluded_tools"): "an MCP server's read of its tool policy",
    ("schedule_trigger.py", "trigger_schedule_job"): "`personalclaw cron trigger`",
    (LAUNCHER, "_post"): "a scheduled script's ctx.notify and ctx.call_tool",
}


#: How many calls the census reads: 28 when it was written, 27 since `subagent_run` hands a batch
#: to the gateway in one call rather than saving and starting it in two, 26 since
#: `personalclaw auth rotate-key` signs in as the owner. Fewer means a reader stopped reading.
CALL_FLOOR = 26


@dataclass(frozen=True)
class Call:
    method: str
    path: str | None  # the path the router sees, or None when the source does not spell it
    where: str


@functools.lru_cache(maxsize=1)
def _trees() -> dict[str, ast.Module]:
    """Every package module's tree from the suite's one source index, and the launcher's."""
    trees = {path.relative_to(SRC).as_posix(): tree for path, tree in source_index.package_trees()}
    trees[LAUNCHER] = ast.parse(schedule_script._LAUNCHER_SRC)
    return trees


def _walk(tree: ast.AST) -> Iterator[tuple[ast.AST, str]]:
    """Every node, with the name of the function it is in ("" at module level)."""
    stack: list[tuple[ast.AST, str]] = [(tree, "")]
    while stack:
        node, function = stack.pop()
        yield node, function
        inner = node.name if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) else function
        stack.extend((child, inner) for child in ast.iter_child_nodes(node))


def _is_header(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and node.value == HEADER


def _function(rel: str, name: str) -> ast.FunctionDef:
    return next(
        node
        for node in ast.walk(_trees()[rel])
        if isinstance(node, ast.FunctionDef) and node.name == name
    )


def _constants(tree: ast.Module) -> dict[str, str]:
    """A module's own string constants (``DISPATCH_PATH = "/api/…"``)."""
    return {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
        for target in node.targets
        if isinstance(target, ast.Name)
    }


def _path(node: ast.AST, constants: dict[str, str]) -> str | None:
    """The path a call's argument spells, its parameters as SAMPLE, without the query."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        text = node.value
    elif isinstance(node, ast.JoinedStr):
        text = "".join(v.value if isinstance(v, ast.Constant) else SAMPLE for v in node.values)
    elif isinstance(node, ast.Name) and node.id in constants:
        text = constants[node.id]
    else:
        return None
    text = text.split("?", 1)[0]
    return text if text.startswith("/") else None


def _requests(function: ast.FunctionDef) -> list[ast.Call]:
    """The ``urllib.request.Request(…)`` calls in *function*."""
    return [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "Request"
    ]


def _method(request: ast.Call) -> str:
    """The method a ``Request(…)`` sends: its ``method=``, else GET."""
    given = [k.value for k in request.keywords if k.arg == "method"]
    return str(given[0].value) if given and isinstance(given[0], ast.Constant) else "GET"


def _method_of_requests(function: ast.FunctionDef) -> set[str]:
    return {_method(request) for request in _requests(function)}


def _helper_calls() -> list[Call]:
    """Every call of mcp_core's helpers, in mcp_core and in each module that imports them."""
    calls = []
    for rel, tree in _trees().items():
        if rel == LAUNCHER:
            continue
        bound = dict(HELPERS) if rel == "mcp_core.py" else {}
        via_module = False
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "personalclaw.mcp_core":
                bound.update(
                    {a.asname or a.name: HELPERS[a.name] for a in node.names if a.name in HELPERS}
                )
            if (
                isinstance(node, ast.ImportFrom)
                and node.module == "personalclaw"
                and any(a.name == "mcp_core" for a in node.names)
            ):
                via_module = True
        constants = _constants(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id in bound:
                method = bound[func.id]
            elif (
                via_module
                and isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id == "mcp_core"
                and func.attr in HELPERS
            ):
                method = HELPERS[func.attr]
            else:
                continue
            path = _path(node.args[0], constants) if node.args else None
            calls.append(Call(method, path, f"{rel}:{node.lineno}"))
    return calls


def _launcher_calls() -> list[Call]:
    """The launcher's calls of its own ``_post``, which POSTs."""
    assert _method_of_requests(_function(LAUNCHER, "_post")) == {"POST"}
    return [
        Call("POST", _path(node.args[0], {}), f"{LAUNCHER}:{node.lineno}")
        for node in ast.walk(_trees()[LAUNCHER])
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_post"
    ]


def _request_calls(rel: str, function: str) -> list[Call]:
    """The requests *function* builds itself, ``Request(f"{base}/api/…")``: the path is the URL
    after the gateway's base."""
    calls = []
    for request in _requests(_function(rel, function)):
        url = request.args[0] if request.args else None
        path = None
        if isinstance(url, ast.JoinedStr):
            values = list(url.values)
            while values and not isinstance(values[0], ast.Constant):
                values.pop(0)  # the gateway's base
            path = _path(ast.JoinedStr(values=values), {})
        calls.append(Call(_method(request), path, f"{rel}:{request.lineno}"))
    return calls


#: How a command sends the credential to its gateway: ``HomeGateway`` (``home_gateway.py``), by
#: the method each of its senders sends.
GATEWAY_SENDERS = {"post": "POST"}


def _named_header_calls(rel: str, function: str) -> list[Call]:
    """Calls in *function* that pass the header by name to the gateway a command reached:
    ``gateway.post("/api/…", body, secret_header="X-Internal-Secret")``. Its method is the one
    ``HomeGateway.post`` sends, read from ``home_gateway.py``."""
    tree = _trees()[rel]
    calls = []
    for node in ast.walk(_function(rel, function)):
        if isinstance(node, ast.Call) and any(_is_header(k.value) for k in node.keywords):
            sender = getattr(node.func, "attr", "")
            assert sender in GATEWAY_SENDERS, f"{rel}:{node.lineno} sends it through {sender!r}"
            path = _path(node.args[0], _constants(tree)) if node.args else None
            calls.append(Call(GATEWAY_SENDERS[sender], path, f"{rel}:{node.lineno}"))
    return calls


def test_the_gateways_sender_sends_the_method_the_census_reads():
    """``HomeGateway.post`` sends POST: the census reads its callers' calls as POSTs."""
    tree = _trees()["home_gateway.py"]
    post = next(
        node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == "post"
    )
    sends = [
        node.args[0].value
        for node in ast.walk(post)
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", "") == "_send"
        and node.args
        and isinstance(node.args[0], ast.Constant)
    ]
    assert sends == [GATEWAY_SENDERS["post"]], sends


@functools.lru_cache(maxsize=1)
def _census() -> dict[tuple[str, str], list[Call]]:
    return {
        ("mcp_core.py", "_internal_headers"): _helper_calls(),
        ("mcp_shared.py", "_resolve_excluded_tools"): _request_calls(
            "mcp_shared.py", "_resolve_excluded_tools"
        ),
        ("schedule_trigger.py", "trigger_schedule_job"): _named_header_calls(
            "schedule_trigger.py", "trigger_schedule_job"
        ),
        (LAUNCHER, "_post"): _launcher_calls(),
    }


def _header_table() -> ast.Dict:
    """``home_gateway._SECRETS``, the table of the two headers and the secret each carries: it
    names the credential, and its senders are the calls that pass ``secret_header=``."""
    tables = [
        node.value
        for node in _trees()["home_gateway.py"].body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "_SECRETS"
        and isinstance(node.value, ast.Dict)
    ]
    assert len(tables) == 1, "home_gateway.py has no one module-level _SECRETS table"
    return tables[0]


def test_the_census_knows_every_place_the_credential_is_sent():
    """A header dict or a ``secret_header=`` argument naming the credential is a sender, but for
    the one header table (:func:`_header_table`)."""
    table = _header_table()
    found = set()
    for rel, tree in _trees().items():
        for node, function in _walk(tree):
            if node is table:
                continue
            if isinstance(node, ast.Dict) and any(_is_header(key) for key in node.keys):
                found.add((rel, function))
            elif isinstance(node, ast.keyword) and _is_header(node.value):
                found.add((rel, function))
    assert found == set(SENDERS), (
        "the internal credential is sent from a place this census does not read; add it to "
        f"SENDERS and teach _census() its calls: {sorted(found ^ set(SENDERS))}"
    )


# closest: test_the_census_knows_every_place_the_credential_is_sent; not extended because that one reads where the credential is sent, and this one pins the one table it passes over  # noqa: E501
def test_the_header_table_the_census_passes_over_holds_the_two_headers():
    """The table the census passes over holds the two headers and nothing else, in the source
    and in the module, so a third entry fails here and a module-level send anywhere else still
    fails the census."""
    from personalclaw import home_gateway

    keys = [key.value if isinstance(key, ast.Constant) else key for key in _header_table().keys]
    assert keys == ["X-Local-Secret", HEADER], keys
    assert list(home_gateway._SECRETS) == keys


def test_mcp_cores_helpers_all_carry_the_credential():
    """The positive control for the biggest reader: each helper puts the credential on."""
    for helper in HELPERS:
        body = _function("mcp_core.py", helper)
        assert any(
            isinstance(node, ast.Call) and getattr(node.func, "id", "") == "_internal_headers"
            for node in ast.walk(body)
        ), helper


def test_every_call_that_carries_the_credential_names_an_operation_that_takes_it():
    """🔴 Against integration's lists, eleven calls, ``GET /api/memory/recall`` among them."""
    census = _census()
    calls = [call for sender in SENDERS for call in census[sender]]
    assert all(census[sender] for sender in SENDERS), "a sender's calls were not read"
    assert len(calls) >= CALL_FLOOR, f"the census read only {len(calls)} calls"
    unreadable = [call.where for call in calls if call.path is None]
    assert unreadable == [], (
        "these calls do not spell their path in the source, so nothing can check what they "
        f"reach: write it in the call, as an f-string with its parameters: {unreadable}"
    )
    routes = _routes().values()
    refused = [
        f"{call.method} {call.path} ({call.where})"
        for call in calls
        if not any(route.admits(call.method, call.path or "") for route in routes)
    ]
    assert refused == [], f"the gateway refuses the internal credential on: {refused}"


def test_every_listed_operation_is_one_a_call_names():
    calls = [call for sender in SENDERS for call in _census()[sender] if call.path]
    unused = [
        entry
        for entry, route in _routes().items()
        if not any(route.admits(call.method, call.path) for call in calls)
    ]
    assert unused == [], f"the credential opens these, and nothing calls them with it: {unused}"
