"""``tests/tiers.txt``'s tiers, applied at collection.

A test module that does not name its tier in its own ``pytestmark`` has one line in the list,
``<quick|deep> <path from the repository root>`` (tools/ci/tier.py's ``TIER_LIST``). This adds
``pytest.mark.<tier>`` to each of the module's tests as it is collected, before any
``pytest_collection_modifyitems`` hook, so ``-m quick`` and ``-m deep`` select a listed module as
they select one that names its own mark. tools/ci/tier.py's census reads the same list for the
quick and deep commands, and the tier rail holds the two readers to one answer
(tests/rails/test_every_test_module_names_its_tier_tree.py).

A list this cannot read stops the run: collecting with a module's tier unread would run it in
neither tier's selection, or in both. The rule's other failures (a path twice, a path that is no
test module, a module with a tier of its own as well) are the tier rail's to report.

:class:`Guard` holds the session to the same answer: a test under ``tests/`` that reaches the
deselection with no tier mark, or both, stops the run naming it (:func:`untiered`). The census
reads files, and only this sees what collection made of them: a line whose path is spelled
otherwise than the module's own would leave its tests with no tier, and ``-m quick`` would drop
them without a word. A tree whose root holds no list, a nested run's in a temporary folder, is
not held.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pytest

LIST = "tests/tiers.txt"
TIERS = ("quick", "deep")
_LISTED = pytest.StashKey[dict[str, str]]()
_HELD = pytest.StashKey[bool]()


def read(text: str) -> dict[str, str]:
    """The list's text as path -> tier; a line that is not ``<quick|deep> <path>`` stops the run.
    ``#`` starts a comment, a whole line's or a line's tail."""
    listed: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        words = line.split()
        if len(words) != 2 or words[0] not in TIERS:
            raise pytest.UsageError(
                f"{LIST}:{number}: {raw.strip()!r} is not `<quick|deep> <path>`"
            )
        listed[words[1]] = words[0]
    return listed


def configure(config: pytest.Config) -> None:
    """Read the list of the run's root once; a root without one lists nothing."""
    path = Path(config.rootpath) / LIST
    config.stash[_LISTED] = read(path.read_text(encoding="utf-8")) if path.is_file() else {}
    config.stash[_HELD] = path.is_file()


def apply(item: pytest.Item) -> None:
    """Add the listed tier's mark to *item* when its module is listed."""
    listed = item.config.stash.get(_LISTED, {})
    if not listed:
        return
    try:
        rel = Path(item.path).relative_to(item.config.rootpath).as_posix()
    except ValueError:
        return
    tier = listed.get(rel)
    if tier is not None:
        item.add_marker(getattr(pytest.mark, tier))


def untiered(items: Iterable[pytest.Item], root: Path) -> list[str]:
    """Each test under *root*'s ``tests/`` that carries no tier mark, or both, as
    ``<node id>: <what>``; a test elsewhere (a package's) is not judged here."""
    tests = Path(root) / "tests"
    out = []
    for item in items:
        try:
            Path(item.path).relative_to(tests)
        except ValueError:
            continue
        tiers = {mark.name for mark in item.iter_markers() if mark.name in TIERS}
        if len(tiers) != 1:
            out.append(f"{item.nodeid}: {'both tiers' if tiers else 'no tier'}")
    return out


class Guard:
    """Stops the session, before ``-m`` deselects anything, when a test under ``tests/`` has no
    tier or two (:func:`untiered`)."""

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        if not config.stash.get(_HELD, False):
            return
        bad = untiered(items, config.rootpath)
        if bad:
            shown = [*bad[:20], *([f"... and {len(bad) - 20} more"] if len(bad) > 20 else [])]
            raise pytest.UsageError(
                "\n  ".join(
                    [
                        f"{len(bad)} test(s) under tests/ reach collection with no tier or two"
                        f" (tests/tier_list.py; {LIST} or the module's own pytestmark):",
                        *shown,
                    ]
                )
            )
