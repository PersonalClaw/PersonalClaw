"""A test's hostile value and its existence checks name no shared temp path.

A shared temp path is a file in the temp folder every process on the machine shares: a literal
``/tmp/...`` (or ``/private/tmp/...``, ``/var/tmp/...``), or a name joined to that folder or to
``tempfile.gettempdir()``. A test that asserts such a file is absent fails wherever anything else
left one there, whatever the code under test did. And a hostile value that would write or remove
such a file, if the defence it probes ever slipped, reaches outside the test, where a check on the
same path can't tell a slipped defence from one that held. A payload that removes the path its own
check reads passes when it runs. Both are fixed the same way: the value names a file under the
test's ``tmp_path`` that it would create if it ran, and the test asserts that file is absent.

:func:`findings` reads one module's source with :mod:`ast` and names, by line:

* an **existence check** (``exists``, ``is_file``, ``isfile``, ``lexists`` and the like, called
  as a method, as an ``os.path`` function or by a bare imported name) on a shared temp path. The
  path is spelled in the call, joined there (``Path("/tmp") / "x"``, ``os.path.join("/tmp", "x")``,
  ``Path(tempfile.gettempdir()) / "x"``, ``f"/tmp/{name}"``, ``"/tmp/" + name``), or bound to a
  name in the same function or at module level, the folder as much as the path;
* a **hostile value**: a string that names a shared temp path as the attacker's file, the one
  the value would make or remove if it ran (its name says ``pwn``, ``owned``, ``hijack``,
  ``hacked`` or ``exploit``: ``"; rm -rf /tmp/pwned; echo "``, ``--output=/tmp/pwned``, an
  archive member named ``/tmp/pwned.txt``).

The folder alone is no file a test could own, and a check of it passes
(``Path(tempfile.gettempdir()).exists()``). A string the test only reads names a shared path as
data, not as the attacker's file, and passes: a scanner's corpus (``rm -rf /tmp/build``), a command
a classifier judges (``cd /tmp/x && make``), an expected path (``/tmp/ws``), a refused source
(``/tmp/evil.git``). Docstrings and other bare string statements are prose, not values, and are not
read.

Every shape above has one of :data:`MARKERS` in its text, so a module without any can be skipped
unparsed.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass

#: A shared temp path: an absolute ``/tmp/``, ``/private/tmp/`` or ``/var/tmp/`` with a name after
#: it, not part of a longer path (``~/tmp/x`` and ``build/tmp/x`` are not shared).
SHARED = re.compile(r"(?<![\w.~/-])(?:/private)?(?:/var)?/tmp/[^\s\"'`;|&)]+")

#: The shared temp folder itself, as a whole string: ``/tmp``, ``/private/tmp/``, ``/var/tmp``.
FOLDER = re.compile(r"(?:/private)?(?:/var)?/tmp/?")

#: Text every shape :func:`findings` names has in it.
MARKERS = ("/tmp", "gettempdir")

#: Words a test gives the attacker's file.
_ATTACKER = re.compile(r"pwn|owned|hijack|hacked|exploit", re.IGNORECASE)

#: Calls that ask whether a path is there.
EXISTENCE = frozenset(
    {"exists", "lexists", "is_file", "is_dir", "is_symlink", "isfile", "isdir", "islink"}
)

_PATH_MODULES = frozenset({"os", "path", "os.path"})

#: Calls that make one path of their arguments, the first one first: ``Path("/tmp", "x")``,
#: ``os.path.join(tempfile.gettempdir(), "x")``.
_JOINERS = frozenset({"Path", "PurePath", "PosixPath", "PurePosixPath", "join"})

#: Calls and methods that hand back the path they are given, spelled another way:
#: ``str(p)``, ``os.path.abspath(p)``, ``p.resolve()``.
_SAME = frozenset(
    {"str", "fspath", "expanduser", "abspath", "realpath", "normpath", "resolve", "absolute"}
)

#: What a node names: ``("path", text)`` for a shared temp path, ``("folder", text)`` for the
#: shared temp folder itself.
Shared = tuple[str, str]


@dataclass(frozen=True)
class Finding:
    line: int
    kind: str  # "existence check" or "hostile value"
    text: str

    def __str__(self) -> str:
        return f"line {self.line}: {self.kind} names {self.text!r}"


def hostile(value: str) -> str | None:
    """The shared temp path *value* names in a hostile shape, else ``None``."""
    for found in SHARED.finditer(value):
        if _ATTACKER.search(found.group()):
            return found.group()
    return None


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


def _scope(body: list[ast.stmt]) -> Iterator[ast.AST]:
    """Every node of one scope: a nested function is a scope of its own, but its decorators and
    defaults are evaluated here, so they are read here."""
    stack: list[ast.AST] = []

    def push(node: ast.AST) -> None:
        if isinstance(node, _FUNCTIONS):
            stack.extend(node.decorator_list)
            stack.extend(node.args.defaults)
            stack.extend(d for d in node.args.kw_defaults if d is not None)
        else:
            stack.append(node)

    for stmt in body:
        push(stmt)
    while stack:
        node = stack.pop()
        yield node
        for child in ast.iter_child_nodes(node):
            push(child)


def _text(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _join(base: Shared | None, parts: list[ast.expr]) -> Shared | None:
    """*base* with *parts* joined to it: a shared path stays that path, and the folder with a name
    joined to it is a shared path."""
    if base is None or base[0] == "path" or not parts:
        return base
    name = _text(parts[0])
    if name == "":
        return base
    return ("path", f"{base[1]}/{name if name is not None else '...'}")


def _fstring(node: ast.JoinedStr) -> Shared | None:
    """An f-string's shared temp path: one in its text, or the folder its text starts with and a
    value after it (``f"/tmp/{name}"``)."""
    for part in node.values:
        found = SHARED.search(_text(part) or "")
        if found:
            return ("path", found.group())
    head = _text(node.values[0]) if node.values else None
    if head and head.endswith("/") and FOLDER.fullmatch(head) and len(node.values) > 1:
        return ("path", head + "{...}")
    return None


def _operated(node: ast.BinOp, names: dict[str, Shared]) -> Shared | None:
    """A shared temp path made with an operator: joined with ``/``, added to as text
    (``"/tmp/" + name``, ``folder + "/x"``), or formatted with ``%``."""
    left = _shared(node.left, names)
    if isinstance(node.op, ast.Div):
        return _join(left, [node.right])
    if left is None or left[0] == "path":
        return left if isinstance(node.op, (ast.Add, ast.Mod)) else None
    before, after = _text(node.left) or "", _text(node.right) or ""
    if isinstance(node.op, ast.Add) and (before.endswith("/") or after.startswith("/")):
        return ("path", f"{left[1]}/{after.lstrip('/') or '...'}")
    return None


def _shared(node: ast.AST, names: dict[str, Shared]) -> Shared | None:
    """The shared temp path or folder *node* is, when it is one: a string, an f-string, a name bound
    to one, or one made, joined or respelled by a call (see :data:`_JOINERS`, :data:`_SAME`)."""
    text = _text(node)
    if text is not None:
        if FOLDER.fullmatch(text):
            return ("folder", text.rstrip("/"))
        found = SHARED.search(text)
        return ("path", found.group()) if found else None
    if isinstance(node, ast.JoinedStr):
        return _fstring(node)
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if isinstance(node, ast.BinOp):
        return _operated(node, names)
    if not isinstance(node, ast.Call):
        return None
    func = node.func
    called = _dotted(func).rpartition(".")[2]
    if called == "gettempdir" and not node.args:
        return ("folder", "gettempdir()")
    if called in _JOINERS and node.args:
        return _join(_shared(node.args[0], names), node.args[1:])
    if isinstance(func, ast.Attribute) and func.attr == "joinpath":
        return _join(_shared(func.value, names), node.args)
    if isinstance(func, ast.Attribute) and func.attr == "format":
        return _shared(func.value, names)
    if called in _SAME:
        if node.args:
            return _shared(node.args[0], names)
        if isinstance(func, ast.Attribute):
            return _shared(func.value, names)
    return None


def _bindings(
    body: list[ast.stmt], outer: dict[str, Shared], params: set[str]
) -> dict[str, Shared]:
    """The names one scope sees bound to a shared temp path or folder: the outer scope's that it
    neither takes as a parameter nor binds itself, and its own. A name the scope binds to one
    anywhere counts as bound all through it, since a check can sit between two assignments."""
    nodes = list(_scope(body))
    local = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    hidden = params | local
    bound = {name: value for name, value in outer.items() if name not in hidden}
    assigns = sorted(
        (n for n in nodes if isinstance(n, (ast.Assign, ast.AnnAssign, ast.NamedExpr))),
        key=lambda n: (n.lineno, n.col_offset),
    )
    for node in assigns:
        found = _shared(node.value, bound) if node.value is not None else None
        if not found:
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Name):
                bound[target.id] = found
    return bound


def _prose(tree: ast.AST) -> set[int]:
    """The ids of string constants that are statements of their own: docstrings and the like."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


