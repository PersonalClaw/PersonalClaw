"""Every reader of a chat reads it through the chat log, or is listed with why it does not yet.

A chat is read in one way (``chat_log.ChatLog``): its messages, the dialogue a model reads, its
text for search, its record, the list of chats and one part. When what a transcript holds changes
(the event log, #4017), only that reader changes, never every module that reads a chat. Until each
reader has moved (#4014), this rail is the census: it names every function in the package that
reaches a chat some other way, and each is listed in :data:`BASELINE` with why. A new one fails by
name until it reads through the chat log or is listed, and the list only shrinks.

A function reaches a chat some other way when it

- reads a ``conversation_log`` attribute (the dashboard's state, the context builder's, a mixin's),
  by name or through ``getattr``, or the gateway's ``conv_log``; or is handed one, as a parameter
  or a keyword;
- names ``ConversationLog`` (``personalclaw.history``): builds one, or takes, returns or publishes
  one, in a quoted annotation too; except a room's or an evaluation run's own log, over a folder
  that holds no chat (:data:`_OWN_STORES`);
- or names a chat's file: ``history.session_path``, ``history.SESSIONS_DIR_NAME`` or
  ``session_map.transcript_path``, in its own module too (a room's own ``store.transcript_path``
  is a room's, and is not matched).

The chat log itself, the chat's record (``chat_record``) and the history module that keeps both
today are where a chat is kept, and are not read here (:data:`_OWN`).
"""

from __future__ import annotations

import ast
from collections.abc import Iterator

import pytest
import site_baseline
import source_index

pytestmark = pytest.mark.deep


BASELINE = "tests/rails/baselines/chat-readers.sites.jsonl"

#: Where a chat is kept: the one reader, the record, and the module that keeps the rows today
#: (``history``, whose ``ConversationLog`` the chat log reads through until the event log).
_OWN = frozenset(
    {
        "src/personalclaw/chat_log.py",
        "src/personalclaw/chat_record.py",
        "src/personalclaw/history.py",
    }
)
#: Stores that build a ``ConversationLog`` over their own folder, which holds no chat.
_OWN_STORES = frozenset({"src/personalclaw/eval/runner.py"})
_OWN_STORE_PREFIXES = ("src/personalclaw/rooms/",)
#: The names of a chat's file, by the module that defines each.
_FILE_NAMES = {
    "personalclaw.history": frozenset({"session_path", "SESSIONS_DIR_NAME"}),
    "personalclaw.session_map": frozenset({"transcript_path"}),
}
_LOG_CLASS = ("personalclaw.history", "ConversationLog")


def _package(rel: str, level: int) -> str:
    """The package a relative import of *level* dots in the module at *rel* starts from."""
    parts = rel.removeprefix("src/").removesuffix(".py").split("/")
    return ".".join(parts[: len(parts) - level])


def _loaded(value: ast.AST) -> str | None:
    """The module an ``importlib.import_module("…")`` or ``__import__("…")`` call loads."""
    if not (isinstance(value, ast.Call) and value.args):
        return None
    func, first = value.func, value.args[0]
    called = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
    if called in ("import_module", "__import__") and isinstance(first, ast.Constant):
        return str(first.value)
    return None


def _bound(tree: ast.AST, rel: str) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """What *tree* binds by import: names of modules (``history`` → ``personalclaw.history``),
    and names imported from a module (``session_path`` → its module and name). A relative import
    is resolved from *rel*, and a module loaded by name is bound too."""
    modules: dict[str, str] = {}
    names: dict[str, tuple[str, str]] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    modules[alias.asname] = alias.name
                else:
                    modules[alias.name.split(".")[0]] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(p for p in (_package(rel, node.level), node.module) if p)
            for alias in node.names:
                names[alias.asname or alias.name] = (base, alias.name)
        elif isinstance(node, ast.Assign) and (module := _loaded(node.value)):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    modules[target.id] = module
    return modules, names


