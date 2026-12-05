"""Every dashboard route that writes a pack's state does so on a worker thread, under one lock.

A pack's import, update and uninstall hash every file of the pack, so they run on a worker thread,
off the event loop. So do the other routes that write a pack's state (a setup answer, a roster or
trigger deploy): the installed-pack ledger is read, changed and written back whole, and two writers
at once would drop one's change. On the loop they could never overlap; on threads, one lock
(``dashboard/handlers/packs.py``'s ``_PACK_WRITES``) keeps them one at a time.

So the rule, read from the source of every handler under ``dashboard/``: each call of a function
that writes a pack's state sits in a function the handler hands to ``asyncio.to_thread``, inside
its ``with _PACK_WRITES:``. The routes that make such calls are named below, so a new one is seen
and must follow the rule too.

Test list first: the closest test is
``test_an_install_scan_leaves_the_gateway_answering.py::test_a_setup_answer_waits_for_a_pack_import_writing_the_ledger``,
which holds a real import's ledger write and shows a setup answer waits for it. It cannot take the
other six routes: each would need its own held write, and it is a deep module, while this read of
the source runs in the quick tier.
"""

from __future__ import annotations

import ast
import textwrap

import pytest
import source_index

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: The functions that write a pack's state: its ledger record, its files, or what a deploy adds.
WRITERS = frozenset(
    {
        "import_pack",
        "import_onelink",
        "apply_update",
        "apply_uninstall",
        "deploy_roster",
        "deploy_triggers",
        "bind_answer",
        "record_install",
        "forget_install",
    }
)
#: Every route that calls one of them.
ROUTES = frozenset(
    {
        "api_pack_bundled_install",
        "api_pack_one_link",
        "api_pack_update",
        "api_pack_uninstall",
        "api_pack_roster_deploy",
        "api_pack_triggers_deploy",
        "api_pack_bindings",
    }
)
LOCK = "_PACK_WRITES"


def _name(node: ast.AST) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Name):
        return node.id
    return ""


def _writes(tree: ast.Module) -> tuple[set[str], list[str]]:
    """The handlers in *tree* that write a pack's state, and each write that breaks the rule."""
    routes: set[str] = set()
    problems: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef):
            continue
        calls = [
            node
            for node in ast.walk(fn)
            if isinstance(node, ast.Call) and _name(node.func) in WRITERS
        ]
        if not calls:
            continue
        routes.add(fn.name)
        handed = {
            _name(node.args[0])
            for node in ast.walk(fn)
            if isinstance(node, ast.Call) and _name(node.func) == "to_thread" and node.args
        }
        locked: set[int] = set()
        for inner in ast.walk(fn):
            if isinstance(inner, ast.FunctionDef) and inner.name in handed:
                for statement in inner.body:
                    if isinstance(statement, ast.With) and any(
                        _name(item.context_expr) == LOCK for item in statement.items
                    ):
                        locked |= {id(node) for node in ast.walk(statement)}
        problems += [
            f"{fn.name}, line {call.lineno}: {_name(call.func)} runs outside a worker thread's "
            f"`with {LOCK}:`"
            for call in calls
            if id(call) not in locked
        ]
    return routes, problems


def test_every_pack_write_in_a_route_runs_on_a_worker_thread_under_the_lock() -> None:
    routes: set[str] = set()
    problems: list[str] = []
    for path in source_index.package_files():
        if source_index.rel(path).startswith("src/personalclaw/dashboard/"):
            found, wrong = _writes(source_index.tree(path))
            routes |= found
            problems += [f"{source_index.rel(path)}: {p}" for p in wrong]
    assert routes == ROUTES, f"the routes that write a pack's state are now {sorted(routes)}"
    assert problems == []


@pytest.mark.parametrize(
    ("source", "wrong"),
    [
        pytest.param(
            """
            async def api_pack_bindings(request):
                pack = bind_answer(name, key, value)
            """,
            ["api_pack_bindings, line 3: bind_answer"],
            id="a-write-on-the-loop",
        ),
        pytest.param(
            """
            async def api_pack_roster_deploy(request):
                def deploy():
                    return deploy_roster(name)
                return await asyncio.to_thread(deploy)
            """,
            ["api_pack_roster_deploy, line 4: deploy_roster"],
            id="a-thread-without-the-lock",
        ),
        pytest.param(
            """
            async def api_pack_uninstall(request):
                def uninstall():
                    with _PACK_WRITES:
                        return apply_uninstall(name)
                await asyncio.to_thread(other)
                return uninstall()
            """,
            ["api_pack_uninstall, line 5: apply_uninstall"],
            id="the-lock-but-on-the-loop",
        ),
        pytest.param(
            """
            async def api_pack_one_link(request):
                def link_import():
                    with _PACK_WRITES:
                        return import_onelink(doc)
                return await asyncio.to_thread(link_import)
            """,
            [],
            id="the-rule",
        ),
    ],
)
def test_the_check_finds_a_pack_write_outside_the_lock(source: str, wrong: list[str]) -> None:
    routes, problems = _writes(ast.parse(textwrap.dedent(source)))
    assert len(routes) == 1
    assert [p.split(" runs ")[0] for p in problems] == wrong
