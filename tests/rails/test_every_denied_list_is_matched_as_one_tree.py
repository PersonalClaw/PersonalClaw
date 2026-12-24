"""Every match of a host against a Denied list says that the list denies.

``net.guard.host_matches`` reads an entry of the Allowed hosts and one of the Denied hosts by
different rules, and only its caller knows which list it hands over: ``denies=True`` says so. A
call that forgets it still runs and still matches the plain names, so nothing else would show it.
This reads every call in the package, so a new one is held to it from its first day.

A call whose list names neither side is asked to name it, or to hand on the ``denies=`` it was
given: a ``denies=False`` of its own there says something nobody can check.
"""

from __future__ import annotations

import ast
from collections import Counter

import pytest
import source_index

# closest: tests/rails/test_network_clients_ask_the_guard_rail_tree.py; not extended because that one holds who opens a client, and this one what a list is handed over as  # noqa: E501
pytestmark = pytest.mark.quick

MATCHER = "host_matches"
#: The calls with a Denied list this began with, by module. A floor: a scan that lost one is red.
FLOOR = {"net/guard.py": 2, "net/policy.py": 1, "run_bounds.py": 2}
#: What names a list that denies, and one that allows, in the words the calls use. The metadata
#: service's names are refused as the owner's Denied hosts are. *declared* is what a caller's
#: consent covers.
_DENIES = ("deny", "denied", "denies", "disallow", "metadata")
_ALLOWS = ("allow", "declared")


def _names(tree: ast.AST) -> set[str]:
    """What this module calls the matcher: its own name, and any it was imported under."""
    return {MATCHER} | {
        alias.asname
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.name == MATCHER and alias.asname
    }


def _side(call: ast.Call) -> str:
    """Which list the call hands over, by the names in it."""
    handed = [*call.args[1:], *(k.value for k in call.keywords if k.arg != "denies")]
    said = " ".join(ast.unparse(value) for value in handed).lower()
    if any(word in said for word in _DENIES):
        return "denied"
    return "allowed" if any(word in said for word in _ALLOWS) else "unsaid"


def denied_calls(tree: ast.AST) -> tuple[list[int], list[str]]:
    """The lines that match against a Denied list, and what is wrong with any call."""
    names = _names(tree)
    lines: list[int] = []
    wrong: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")) not in names:
            continue
        given = next((k.value for k in node.keywords if k.arg == "denies"), None)
        says = given.value if isinstance(given, ast.Constant) else None
        side = _side(node)
        if side == "denied":
            lines.append(node.lineno)
            if says is not True:
                wrong.append(f"{node.lineno}: a Denied list without denies=True")
        elif side == "allowed" and says is True:
            wrong.append(f"{node.lineno}: an Allowed list with denies=True")
        elif side == "unsaid" and (given is None or says is False):
            wrong.append(f"{node.lineno}: a list that says neither; name it or hand denies= on")
    return lines, wrong


def test_every_match_against_a_denied_list_says_that_it_denies() -> None:
    found: Counter[str] = Counter()
    wrong: list[str] = []
    for path in source_index.package_files():
        if MATCHER not in source_index.text(path):
            continue
        where = source_index.rel(path)
        lines, bad = denied_calls(source_index.tree(path))
        for module in FLOOR:
            if where.endswith(f"personalclaw/{module}"):
                found[module] += len(lines)
        wrong.extend(f"{where}:{said}" for said in bad)
    assert not wrong, "host_matches is not told which list it reads:\n" + "\n".join(wrong)
    short = {module: found[module] for module, least in FLOOR.items() if found[module] < least}
    assert not short, f"the scan sees fewer calls than there were, so it proves nothing: {short}"


@pytest.mark.parametrize(
    ("call", "is_wrong"),
    [
        ("host_matches(host, policy.deny_hosts)", True),
        ("host_matches(host, tuple(policy.deny_hosts), denies=False)", True),
        ("guard.host_matches(host, denied)", True),
        ("matches(host, policy.deny_hosts)", True),
        ("host_matches(host, METADATA_SERVICE_HOSTS)", True),
        ("host_matches(host, entries)", True),
        ("host_matches(host, entries, denies=False)", True),
        ("host_matches(host, policy.disallowed_hosts)", True),
        ("host_matches(host, policy.allow_hosts, denies=True)", True),
        ("host_matches(host, policy.deny_hosts, denies=True)", False),
        ("matches(host, denied, denies=True)", False),
        ("host_matches(host, policy.allow_hosts)", False),
        ("host_matches(host, tuple(declared))", False),
        ("host_matches(host, entries, denies=denies)", False),
    ],
)
def test_a_planted_call_is_judged_by_the_list_it_hands_over(call, is_wrong) -> None:
    planted = f"from personalclaw.net.guard import host_matches as matches\n{call}\n"
    assert bool(denied_calls(ast.parse(planted))[1]) is is_wrong
