"""The CHANGELOG's unreleased lines, one file per change.

A change writes its CHANGELOG line in a file of its own, ``changelog.d/<name>.md`` at the
repository's root, and not in ``CHANGELOG.md``: two changes then never edit the same lines, so
merging one never makes another conflict. The release folds every file into ``CHANGELOG.md``'s
``## [Unreleased]`` section, cuts that section as the release's, and deletes the files
(:func:`release`).

Until then the readers fold them in as they read, with the same :func:`fold`: Settings › Updates
on a source checkout, the git update check's "what the update brings", the SDK contract's
headline rule and the CHANGELOG rails. So a checkout shows its unreleased lines as the release
will print them, and the published CHANGELOG and the in-app panel read the same.

A file holds sections and entries, in the form ``CHANGELOG.md``'s ``## [Unreleased]`` has::

    ### Fixed

    - **The headline a user reads.**

Only the headings of :data:`SECTIONS` and ``- `` entries, with blank lines between; an entry's
form is ``tests/test_changelog_headline_only.py``'s. The fold appends each section's entries after
the ones ``CHANGELOG.md`` already has there, file after file in name order, and adds a section the
file lacks where :data:`SECTIONS` places it. ``changelog.d/README.md`` explains the folder and is
not folded.

Standard library only: ``setup.py``-time and script callers load it without the package's
dependencies.
"""

from __future__ import annotations

import collections
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

#: The folder, at the repository's root.
FOLDER = "changelog.d"
#: The one file in the folder that is not a change's: what the folder is for.
README = "README.md"
#: The section every fragment is folded into.
UNRELEASED = "## [Unreleased]"

#: The sections an entry may sit in, as ``CHANGELOG.md`` spells their headings, in the order the
#: fold writes one the file's ``[Unreleased]`` does not have yet.
SECTIONS: tuple[str, ...] = (
    "Highlights",
    "⚠️ Breaking changes — read before upgrading",
    "Added",
    "Changed",
    "Removed",
    "Fixed",
    "Security",
    "For maintainers",
    "Notes",
)

#: A change's file name: lowercase words joined by ``-``, as a branch is named.
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,98}\.md")


class FragmentError(ValueError):
    """A file under ``changelog.d/`` that is not a change's lines in the folder's form."""


@dataclass(frozen=True)
class Fragment:
    """One change's file: its name and its entries, each section once, in file order."""

    name: str
    sections: tuple[tuple[str, tuple[str, ...]], ...]

    def entries(self) -> Iterator[tuple[str, str]]:
        """``(section, entry line)`` for every entry, in file order."""
        for section, lines in self.sections:
            for line in lines:
                yield section, line


def problems(name: str, text: str) -> list[str]:
    """What is wrong with the file *name* holding *text*, each as ``changelog.d/<name>:<line>:
    <why>`` (line 0: the file as a whole); empty when it is a change's lines in the folder's
    form."""
    where = f"{FOLDER}/{name}"
    found: list[str] = []
    if not NAME.fullmatch(name):
        found.append(
            f"{where}:0: a change's file is named in lowercase words joined by `-`, "
            "ending in `.md`, as its branch is"
        )
    section = ""
    seen: set[str] = set()
    entries = 0
    for number, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        if line.startswith("### "):
            section = line[4:].strip()
            if section not in SECTIONS:
                found.append(
                    f"{where}:{number}: `{line}` is not a CHANGELOG section: "
                    + ", ".join(f"`### {s}`" for s in SECTIONS)
                )
            elif section in seen:
                found.append(f"{where}:{number}: `{line}` again: write each section once")
            seen.add(section)
        elif line.startswith("#"):
            found.append(
                f"{where}:{number}: `{line}`: only `### ` section headings; the release writes "
                "the `## ` heading"
            )
        elif not line.startswith("- "):
            found.append(f"{where}:{number}: only section headings and `- ` entries: {line[:80]}")
        elif not section:
            found.append(f"{where}:{number}: an entry before any `### ` section heading")
        else:
            entries += 1
    if not entries and not found:
        found.append(f"{where}:0: no entry: a change's file holds its CHANGELOG line")
    return found


