"""Settled product decisions are superseded, never rewritten: the rules driven on a repository of
their own.

``docs/decisions/`` holds one file per settled product decision, and its ``README.md`` says how to
add one and how to change one. A settled decision is the record later changes build on, so it is
never edited in place and never deleted. A change adds a new decision whose ``supersedes`` names
the old slug, and in the same change sets the old file's ``status`` to ``superseded`` and its
``superseded_by`` to the new slug. Those two fields are the only edits an existing file takes.

Two halves hold it, both read by ``tests/product_decisions.py``:

* **The shape**: every file is named ``<yyyy-mm-dd>-<slug>.md``, opens with the five front-matter
  keys in order, has the three sections, and every ``supersedes`` and ``superseded_by`` names a
  file here that names it back.
* **The comparison with the base of the change**: the commit ``BASE_SHA`` names when it is set,
  otherwise ``git merge-base HEAD origin/main``. Every file present at the base is still here, with
  everything but its ``status`` and ``superseded_by`` lines byte for byte the same. A ``BASE_SHA``
  that names a commit this clone lacks fails, rather than passing on nothing.

The tests here drive both halves on a temporary repository, so neither depends on this
repository's history. The real folder's are a rail,
``tests/rails/test_product_decisions_are_superseded_not_rewritten_tree.py``, which runs in the
rails job: it has the change's base, where a suite shard's single-commit checkout has none.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest
from product_decisions import (
    FOLDER,
    NAME,
    README,
    BaseNotFound,
    at_commit,
    base_commit,
    in_tree,
    parse,
    problems,
    rewrites,
    strays,
)

#: This checkout, whose decisions seed the fixture repository below.
REPO = Path(__file__).resolve().parents[1]


# ── the rail, driven on a repository of its own ──────────────────────────────────────────────

_IDENT = (
    "-c",
    "user.name=Decision Test",
    "-c",
    "user.email=decisions@test.invalid",
    "-c",
    "core.hooksPath=/dev/null",
    "-c",
    "commit.gpgsign=false",
)

SETTLED = "2026-10-01-one-way.md"
SUCCESSOR = "2026-10-02-two-ways.md"


def _decision(
    title: str,
    day: str,
    *,
    status: str = "accepted",
    supersedes: str = "",
    superseded_by: str = "",
    text: str = "We do it one way.",
) -> str:
    fields = {
        "title": title,
        "date": day,
        "status": status,
        "supersedes": supersedes,
        "superseded_by": superseded_by,
    }
    head = [f"{key}: {value}" if value else f"{key}:" for key, value in fields.items()]
    return "\n".join(
        [
            "---",
            *head,
            "---",
            "",
            "## Decision",
            "",
            text,
            "",
            "## Why",
            "",
            "One way is easier to trust.",
            "",
            "## What it rules out",
            "",
            "- A second way.",
            "",
        ]
    )


def _run(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *_IDENT, *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return done.stdout.strip()


def _write(root: Path, files: Mapping[str, str]) -> None:
    for name, text in files.items():
        path = root / FOLDER / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _commit(root: Path, message: str) -> str:
    _run(root, "add", "-A")
    _run(root, "commit", "-q", "-m", message)
    return _run(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository whose ``main`` (and its ``origin/main``) holds this repository's decisions as
    they are now, checked out on a branch made from it."""
    root = tmp_path / "repo"
    root.mkdir()
    _run(root, "init", "-q", "-b", "main")
    _write(root, {README: "# Decisions\n", **in_tree(REPO)})
    _commit(root, "the settled decisions")
    _run(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    _run(root, "checkout", "-q", "-b", "change")
    return root


def _against_the_base(root: Path) -> list[str]:
    base = base_commit(root, {})
    assert base is not None, "the fixture's branch has a merge-base with origin/main"
    return rewrites(at_commit(root, base), in_tree(root))


def _accepted(root: Path) -> tuple[str, str]:
    """The first seeded decision still accepted, as (file name, text)."""
    for name, text in sorted(in_tree(root).items()):
        doc = parse(text)
        if doc is not None and doc[0]["status"] == "accepted":
            return name, text
    raise AssertionError(f"no accepted decision in {FOLDER} to plant against")


def _set(text: str, key: str, value: str) -> str:
    """*text* with its front-matter line for *key* set to *value*."""
    lines = text.split("\n")
    end = lines.index("---", 1)
    at = next(i for i in range(1, end) if lines[i].partition(":")[0] == key)
    lines[at] = f"{key}: {value}"
    return "\n".join(lines)


def test_editing_a_seed_decisions_text_in_place_is_red(repo: Path) -> None:
    name, text = _accepted(repo)
    edited = text.replace("## Decision\n\n", "## Decision\n\nNot any more.\n\n", 1)
    assert edited != text
    _write(repo, {name: edited})
    _commit(repo, "edit the decision in place")
    assert problems(in_tree(repo)) == [], "the shape alone cannot see an in-place edit"
    found = _against_the_base(repo)
    assert len(found) == 1 and found[0].startswith(f"{name}: its text changed"), found


def test_superseding_a_seed_decision_with_a_new_file_and_the_flip_is_green(repo: Path) -> None:
    name, text = _accepted(repo)
    match = NAME.match(name)
    assert match is not None
    slug = match.group(2)
    successor = "2026-10-20-a-new-answer.md"
    flipped = _set(_set(text, "status", "superseded"), "superseded_by", "a-new-answer")
    _write(
        repo,
        {name: flipped, successor: _decision("A new answer", "2026-10-20", supersedes=slug)},
    )
    _commit(repo, "supersede the decision with a new one")
    assert _against_the_base(repo) == []
    assert problems(in_tree(repo)) == []


def test_deleting_a_seed_decision_is_red(repo: Path) -> None:
    name, _ = _accepted(repo)
    _run(repo, "rm", "-q", f"{FOLDER}/{name}")
    _commit(repo, "delete the decision")
    found = _against_the_base(repo)
    assert len(found) == 1 and found[0].startswith(f"{name}: deleted"), found


def test_rewording_a_seed_decisions_title_is_red(repo: Path) -> None:
    name, text = _accepted(repo)
    doc = parse(text)
    assert doc is not None
    _write(repo, {name: _set(text, "title", f"{doc[0]['title']}, mostly")})
    found = _against_the_base(repo)
    assert len(found) == 1 and found[0].startswith(f"{name}: title changed"), found


def test_editing_the_readme_is_not_a_rewrite(repo: Path) -> None:
    _write(repo, {README: "# Decisions\n\nHow to add one.\n"})
    _commit(repo, "say more in the readme")
    assert _against_the_base(repo) == []


def test_a_slug_that_names_no_file_is_red() -> None:
    files = {SETTLED: _decision("One way", "2026-10-01", supersedes="no-such-decision")}
    assert problems(files) == [
        f"{SETTLED}: its supersedes names 'no-such-decision', and no decision here has it"
    ]


def test_a_flip_its_successor_does_not_answer_is_red() -> None:
    files = {
        SETTLED: _decision("One way", "2026-10-01", status="superseded", superseded_by="two-ways"),
        SUCCESSOR: _decision("Two ways", "2026-10-02"),
    }
    assert problems(files) == [
        f"{SETTLED}: its superseded_by names 'two-ways', which does not supersede 'one-way'"
    ]


def test_a_superseded_status_with_no_successor_is_red() -> None:
    found = problems({SETTLED: _decision("One way", "2026-10-01", status="superseded")})
    assert len(found) == 1 and "superseded exactly when superseded_by names" in found[0], found


def test_a_file_out_of_shape_is_red() -> None:
    found = problems(
        {
            "one-way.md": _decision("One way", "2026-10-01"),
            "2026-10-03-no-front-matter.md": "## Decision\n",
            "2026-10-04-wrong-day.md": _decision("Wrong day", "2026-10-05"),
        }
    )
    assert found == [
        "2026-10-03-no-front-matter.md: it opens with no front matter of `key: value` lines",
        "2026-10-04-wrong-day.md: its date is '2026-10-05', and its name says 2026-10-04",
        "one-way.md: a decision file is named <yyyy-mm-dd>-<slug>.md",
    ]


def test_a_file_that_is_no_decision_or_one_below_the_folder_is_red() -> None:
    """The folder's own README and decisions pass; a note of another kind and a decision filed in
    a folder below are refused, each by name."""
    assert strays([README, SETTLED, SUCCESSOR]) == []
    found = strays([README, SETTLED, "notes.txt", "drafts/2026-10-03-later.md"])
    assert len(found) == 2, found
    assert found[0].startswith("drafts/2026-10-03-later.md: a file in a folder below"), found
    assert found[1].startswith("notes.txt: not a decision"), found


def test_the_base_is_the_commit_base_sha_names(repo: Path) -> None:
    main = _run(repo, "rev-parse", "main")
    assert base_commit(repo, {"BASE_SHA": main}) == main
    with pytest.raises(BaseNotFound):
        base_commit(repo, {"BASE_SHA": "0" * 40})


def test_a_clone_with_no_origin_main_has_no_base(repo: Path) -> None:
    _run(repo, "update-ref", "-d", "refs/remotes/origin/main")
    assert base_commit(repo, {}) is None
