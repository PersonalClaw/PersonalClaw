#!/usr/bin/env python3
"""The CHANGELOG's files of one change each (``changelog.d/``): check, fold, cut, move, pick.

    python scripts/changelog.py check
        Every file under changelog.d/ is a change's lines in the folder's form. Exit 1 with
        each problem otherwise.
    python scripts/changelog.py fold [--diff]
        CHANGELOG.md with every file folded in, as the release will cut it, on stdout; with
        --diff, only what the fold adds, as a diff of CHANGELOG.md. Writes nothing.
    python scripts/changelog.py release X.Y.Z [--date YYYY-MM-DD]
        The release's cut: folds every file into CHANGELOG.md, makes its [Unreleased] section
        `## [X.Y.Z] — <date>` under a new, empty one, and deletes the files it folded. The
        release's introduction is still yours to write under its heading.
    python scripts/changelog.py move --base REV [--name NAME]
        For a branch written before changelog.d/: the [Unreleased] entries the working tree's
        CHANGELOG.md has that REV's does not move into changelog.d/<NAME>.md (default: the
        branch's name), and CHANGELOG.md's [Unreleased] goes back to REV's, less what the branch
        removed from it. Run it after a rebase onto main, then commit the two files.
    python scripts/changelog.py pick [--name NAME] COMMIT...
        Cherry-picks each COMMIT onto HEAD, in order, with the [Unreleased] entries it adds to
        CHANGELOG.md written to changelog.d/<NAME>.md instead, and commits it with its own
        message and author. A pick whose only conflict is those entries takes HEAD's
        CHANGELOG.md; any other conflict stops it, the pick undone. It starts only from a
        checkout with no change to a tracked file and no file marked assume-unchanged or
        skip-worktree (marks that hide a change from git status), so undoing a pick puts back
        where it began.

Run from the repository (any folder in it); the files are the working tree's.
"""

from __future__ import annotations

import argparse
import datetime
import difflib
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

CHANGELOG = "CHANGELOG.md"