def parse(name: str, text: str) -> Fragment:
    """The file *name* holding *text*, read; :class:`FragmentError` with :func:`problems` when it
    is not in the folder's form."""
    found = problems(name, text)
    if found:
        raise FragmentError("\n".join(found))
    sections: dict[str, list[str]] = {}
    section = ""
    for line in text.split("\n"):
        if line.startswith("### "):
            section = line[4:].strip()
            sections[section] = []
        elif line.startswith("- "):
            sections[section].append(line.rstrip())
    return Fragment(name, tuple((s, tuple(lines)) for s, lines in sections.items()))


def names(folder: Path) -> list[str]:
    """The change files in *folder*, in fold order (by name); none when it does not exist. A link
    is no change's file: the fold reads only what the folder itself holds."""
    if not folder.is_dir():
        return []
    return sorted(
        p.name for p in folder.iterdir() if p.is_file() and not p.is_symlink() and p.name != README
    )


def read(root: Path) -> list[tuple[str, str]]:
    """``(name, text)`` of every change file under *root*'s ``changelog.d/``, in fold order."""
    folder = root / FOLDER
    return [(n, (folder / n).read_text(encoding="utf-8")) for n in names(folder)]


def _region(lines: list[str]) -> tuple[int, int]:
    """Where ``## [Unreleased]`` starts in *lines*, and where the next ``## `` heading does."""
    start = next((i for i, line in enumerate(lines) if line.startswith(UNRELEASED)), None)
    if start is None:
        raise FragmentError(f"CHANGELOG.md has no `{UNRELEASED}` heading to fold into")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    return start, end


def fold(changelog: str, files: Iterable[tuple[str, str]], *, strict: bool = True) -> str:
    """*changelog* with every file of *files* (``(name, text)``, folded in the order given)
    appended to its ``## [Unreleased]`` section.

    A section's entries go after the last line the section already has; a section the file lacks
    is added before the first later one of :data:`SECTIONS`, else at the section's end. No files:
    *changelog* unchanged, byte for byte. With *strict* off (a reader showing the changelog), a
    file that does not parse is left out and a changelog with no ``[Unreleased]`` comes back as
    it is, so one bad file never empties the view."""
    fragments: list[Fragment] = []
    for name, text in files:
        try:
            fragments.append(parse(name, text))
        except FragmentError:
            if strict:
                raise
    if not fragments:
        return changelog
    by_section: dict[str, list[str]] = {}
    for fragment in fragments:
        for section, line in fragment.entries():
            by_section.setdefault(section, []).append(line)
    lines = changelog.split("\n")
    try:
        start, end = _region(lines)
    except FragmentError:
        if strict:
            raise
        return changelog
    headings = {
        lines[i][4:].strip(): i for i in range(start + 1, end) if lines[i].startswith("### ")
    }
    # (where, the lines to insert there), applied from the bottom up so earlier indexes hold.
    inserts: list[tuple[int, list[str]]] = []
    for section in SECTIONS:
        entries = by_section.get(section)
        if not entries:
            continue
        if section in headings:
            at = headings[section]
            after = next(
                (i for i in range(at + 1, end) if lines[i].startswith(("### ", "## "))), end
            )
            last = max((i for i in range(at, after) if lines[i].strip()), default=at)
            block = ([""] if last == at else []) + entries
            inserts.append((last + 1, block))
            continue
        later = [headings[s] for s in SECTIONS[SECTIONS.index(section) + 1 :] if s in headings]
        if later:
            inserts.append((min(later), [f"### {section}", "", *entries, ""]))
        else:
            last = max((i for i in range(start, end) if lines[i].strip()), default=start)
            inserts.append((last + 1, ["", f"### {section}", "", *entries]))
    # Two blocks at one place (two new sections before the same later one) go in in reverse, so
    # each lands above the one after it and they read in :data:`SECTIONS` order.
    order = sorted(range(len(inserts)), key=lambda n: (inserts[n][0], n), reverse=True)
    for at, block in (inserts[n] for n in order):
        if at < len(lines) and lines[at].strip() and block[-1].strip():
            block = [*block, ""]
        lines[at:at] = block
    return "\n".join(lines)