def _qualified(node: ast.AST, modules: dict[str, str], names: dict[str, tuple[str, str]]):
    """The ``(module, name)`` a name or a dotted expression (``history.session_path``,
    ``personalclaw.history.session_path``) names, else ``None``."""
    attrs: list[str] = []
    while isinstance(node, ast.Attribute):
        attrs.insert(0, node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    if node.id in names:
        prefix = ".".join(names[node.id])
    elif node.id in modules and attrs:
        prefix = modules[node.id]
    else:
        return None
    if not attrs:
        return names[node.id]
    full = ".".join((prefix, *attrs))
    return tuple(full.rsplit(".", 1))


#: The attribute, parameter and keyword names of a chat's log: the dashboard's and the context
#: builder's ``conversation_log``, and the gateway's ``conv_log``.
_LOG_NAMES = frozenset({"conversation_log", "conv_log"})


def _quoted(value: str, names: dict[str, tuple[str, str]]) -> bool:
    """Whether a quoted annotation (``"ConversationLog | None"``) names the log class."""
    if _LOG_CLASS[1] not in value:
        return False
    try:
        tree = ast.parse(value, mode="eval")
    except SyntaxError:
        return False
    return any(
        isinstance(node, ast.Name) and names.get(node.id) == _LOG_CLASS for node in ast.walk(tree)
    )


def _own_store(rel: str) -> bool:
    return rel in _OWN_STORES or rel.startswith(_OWN_STORE_PREFIXES)


def _reaches(node: ast.AST, modules, names, rel: str) -> bool:
    if isinstance(node, ast.Attribute) and node.attr in _LOG_NAMES:
        return True
    if isinstance(node, ast.arg) and node.arg in _LOG_NAMES:
        return True
    if isinstance(node, ast.keyword) and node.arg in _LOG_NAMES:
        return not _own_store(rel)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if node.value in _LOG_NAMES:
            return True
        return _quoted(node.value, names) and not _own_store(rel)
    if isinstance(node, ast.Name) and _here(rel, node.id):
        return True
    named = _qualified(node, modules, names)
    if named is None:
        return False
    module, name = named
    if name in _FILE_NAMES.get(module, ()):
        return True
    return (module, name) == _LOG_CLASS and not _own_store(rel)


def _here(rel: str, name: str) -> bool:
    """Whether *name*, unqualified in the module at *rel*, is that module's own name of a chat's
    file (``transcript_path`` in ``session_map.py``)."""
    module = rel.removeprefix("src/").removesuffix(".py").replace("/", ".")
    return name in _FILE_NAMES.get(module, ())


def _functions(tree: ast.AST) -> Iterator[tuple[str, list[ast.AST]]]:
    """Each function or method with the nodes directly in it (a nested function's are its own),
    by qualified name; the module's top level as ``<module>``."""

    def walk(node: ast.AST, scope: str, mine: list[ast.AST]) -> Iterator[tuple[str, list]]:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = child.name if scope == "<module>" else f"{scope}.{child.name}"
                theirs: list[ast.AST] = []
                yield from walk(child, inner, theirs)
                yield inner, theirs
            else:
                mine.append(child)
                yield from walk(child, scope, mine)

    top: list[ast.AST] = []
    yield from walk(tree, "<module>", top)
    yield "<module>", top


def readers(trees: list[tuple[str, ast.AST]]) -> list[str]:
    """Each function in *trees* (``(path, tree)`` pairs) that reaches a chat other than through
    the chat log, as ``path::function``."""
    found: set[str] = set()
    for rel, tree in trees:
        if rel in _OWN:
            continue
        modules, names = _bound(tree, rel)
        for scope, nodes in _functions(tree):
            if any(_reaches(node, modules, names, rel) for node in nodes):
                found.add(f"{rel}::{scope}")
    return sorted(found)


def _tree() -> list[tuple[str, ast.AST]]:
    return [(source_index.rel(path), tree) for path, tree in source_index.package_trees()]


def test_every_chat_reader_uses_the_chat_log_or_is_listed_with_why() -> None:
    trees = _tree()
    # Every module it passes over is one that exists: a moved or renamed one fails here, rather
    # than passing its readers over unread. The index's walk floors hold the walk itself.
    scanned = {rel for rel, _ in trees}
    assert not _OWN - scanned, _OWN - scanned
    assert not _OWN_STORES - scanned, _OWN_STORES - scanned
    assert any(rel.startswith(_OWN_STORE_PREFIXES) for rel in scanned), _OWN_STORE_PREFIXES
    site_baseline.check(readers(trees), BASELINE)


_PLANTED = """
import importlib
import personalclaw.history
from personalclaw import history
from personalclaw.history import ConversationLog, session_path
from personalclaw.session_map import transcript_path
from personalclaw.rooms import store as rooms_store
from ..history import SESSIONS_DIR_NAME as FOLDER

loaded = importlib.import_module("personalclaw.history")


def by_state(state):
    return state.conversation_log.read_messages("dashboard:x")


def by_getattr(state):
    return getattr(state, "conversation_log", None)


def the_gateways(gateway):
    return gateway.conv_log.recent("dashboard:x")


def builds():
    return ConversationLog().recent("dashboard:x")


def typed(log: "ConversationLog | None"):
    return log


def handed_a_parameter(conversation_log):
    return conversation_log


def by_path(key):
    return session_path(key).read_text()


def by_module(key):
    return history.session_path(key).exists()


def dotted(key):
    return personalclaw.history.session_path(key)


def relative(home):
    return home / FOLDER


def by_loaded(home):
    return home / loaded.SESSIONS_DIR_NAME


def the_map(sid):
    return transcript_path(sid)


def handed(ctx):
    return ctx.build(conversation_log=None)


def a_room(room_id):
    return rooms_store.transcript_path(room_id)


def through_the_log(chat_log):
    return chat_log.messages("dashboard:x")


class Mixin:
    def a_method(self):
        return self.conversation_log
"""

_NAMED = (
    "Mixin.a_method",
    "builds",
    "by_getattr",
    "by_loaded",
    "by_module",
    "by_path",
    "by_state",
    "dotted",
    "handed",
    "handed_a_parameter",
    "relative",
    "the_gateways",
    "the_map",
    "typed",
)


def test_a_planted_reader_is_named_and_one_through_the_chat_log_is_not() -> None:
    found = readers([("src/personalclaw/dashboard/planted.py", ast.parse(_PLANTED))])
    assert found == [f"src/personalclaw/dashboard/planted.py::{name}" for name in _NAMED], found


def test_the_session_maps_own_use_of_its_path_is_named() -> None:
    own = (
        "def transcript_path(sid):\n    return sid\n\n\n"
        "def read(sid):\n    return transcript_path(sid)\n"
    )
    found = readers([("src/personalclaw/session_map.py", ast.parse(own))])
    assert found == ["src/personalclaw/session_map.py::read"], found


def test_a_room_or_an_evaluation_building_its_own_log_is_no_chat_reader() -> None:
    own = (
        "from personalclaw.history import ConversationLog\n\n\n"
        "def log(d, ctx):\n    ctx.build(conversation_log=ConversationLog(d))\n"
    )
    for rel in ("src/personalclaw/rooms/store.py", "src/personalclaw/eval/runner.py"):
        assert readers([(rel, ast.parse(own))]) == [], rel
    assert readers([("src/personalclaw/x.py", ast.parse(own))]) == ["src/personalclaw/x.py::log"]


def test_a_new_reader_fails_the_baseline_by_name() -> None:
    planted = "src/personalclaw/planted.py::by_state"
    try:
        site_baseline.check([*readers(_tree()), planted], BASELINE, None, prune=False)
    except AssertionError as exc:
        assert planted in str(exc), exc
    else:
        raise AssertionError("a chat reader the baseline does not list passed")
