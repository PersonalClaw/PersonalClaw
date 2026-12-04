"""A change's CHANGELOG line is a file of its own, under ``changelog.d/``, not a line of
CHANGELOG.md (``personalclaw.changelog_fragments``).

When every change added its line to CHANGELOG.md's ``[Unreleased]`` section, each merge moved the
lines the next change's diff was written against, so the open changes behind it conflicted and
were rebuilt, one at a time, with nothing in them changed. A file per change touches no line
another change does. The release folds the files in (``scripts/changelog.py release``).

So this rail holds two things on the real tree:

* every file under ``changelog.d/`` but its README is a change's lines in the folder's form
  (sections of CHANGELOG.md's, ``- `` entries; ``tests/test_changelog_headline_only.py`` holds the
  entries' own form);
* the change adds no entry under CHANGELOG.md's ``## [Unreleased]`` over its base: the commit
  ``BASE_SHA`` names (the rails job's ``base`` step fetches it), else the merge-base of ``HEAD``
  and ``origin/main``. With neither, as in a single-commit checkout, the comparison is skipped and
  says why. A ``BASE_SHA`` this clone lacks fails, rather than passing on nothing. A branch written
  before the folder existed moves its line with ``python scripts/changelog.py move --base
  origin/main``.

The closest existing test is ``tests/test_changelog_headline_only.py``, the rail that reads
CHANGELOG.md's ``[Unreleased]``: it holds each entry's form, line by line, on the file as it is,
and its real-tree row now reads the change files' entries too. These rows hold the folder itself
(its files' form, nesting and README) and compare the change's CHANGELOG.md with its base's
through git, which none of that rail's rows sets up, so they are a rail of their own.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from personalclaw import changelog_fragments

pytestmark = pytest.mark.quick

REPO = Path(__file__).resolve().parents[2]
FOLDER = REPO / changelog_fragments.FOLDER


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(REPO), *args], capture_output=True, text=True, encoding="utf-8"
    )


def _base() -> str | None:
    named = os.environ.get("BASE_SHA", "").strip()
    if named:
        found = _git("rev-parse", "--verify", "--quiet", f"{named}^{{commit}}")
        assert found.returncode == 0, (
            f"BASE_SHA names {named}, which this clone does not have: fetch that commit, or "
            "unset BASE_SHA to compare with origin/main"
        )
        return found.stdout.strip()
    merged = _git("merge-base", "HEAD", "origin/main")
    return merged.stdout.strip() if merged.returncode == 0 else None


def test_the_folder_says_what_it_is_for() -> None:
    readme = FOLDER / changelog_fragments.README
    assert readme.is_file(), f"{changelog_fragments.FOLDER}/ has no README saying what it holds"
    assert "scripts/changelog.py" in readme.read_text(encoding="utf-8")


def test_every_change_file_is_in_the_folders_form() -> None:
    """Every file anywhere under the folder: one in a folder of its own, or a link, is one the fold
    never reads, so it is refused too."""
    found: list[str] = []
    for path in sorted(FOLDER.glob("**/*")):
        rel = path.relative_to(FOLDER).as_posix()
        if path.is_symlink():
            found.append(
                f"{changelog_fragments.FOLDER}/{rel}:0: a link, which the fold never reads"
            )
            continue
        if path.is_dir() or rel == changelog_fragments.README:
            continue
        if "/" in rel:
            found.append(
                f"{changelog_fragments.FOLDER}/{rel}:0: a change's file sits in the folder itself"
            )
            continue
        found += changelog_fragments.problems(rel, path.read_text(encoding="utf-8"))
    assert not found, (
        "\n".join(found[:20])
        + "\n\nA change's file holds `### <Section>` headings and `- **<headline>**` entries "
        "only: see changelog.d/README.md."
    )


def test_the_change_adds_no_line_to_changelog_md_unreleased() -> None:
    base = _base()
    if base is None:
        pytest.skip("no base to compare with: BASE_SHA is unset and origin/main is not here")
    shown = _git("show", f"{base}:CHANGELOG.md")
    assert shown.returncode == 0, f"the base {base[:9]} has no CHANGELOG.md"
    head = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    added = changelog_fragments.added(shown.stdout, head)
    assert not added, (
        f"CHANGELOG.md's [Unreleased] has {len(added)} entr{'y' if len(added) == 1 else 'ies'} "
        f"its base {base[:9]} does not:\n"
        + "\n".join(f"  ### {section}: {line[:140]}" for section, line in added[:10])
        + "\n\nWrite a change's line in a file of its own, changelog.d/<branch-name>.md: "
        "`python scripts/changelog.py move --base origin/main` moves them there."
    )


def test_the_real_tree_folds() -> None:
    """The files fold into the real CHANGELOG.md: its ``[Unreleased]`` heading is there, and every
    entry of every file lands in it."""
    text = (REPO / "CHANGELOG.md").read_text(encoding="utf-8")
    files = changelog_fragments.read(REPO)
    folded = changelog_fragments.fold(text, files)
    entries = [
        line for name, body in files for _, line in changelog_fragments.parse(name, body).entries()
    ]
    unreleased = [line for _, line in changelog_fragments.unreleased(folded)]
    assert all(line in unreleased for line in entries)
    assert len(unreleased) == len(changelog_fragments.unreleased(text)) + len(entries)
