"""What ``docs/decisions/`` holds and how a change may touch it, read the same way by the rail
on the real folder (``tests/rails/test_product_decisions_are_superseded_not_rewritten_tree.py``)
and by the suite's tests that drive it on a repository of their own
(``tests/test_product_decisions_are_superseded_not_rewritten.py``). Both docstrings say what each
half holds; this module only reads and compares.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable, Mapping
from pathlib import Path

#: The folder, relative to a repository root.
FOLDER = "docs/decisions"
#: The one file in the folder that is not a decision.
README = "README.md"
#: The front-matter keys, in the order every decision carries them.
FIELDS = ("title", "date", "status", "supersedes", "superseded_by")
#: The only keys an existing decision may change.
MUTABLE = frozenset({"status", "superseded_by"})
STATUSES = ("accepted", "superseded")
#: A decision's sections, in order.
SECTIONS = ("## Decision", "## Why", "## What it rules out")
NAME = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z0-9]+(?:-[a-z0-9]+)*)\.md$")
#: How many decisions the folder was seeded with. The live census never reads fewer, so a folder
#: that moved, or a listing that found nothing, cannot pass on an empty set.
SEEDED = 4


class BaseNotFound(RuntimeError):
    """``BASE_SHA`` names a commit this clone does not have."""


def git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8"
    )


def _split(text: str) -> tuple[list[str], list[str]] | None:
    """A decision's front-matter lines and the lines after them, or ``None`` with no front
    matter: the first line is ``---`` and a later line closes it with another."""
    lines = text.split("\n")
    if lines[0] != "---" or "---" not in lines[1:]:
        return None
    end = lines.index("---", 1)
    return lines[1:end], lines[end + 1 :]


def parse(text: str) -> tuple[dict[str, str], str] | None:
    """A decision's front matter (its keys in file order) and its body, or ``None`` when the
    front matter is missing or a line of it is not one ``key: value``."""
    split = _split(text)
    if split is None:
        return None
    head, body = split
    fields: dict[str, str] = {}
    for line in head:
        key, colon, value = line.partition(":")
        if not colon or not key or key != key.strip() or key in fields:
            return None
        fields[key] = value.strip()
    return fields, "\n".join(body)


def frozen(text: str) -> str:
    """The decision with its two editable front-matter lines taken out: what never changes."""
    split = _split(text)
    if split is None:
        return text
    head, body = split
    kept = [line for line in head if line.partition(":")[0] not in MUTABLE]
    return "\n".join(["---", *kept, "---", *body])


def in_tree(root: Path) -> dict[str, str]:
    """The decisions in *root*'s working tree, file name to text."""
    folder = root / FOLDER
    if not folder.is_dir():
        return {}
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(folder.glob("*.md"))
        if path.name != README
    }


def at_commit(root: Path, commit: str) -> dict[str, str]:
    """The decisions *commit* held, file name to text."""
    listed = git(root, "ls-tree", "--name-only", "-z", commit, f"{FOLDER}/")
    if listed.returncode != 0:
        raise RuntimeError(f"git ls-tree {commit} {FOLDER}/: {listed.stderr.strip()}")
    files: dict[str, str] = {}
    for path in filter(None, listed.stdout.split("\0")):
        name = path.rsplit("/", 1)[-1]
        if not name.endswith(".md") or name == README:
            continue
        shown = git(root, "show", f"{commit}:{path}")
        if shown.returncode != 0:
            raise RuntimeError(f"git show {commit}:{path}: {shown.stderr.strip()}")
        files[name] = shown.stdout
    return files


def base_commit(root: Path, environ: Mapping[str, str]) -> str | None:
    """The commit a change is compared with: ``BASE_SHA`` when set, else the merge-base of
    ``HEAD`` and ``origin/main``, else ``None`` (no base to compare with)."""
    named = environ.get("BASE_SHA", "").strip()
    if named:
        found = git(root, "rev-parse", "--verify", "--quiet", f"{named}^{{commit}}")
        if found.returncode != 0:
            raise BaseNotFound(
                f"BASE_SHA names {named}, which this clone does not have: fetch that commit, "
                "or unset BASE_SHA to compare with origin/main"
            )
        return found.stdout.strip()
    merged = git(root, "merge-base", "HEAD", "origin/main")
    if merged.returncode != 0:
        return None
    return merged.stdout.strip() or None