def _checked(call: ast.Call, names: dict[str, Shared]) -> str | None:
    """The shared temp path *call* asks about, when it is an existence check of one."""
    func = call.func
    operands: list[ast.AST] = list(call.args[:1])
    if isinstance(func, ast.Attribute) and func.attr in EXISTENCE:
        if _dotted(func.value) not in _PATH_MODULES:
            operands.append(func.value)
    elif not (isinstance(func, ast.Name) and func.id in EXISTENCE):
        return None
    for operand in operands:
        found = _shared(operand, names)
        if found and found[0] == "path":
            return found[1]
    return None


def _params(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    return {arg.arg for arg in ast.walk(node.args) if isinstance(arg, ast.arg)}


def findings(source: str) -> list[Finding]:
    """Each existence check and hostile value in *source* that names a shared temp path."""
    tree = ast.parse(source)
    prose = _prose(tree)
    module = _bindings(tree.body, {}, set())
    scopes = [(tree.body, module)] + [
        (node.body, _bindings(node.body, module, _params(node)))
        for node in ast.walk(tree)
        if isinstance(node, _FUNCTIONS)
    ]
    found: set[Finding] = set()
    for body, names in scopes:
        for node in _scope(body):
            if isinstance(node, ast.Call) and (path := _checked(node, names)):
                found.add(Finding(node.lineno, "existence check", path))
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and id(node) not in prose
                and (path := hostile(node.value))
            ):
                found.add(Finding(node.lineno, "hostile value", path))
    return sorted(found, key=lambda f: (f.line, f.kind, f.text))