def _fragments() -> ModuleType:
    """``personalclaw.changelog_fragments``, from the checkout this script sits in."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from personalclaw import changelog_fragments

    return changelog_fragments


cf = _fragments()


class Stop(Exception):
    """A step that cannot go on; its message says why."""


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    done = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8"
    )
    if check and done.returncode != 0:
        raise Stop(f"git {' '.join(args)}: {(done.stderr or done.stdout).strip()}")
    return done


def _root() -> Path:
    return Path(_git(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip())


def _show(root: Path, rev: str, path: str) -> str:
    """*path* as commit *rev* has it; ``""`` when it has none."""
    done = _git(root, "show", f"{rev}:{path}", check=False)
    return done.stdout if done.returncode == 0 else ""


def _name(root: Path, given: str | None) -> str:
    """The change file's name: *given*, else the branch's last path part."""
    if given:
        name = given if given.endswith(".md") else f"{given}.md"
    else:
        branch = _git(root, "branch", "--show-current").stdout.strip()
        if not branch:
            raise Stop("HEAD is on no branch: name the file with --name")
        name = re.sub(r"[^a-z0-9-]+", "-", branch.rsplit("/", 1)[-1].lower()).strip("-") + ".md"
    if not cf.NAME.fullmatch(name):
        raise Stop(f"{name}: a change's file is named in lowercase words joined by `-`")
    return name


def check(root: Path) -> int:
    found: list[str] = []
    folder = root / cf.FOLDER
    for name in cf.names(folder):
        found += cf.problems(name, (folder / name).read_text(encoding="utf-8"))
    for line in found:
        print(line, file=sys.stderr)
    if not found:
        print(f"{len(cf.names(folder))} change file(s) in {cf.FOLDER}/, each in the folder's form")
    return 1 if found else 0


def fold(root: Path, diff: bool) -> int:
    text = (root / CHANGELOG).read_text(encoding="utf-8")
    folded = cf.fold(text, cf.read(root))
    if not diff:
        sys.stdout.write(folded)
        return 0
    sys.stdout.writelines(
        difflib.unified_diff(
            text.splitlines(keepends=True),
            folded.splitlines(keepends=True),
            f"a/{CHANGELOG}",
            f"b/{CHANGELOG} (folded)",
            n=1,
        )
    )
    return 0


def release(root: Path, version: str, date: str) -> int:
    path = root / CHANGELOG
    files = cf.read(root)
    path.write_text(cf.release(path.read_text(encoding="utf-8"), files, version, date), "utf-8")
    for name, _ in files:
        (root / cf.FOLDER / name).unlink()
    print(f"{CHANGELOG}: [{version}] — {date} cut, {len(files)} change file(s) folded and deleted")
    print(f"write the release's introduction under `## [{version}] — {date}`")
    return 0


def _moved(base: str, head: str) -> tuple[str, list[tuple[str, str]]]:
    """*head*'s CHANGELOG with its ``[Unreleased]`` section back to *base*'s, less the entries
    *head* removed from it, and the entries it added there (:func:`cf.added`)."""
    new = cf.added(base, head)
    if not new:
        return head, []
    odd = [line for section, line in new if section not in cf.SECTIONS]
    if odd:
        raise Stop(f"an entry under no CHANGELOG section heading: {odd[0][:80]}")
    kept: dict[str, int] = {}
    for _, line in cf.unreleased(head):
        kept[line] = kept.get(line, 0) + 1
    base_lines, head_lines = base.split("\n"), head.split("\n")
    b0, b1 = cf._region(base_lines)
    h0, h1 = cf._region(head_lines)
    region = []
    for line in base_lines[b0:b1]:
        if line.startswith("- "):
            if not kept.get(line.rstrip(), 0):
                continue  # the branch removed it
            kept[line.rstrip()] -= 1
        region.append(line)
    shape = [x for x in base_lines[b0:b1] if x.strip() and not x.startswith("- ")]
    # The branch's own new section headings go with its entries; anything else it changed in the
    # section (its introduction, a heading) is not a line of its own to move.
    if [
        x
        for x in head_lines[h0:h1]
        if x.strip() and not x.startswith("- ") and (x in shape or not x.startswith("### "))
    ] != shape:
        raise Stop("the branch changes [Unreleased]'s introduction or headings too: move by hand")
    return "\n".join(head_lines[:h0] + region + head_lines[h1:]), new


def _write(root: Path, name: str, entries: list[tuple[str, str]]) -> Path:
    """*entries* added to the change file *name* (made when missing), each once."""
    path = root / cf.FOLDER / name
    have: list[tuple[str, tuple[str, ...]]] = []
    if path.exists():
        have = list(cf.parse(name, path.read_text(encoding="utf-8")).sections)
    present = {line for _, lines in have for line in lines}
    new = [(s, [line]) for s, line in entries if line not in present]
    path.parent.mkdir(exist_ok=True)
    path.write_text(cf.render([*have, *new]), "utf-8")
    return path


def move(root: Path, base_rev: str, name: str | None) -> int:
    path = root / CHANGELOG
    base = _show(root, base_rev, CHANGELOG)
    if not base:
        raise Stop(f"{base_rev} has no {CHANGELOG}")
    text, new = _moved(base, path.read_text(encoding="utf-8"))
    if not new:
        print(f"{CHANGELOG}'s [Unreleased] adds no entry to {base_rev}'s: nothing to move")
        return 0
    file = _write(root, _name(root, name), new)
    path.write_text(text, "utf-8")
    print(f"{len(new)} entr{'y' if len(new) == 1 else 'ies'} moved to {file.relative_to(root)}")
    return 0


def _undo(root: Path, fragment: Path, had: str | None) -> None:
    """The pick in progress undone: no cherry-pick left, the checkout back at ``HEAD`` (a file the
    pick added gone, an untracked file it never staged kept), and the change file as it was before
    the pick (*had*, even when the pick wrote and staged it; gone when it was not there). A pick
    starts only from a checkout with no change to a tracked file and no mark that hides one
    (:func:`pick`), so ``HEAD`` is where it began and the reset drops only what the pick did. A
    clean apply leaves no cherry-pick to abort, and its staged and rewritten CHANGELOG.md would stop
    a ``reset --merge``, so the reset is a hard one."""
    _git(root, "cherry-pick", "--abort", check=False)
    _git(root, "reset", "--quiet", "--hard", "HEAD")
    if had is None:
        fragment.unlink(missing_ok=True)
    else:
        fragment.write_text(had, "utf-8")


def pick(root: Path, commits: list[str], name: str | None) -> int:
    if _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        raise Stop("the checkout has changes to tracked files: commit or stash them first")
    # git status reads a file marked assume-unchanged or skip-worktree as unchanged whatever it
    # holds, so the check above cannot see an edit to one, and the undo's reset could drop it.
    marked = [
        line[2:]
        for line in _git(root, "ls-files", "-v").stdout.splitlines()
        if line[:1].islower() or line[:1] == "S"
    ]
    if marked:
        raise Stop(
            f"{len(marked)} tracked file(s) marked assume-unchanged or skip-worktree "
            f"({', '.join(marked[:3])}), which hides a change from git status: clear the marks "
            "first (git update-index --no-assume-unchanged --no-skip-worktree <path>)"
        )
    fragment = _name(root, name)
    path = root / cf.FOLDER / fragment
    for commit in commits:
        sha = _git(root, "rev-parse", "--verify", f"{commit}^{{commit}}").stdout.strip()
        before, after = _show(root, f"{sha}^", CHANGELOG), _show(root, sha, CHANGELOG)
        own_text, own = _moved(before, after) if before and after else (after, [])
        had = path.read_text(encoding="utf-8") if path.exists() else None
        picked = _git(root, "cherry-pick", "--no-commit", sha, check=False)
        try:
            if picked.returncode != 0:
                unmerged = _git(root, "diff", "--name-only", "--diff-filter=U").stdout.split()
                if unmerged != [CHANGELOG] or own_text != before:
                    raise Stop(
                        f"the pick of {sha[:9]} conflicts in {', '.join(unmerged) or 'its files'}"
                        + ("" if unmerged != [CHANGELOG] else ", beyond its new entries")
                        + ": pick it by hand"
                    )
                _git(root, "checkout", "HEAD", "--", CHANGELOG)
            else:
                head = (root / CHANGELOG).read_text(encoding="utf-8")
                text, _ = _moved(_show(root, "HEAD", CHANGELOG), head)
                (root / CHANGELOG).write_text(text, "utf-8")
            paths = [CHANGELOG]
            if own:
                _write(root, fragment, own)
                paths.append(f"{cf.FOLDER}/{fragment}")
            _git(root, "add", "--", *paths)
            _git(root, "commit", "--quiet", "--reuse-message", sha)
        except BaseException:
            # Whatever stops it once it applied (a conflict, an [Unreleased] it cannot re-cut, a
            # change file out of form, a commit that fails, an interrupt) leaves no pick behind.
            _undo(root, path, had)
            raise
        moved = f", {len(own)} entr{'y' if len(own) == 1 else 'ies'} to {cf.FOLDER}/{fragment}"
        print(
            f"{sha[:9]} picked as {_git(root, 'rev-parse', '--short=9', 'HEAD').stdout.strip()}"
            + (moved if own else "")
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="every change file is in the folder's form")
    folding = commands.add_parser("fold", help="print CHANGELOG.md with the files folded in")
    folding.add_argument("--diff", action="store_true", help="only what the fold adds")
    cut = commands.add_parser("release", help="fold the files in and cut the release")
    cut.add_argument("version")
    cut.add_argument("--date", default=datetime.date.today().isoformat())
    moving = commands.add_parser("move", help="move a branch's new entries to its own file")
    moving.add_argument("--base", required=True)
    moving.add_argument("--name")
    picking = commands.add_parser("pick", help="cherry-pick, its new entries in their own file")
    picking.add_argument("--name")
    picking.add_argument("commits", nargs="+")
    args = parser.parse_args(argv)
    try:
        root = _root()
        if args.command == "check":
            return check(root)
        if args.command == "fold":
            return fold(root, args.diff)
        if args.command == "release":
            return release(root, args.version, args.date)
        if args.command == "move":
            return move(root, args.base, args.name)
        return pick(root, args.commits, args.name)
    except (Stop, cf.FragmentError) as stop:
        print(f"changelog.py {args.command}: {stop}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
