"""Settled product decisions are superseded, never rewritten: the rules on this repository's own
``docs/decisions/`` (``docs/decisions/README.md``).

* Every decision there is in the shape its README gives, and the folder holds nothing else
  but what git ignores.
* The change rewrote or deleted no decision its base held: the commit ``BASE_SHA`` names (the
  rails job's ``base`` step fetches it), else the merge-base of ``HEAD`` and ``origin/main``. With
  neither, as in a single-commit checkout, the comparison is skipped and says why. A ``BASE_SHA``
  this clone lacks fails, rather than passing on nothing.

These two tests lived in ``tests/test_product_decisions_are_superseded_not_rewritten.py``, where a
suite shard's single-commit checkout had no base, so the comparison skipped on every Linux pull
request. In the rails job it always has one. That module keeps the tests that drive both rules on
a repository of their own, and ``tests/product_decisions.py`` holds what both read. The closest
existing test is ``tests/rails/test_changelog_lines_are_files_of_their_own_tree.py``, the rail
that compares the change's CHANGELOG.md with the same base.
"""

from __future__ import annotations

import os
import subprocess

import pytest
import source_index
from product_decisions import (
    FOLDER,
    SEEDED,
    at_commit,
    base_commit,
    in_tree,
    problems,
    rewrites,
    strays,
)
from rails_repo import REPO

pytestmark = pytest.mark.quick

DECISIONS = REPO / "docs" / "decisions"


def _files_here() -> list[str]:
    """The files under this checkout's folder, relative to it: every one the docs walk holds but
    those git ignores (a ``.DS_Store`` a file browser left, an editor's swap file), which no change
    holds."""
    on_disk = {
        path.relative_to(DECISIONS).as_posix()
        for path in source_index.under(source_index.docs_files(), DECISIONS)
    }
    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", FOLDER],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    kept = {path[len(FOLDER) + 1 :] for path in listed.split("\0") if path}
    return sorted(on_disk & kept)


def test_every_decision_is_in_the_shape_its_readme_gives() -> None:
    """And the folder holds nothing else: its README says ``README.md`` is its only other file."""
    assert strays(_files_here()) == []
    files = in_tree(REPO)
    assert len(files) >= SEEDED, f"{FOLDER} holds {len(files)} decisions, seeded with {SEEDED}"
    assert problems(files) == []


def test_no_settled_decision_was_rewritten_or_deleted_since_the_base() -> None:
    base = base_commit(REPO, os.environ)
    if base is None:
        pytest.skip(
            f"no base to compare {FOLDER} with: BASE_SHA is unset and this clone has no "
            "merge-base with origin/main (a single-commit checkout)"
        )
    assert rewrites(at_commit(REPO, base), in_tree(REPO)) == []