def problems(files: Mapping[str, str]) -> list[str]:
    """What is wrong with a folder of decisions (file name to text), each a sentence."""
    found: list[str] = []
    named: dict[str, tuple[str, dict[str, str]]] = {}
    for name, text in sorted(files.items()):
        match = NAME.match(name)
        if not match:
            found.append(f"{name}: a decision file is named <yyyy-mm-dd>-<slug>.md")
            continue
        day, slug = match.groups()
        doc = parse(text)
        if doc is None:
            found.append(f"{name}: it opens with no front matter of `key: value` lines")
            continue
        fields, body = doc
        if tuple(fields) != FIELDS:
            found.append(f"{name}: its front matter is {list(fields)}, not {list(FIELDS)}")
            continue
        if not fields["title"]:
            found.append(f"{name}: it has no title")
        if fields["date"] != day:
            found.append(f"{name}: its date is {fields['date']!r}, and its name says {day}")
        if fields["status"] not in STATUSES:
            found.append(f"{name}: its status is {fields['status']!r}, not one of {STATUSES}")
        headings = tuple(line for line in body.split("\n") if line.startswith("## "))
        if headings != SECTIONS:
            found.append(f"{name}: its sections are {list(headings)}, not {list(SECTIONS)}")
        if slug in named:
            found.append(f"{name}: its slug {slug!r} is {named[slug][0]}'s too")
            continue
        named[slug] = (name, fields)
    for slug, (name, fields) in sorted(named.items()):
        older, newer = fields["supersedes"], fields["superseded_by"]
        for key, other in (("supersedes", older), ("superseded_by", newer)):
            if other == slug:
                found.append(f"{name}: its {key} names itself")
            elif other and other not in named:
                found.append(f"{name}: its {key} names {other!r}, and no decision here has it")
        if fields["status"] in STATUSES and (fields["status"] == "superseded") != bool(newer):
            found.append(
                f"{name}: its status is {fields['status']!r} and its superseded_by is "
                f"{newer!r}; a decision is superseded exactly when superseded_by names the "
                "decision that replaced it"
            )
        if newer in named and newer != slug and named[newer][1]["supersedes"] != slug:
            found.append(
                f"{name}: its superseded_by names {newer!r}, which does not supersede {slug!r}"
            )
        if older in named and older != slug and named[older][1]["superseded_by"] != slug:
            found.append(f"{name}: it supersedes {older!r}, whose superseded_by does not name it")
    return found


def strays(paths: Iterable[str]) -> list[str]:
    """What a folder of decisions holds besides its decisions and its README, each a sentence:
    *paths* are its files, relative to it, ``/``-separated. A file of another kind, or one in a
    folder below it, is a decision no rule here reads, so the folder holds none."""
    found: list[str] = []
    for path in sorted(paths):
        if "/" in path:
            found.append(f"{path}: a file in a folder below {FOLDER}; a decision sits in it")
        elif not path.endswith(".md"):
            found.append(f"{path}: not a decision; {FOLDER} holds its decisions and {README} only")
    return found


def rewrites(base: Mapping[str, str], head: Mapping[str, str]) -> list[str]:
    """How *head* deleted or rewrote a decision *base* already held, each a sentence."""
    found: list[str] = []
    for name, before in sorted(base.items()):
        after = head.get(name)
        if after is None:
            found.append(f"{name}: deleted. A settled decision is superseded, never deleted")
            continue
        if frozen(after) == frozen(before):
            continue
        old, new = parse(before), parse(after)
        if old is None or new is None:
            found.append(f"{name}: rewritten. Only its status and superseded_by may change")
            continue
        changed = [
            key
            for key in dict.fromkeys([*old[0], *new[0]])
            if key not in MUTABLE and old[0].get(key) != new[0].get(key)
        ]
        if old[1] != new[1]:
            changed.append("its text")
        found.append(
            f"{name}: {', '.join(changed) or 'its front matter'} changed. Only its status and "
            "superseded_by may change: supersede it with a new decision instead"
        )
    return found