def release(changelog: str, files: Iterable[tuple[str, str]], version: str, date: str) -> str:
    """*changelog* cut for the release *version* on *date* (``YYYY-MM-DD``): *files* folded in
    (:func:`fold`), then the ``## [Unreleased]`` section becomes ``## [<version>] — <date>`` under
    a new, empty ``## [Unreleased]``. Its introduction, the paragraph under the heading, is the
    release's to write."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise FragmentError(f"the release date is YYYY-MM-DD, not {date!r}")
    lines = fold(changelog, files).split("\n")
    start, _ = _region(lines)
    lines[start : start + 1] = [UNRELEASED, "", f"## [{version}] — {date}"]
    return "\n".join(lines)


def unreleased(changelog: str) -> list[tuple[str, str]]:
    """``(section, line)`` for every entry under *changelog*'s ``## [Unreleased]``, in order;
    none when it has no such section. An entry before any ``### `` heading has section ``""``."""
    lines = changelog.split("\n")
    try:
        start, end = _region(lines)
    except FragmentError:
        return []
    found: list[tuple[str, str]] = []
    section = ""
    for line in lines[start + 1 : end]:
        if line.startswith("### "):
            section = line[4:].strip()
        elif line.startswith("- "):
            found.append((section, line.rstrip()))
    return found


def added(base: str, head: str) -> list[tuple[str, str]]:
    """``(section, line)`` for each entry *head*'s ``## [Unreleased]`` has that *base*'s does not
    (a multiset difference of lines: an entry is one line), in *head*'s order."""
    left: dict[str, int] = {}
    for _, line in unreleased(base):
        left[line] = left.get(line, 0) + 1
    found: list[tuple[str, str]] = []
    for section, line in unreleased(head):
        if left.get(line, 0):
            left[line] -= 1
        else:
            found.append((section, line))
    return found


#: The ``git diff`` an update's lines are read from (:func:`update_lines`), after ``<from>..<to>``.
#: Fixed prefixes, whatever the user's git config says; paths relative to the folder git runs in.
UPDATE_DIFF = (
    "--no-color",
    "--no-ext-diff",
    "--no-renames",
    "--relative",
    "--src-prefix=a/",
    "--dst-prefix=b/",
)


def update_lines(diff: str) -> str:
    """What an update brings, read from ``git diff <from>..<to> -- CHANGELOG.md changelog.d/``
    (with :data:`UPDATE_DIFF`): the lines it adds that it does not also remove, so an entry the
    release moved from its own file into CHANGELOG.md is not new.

    The change files' entries come first, under their sections in :data:`SECTIONS` order and
    file by file within one, as :func:`fold` puts them at the top of the CHANGELOG; then the
    lines CHANGELOG.md gains, in its order."""
    added: dict[str, list[str]] = {}
    removed: collections.Counter[str] = collections.Counter()
    path, header = "", False
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            path, header = "", True
        elif header and line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("@@"):
            header = False
        elif header:
            continue
        elif line.startswith("+"):
            added.setdefault(path, []).append(line[1:])
        elif line.startswith("-"):
            removed[line[1:]] += 1

    def new(line: str) -> bool:
        if removed[line]:
            removed[line] -= 1
            return False
        return True

    fragments: dict[str, list[str]] = {}
    for path in sorted(
        p for p in added if p.startswith(f"{FOLDER}/") and p != f"{FOLDER}/{README}"
    ):
        section = ""
        for line in added[path]:
            if line.startswith("### "):
                section = line[4:].strip()
            elif line.startswith("- ") and new(line):
                fragments.setdefault(section, []).append(line.rstrip())
    out: list[str] = []
    for section in sorted(fragments, key=lambda s: SECTIONS.index(s) if s in SECTIONS else 99):
        out += ([f"### {section}"] if section else []) + fragments[section] + [""]
    out += [line for line in added.get("CHANGELOG.md", []) if new(line)]
    return "\n".join(out).strip()


def render(sections: Iterable[tuple[str, Iterable[str]]]) -> str:
    """A change file's text for *sections* (``(section, entry lines)``), sections in
    :data:`SECTIONS` order, each once."""
    merged: dict[str, list[str]] = {}
    for section, lines in sections:
        merged.setdefault(section, []).extend(lines)
    out: list[str] = []
    for section in sorted(merged, key=SECTIONS.index):
        if merged[section]:
            out += [f"### {section}", "", *merged[section], ""]
    return "\n".join(out)
