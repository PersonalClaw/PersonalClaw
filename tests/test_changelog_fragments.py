"""The CHANGELOG's files of one change each: their form, the fold, the release's cut, an update's
lines, and ``scripts/changelog.py``'s move and pick (``personalclaw.changelog_fragments``).

Each test builds its own text or its own repository; the real tree's files are the rail's
(``tests/rails/test_changelog_lines_are_files_of_their_own_tree.py``).

No existing test reads the module or the script, both new. The closest,
``tests/test_changelog_headline_only.py``, plants lines into the real CHANGELOG to hold one
entry's form; these build their own CHANGELOG text and git repositories to fold, cut, diff, move
and pick, which none of its rows sets up. The update check's lines had no test before: the
handler read the diff inline, and :func:`update_lines` is the first reader of them a test reaches.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from personalclaw import changelog_fragments as cf

pytestmark = pytest.mark.deep

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "changelog.py"

DOC = "\n".join(
    [
        "# Changelog",
        "",
        "Front matter.",
        "",
        "## [Unreleased]",
        "",
        "### Added",
        "",
        "- **Old added.**",
        "",
        "### Fixed",
        "",
        "- **Old fixed.**",
        "",
        "## [1.0.0] — 2026-01-01",
        "",
        "The 1.0 introduction.",
        "",
        "### Added",
        "",
        "- **Released.**",
        "",
    ]
)


def _unreleased(text: str) -> list[str]:
    """The ``[Unreleased]`` section's lines, its heading included."""
    lines = text.split("\n")
    start = lines.index("## [Unreleased]")
    end = next(i for i in range(start + 1, len(lines)) if lines[i].startswith("## "))
    return lines[start:end]


# ── the fold ─────────────────────────────────────────────────────────────────────────────────


def test_no_file_leaves_the_changelog_byte_for_byte() -> None:
    assert cf.fold(DOC, []) == DOC
    assert cf.fold(DOC, [], strict=False) == DOC


def test_a_sections_entries_follow_the_ones_it_has_file_after_file() -> None:
    files = [
        ("a-one.md", "### Added\n\n- **A.**\n"),
        ("b-two.md", "### Fixed\n\n- **B fixed.**\n\n### Added\n\n- **B added.**\n"),
    ]
    assert _unreleased(cf.fold(DOC, files)) == [
        "## [Unreleased]",
        "",
        "### Added",
        "",
        "- **Old added.**",
        "- **A.**",
        "- **B added.**",
        "",
        "### Fixed",
        "",
        "- **Old fixed.**",
        "- **B fixed.**",
        "",
    ]


def test_a_section_the_file_lacks_goes_where_the_sections_order_puts_it() -> None:
    files = [
        ("a.md", "### Notes\n\n- **A note.**\n"),
        ("b.md", "### Removed\n\n- **B removed.**\n\n### Changed\n\n- **B changed.**\n"),
        ("c.md", "### Highlights\n\n- **C highlight.**\n"),
    ]
    headings = [line for line in _unreleased(cf.fold(DOC, files)) if line.startswith("### ")]
    assert headings == [
        "### Highlights",
        "### Added",
        "### Changed",
        "### Removed",
        "### Fixed",
        "### Notes",
    ]
    folded = _unreleased(cf.fold(DOC, files))
    assert folded[folded.index("### Changed") + 2] == "- **B changed.**"
    assert folded[folded.index("### Notes") + 2] == "- **A note.**"


def test_an_empty_unreleased_takes_the_sections_and_the_release_below_is_untouched() -> None:
    doc = "## [Unreleased]\n\n## [1.0.0] — 2026-01-01\n\n### Added\n\n- **Released.**\n"
    folded = cf.fold(doc, [("x.md", "### Fixed\n\n- **X.**\n\n### Added\n\n- **Y.**\n")])
    assert folded == (
        "## [Unreleased]\n\n### Added\n\n- **Y.**\n\n### Fixed\n\n- **X.**\n\n"
        "## [1.0.0] — 2026-01-01\n\n### Added\n\n- **Released.**\n"
    )


def test_a_file_out_of_form_stops_a_strict_fold_and_is_left_out_of_a_reader() -> None:
    files = [("good.md", "### Fixed\n\n- **Good.**\n"), ("bad.md", "## [9.9.9]\n\n- **Bad.**\n")]
    with pytest.raises(cf.FragmentError, match="bad.md:1"):
        cf.fold(DOC, files)
    shown = cf.fold(DOC, files, strict=False)
    assert "- **Good.**" in shown and "- **Bad.**" not in shown


def test_a_changelog_with_no_unreleased_section() -> None:
    doc = "## [1.0.0] — 2026-01-01\n\n- **Released.**\n"
    files = [("x.md", "### Fixed\n\n- **X.**\n")]
    with pytest.raises(cf.FragmentError, match="no `## \\[Unreleased\\]`"):
        cf.fold(doc, files)
    assert cf.fold(doc, files, strict=False) == doc


# ── a file's form ────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("name", "text", "why"),
    [
        ("Upper-Case.md", "### Fixed\n\n- **X.**\n", ":0: a change's file is named"),
        ("no-suffix", "### Fixed\n\n- **X.**\n", ":0: a change's file is named"),
        ("x.md", "### Fixes\n\n- **X.**\n", ":1: `### Fixes` is not a CHANGELOG section"),
        ("x.md", "## [Unreleased]\n### Fixed\n- **X.**\n", ":1: `## [Unreleased]`: only `### `"),
        ("x.md", "### Fixed\n\nSome prose.\n- **X.**\n", ":3: only section headings and `- `"),
        ("x.md", "- **X.**\n", ":1: an entry before any `### ` section heading"),
        ("x.md", "### Fixed\n- **X.**\n### Fixed\n- **Y.**\n", ":3: `### Fixed` again"),
        ("x.md", "\n\n", ":0: no entry"),
        ("x.md", "### Fixed\n", ":0: no entry"),
    ],
)
def test_a_file_out_of_form_says_where_and_why(name: str, text: str, why: str) -> None:
    found = cf.problems(name, text)
    assert found and all(line.startswith(f"changelog.d/{name}:") for line in found)
    assert any(why in line for line in found), found


def test_a_file_in_form_reads_back_its_sections_in_order() -> None:
    fragment = cf.parse("x.md", "### Fixed\n\n- **F.**\n- **G.**\n\n### Added\n\n- **A.**\n")
    assert list(fragment.entries()) == [
        ("Fixed", "- **F.**"),
        ("Fixed", "- **G.**"),
        ("Added", "- **A.**"),
    ]
    assert (
        cf.render(fragment.sections) == "### Added\n\n- **A.**\n\n### Fixed\n\n- **F.**\n- **G.**\n"
    )


def test_the_folder_reads_in_name_order_without_its_readme(tmp_path: Path) -> None:
    """In name order, its README and any link left out."""
    folder = tmp_path / cf.FOLDER
    folder.mkdir()
    for name in ("b.md", "a.md", cf.README):
        (folder / name).write_text(f"### Fixed\n\n- **{name}.**\n", encoding="utf-8")
    (folder / "c.md").symlink_to(folder / "a.md")
    assert [name for name, _ in cf.read(tmp_path)] == ["a.md", "b.md"]
    assert cf.read(tmp_path / "elsewhere") == []


# ── the release ──────────────────────────────────────────────────────────────────────────────


def test_the_release_cuts_the_folded_section_under_a_new_empty_one() -> None:
    cut = cf.release(DOC, [("x.md", "### Fixed\n\n- **X.**\n")], "1.1.0", "2026-02-02")
    lines = cut.split("\n")
    at = lines.index("## [Unreleased]")
    assert lines[at : at + 5] == ["## [Unreleased]", "", "## [1.1.0] — 2026-02-02", "", "### Added"]
    assert cf.unreleased(cut) == []
    assert lines.index("- **X.**") < lines.index("## [1.0.0] — 2026-01-01")
    with pytest.raises(cf.FragmentError, match="YYYY-MM-DD"):
        cf.release(DOC, [], "1.1.0", "Feb 2")


def test_added_is_a_multiset_difference_of_the_unreleased_entries() -> None:
    head = DOC.replace("- **Old added.**", "- **Old added.**\n- **New.**\n- **Old added.**")
    assert cf.added(DOC, head) == [("Added", "- **New.**"), ("Added", "- **Old added.**")]
    assert cf.added(head, DOC) == []


# ── an update's lines ────────────────────────────────────────────────────────────────────────


def _env(home: Path) -> dict[str, str]:
    """A git with no user or system config, so no setting of this machine's moves a prefix."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        HOME=str(home),
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_AUTHOR_NAME="A Test",
        GIT_AUTHOR_EMAIL="test@example.test",
        GIT_COMMITTER_NAME="A Test",
        GIT_COMMITTER_EMAIL="test@example.test",
    )
    return env


def _repo(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "repo"
    root.mkdir()
    env = _env(tmp_path)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=root, env=env, check=True)
    (root / "CHANGELOG.md").write_text(DOC, encoding="utf-8")
    _commit(root, env, "start")
    return root, env


def _commit(root: Path, env: dict[str, str], message: str) -> str:
    subprocess.run(["git", "add", "-A"], cwd=root, env=env, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, env=env, check=True)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, env=env, check=True, capture_output=True, text=True
    ).stdout.strip()


def _update(root: Path, env: dict[str, str], since: str, *config: str) -> str:
    diff = subprocess.run(
        [
            "git",
            *config,
            "diff",
            *cf.UPDATE_DIFF,
            f"{since}..HEAD",
            "--",
            "CHANGELOG.md",
            cf.FOLDER,
        ],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return cf.update_lines(diff)


def test_an_update_lists_new_files_entries_and_not_the_ones_the_release_moved(
    tmp_path: Path,
) -> None:
    root, env = _repo(tmp_path)
    (root / cf.FOLDER).mkdir()
    (root / cf.FOLDER / "had.md").write_text("### Fixed\n\n- **Had.**\n", encoding="utf-8")
    mine = _commit(root, env, "the install's commit")
    files = cf.read(root)
    released = cf.release(DOC, files, "1.1.0", "2026-02-02")
    (root / "CHANGELOG.md").write_text(released, encoding="utf-8")
    (root / cf.FOLDER / "had.md").unlink()
    (root / cf.FOLDER / "late.md").write_text("### Added\n\n- **Late.**\n", encoding="utf-8")
    _commit(root, env, "the release, and one change after it")
    lines = _update(root, env, mine)
    assert [line for line in lines.split("\n") if line.startswith("- ")] == ["- **Late.**"]
    assert "## [1.1.0] — 2026-02-02" in lines
    # The prefixes are fixed whatever a user's git says.
    noprefix = ("-c", "diff.noprefix=true", "-c", "diff.mnemonicPrefix=true")
    assert _update(root, env, mine, *noprefix) == lines


def test_an_updates_file_entries_come_first_in_the_folds_order() -> None:
    diff = "\n".join(
        [
            "diff --git a/CHANGELOG.md b/CHANGELOG.md",
            "--- a/CHANGELOG.md",
            "+++ b/CHANGELOG.md",
            "@@ -1,0 +1,2 @@",
            "+## [1.1.0] — 2026-02-02",
            "+- **From the file.**",
            "--- a removed line that looks like a header",
            "diff --git a/changelog.d/b.md b/changelog.d/b.md",
            "new file mode 100644",
            "--- /dev/null",
            "+++ b/changelog.d/b.md",
            "@@ -0,0 +1,3 @@",
            "+### Added",
            "+",
            "+- **B added.**",
            "diff --git a/changelog.d/a.md b/changelog.d/a.md",
            "--- /dev/null",
            "+++ b/changelog.d/a.md",
            "@@ -0,0 +1,6 @@",
            "+### Fixed",
            "+",
            "+- **A fixed.**",
            "+### Added",
            "+- **A added.**",
            "diff --git a/changelog.d/gone.md b/changelog.d/gone.md",
            "--- a/changelog.d/gone.md",
            "+++ /dev/null",
            "@@ -1,1 +0,0 @@",
            "-- **From the file.**",
        ]
    )
    assert cf.update_lines(diff).split("\n") == [
        "### Added",
        "- **A added.**",
        "- **B added.**",
        "",
        "### Fixed",
        "- **A fixed.**",
        "",
        "## [1.1.0] — 2026-02-02",
    ]


# ── scripts/changelog.py move and pick ───────────────────────────────────────────────────────


def _script(root: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], cwd=root, env=env, capture_output=True, text=True
    )


def test_move_takes_a_branchs_new_entries_into_its_own_file(tmp_path: Path) -> None:
    root, env = _repo(tmp_path)
    subprocess.run(["git", "switch", "-q", "-c", "pub/the-fix"], cwd=root, env=env, check=True)
    text = DOC.replace("- **Old fixed.**", "- **Old fixed.**\n- **The fix.**")
    text = text.replace("- **Old added.**\n", "")
    (root / "CHANGELOG.md").write_text(text, encoding="utf-8")
    done = _script(root, env, "move", "--base", "main")
    assert done.returncode == 0, done.stderr
    assert (root / cf.FOLDER / "the-fix.md").read_text(encoding="utf-8") == (
        "### Fixed\n\n- **The fix.**\n"
    )
    # The section is the base's again, less the entry the branch removed from it.
    assert (root / "CHANGELOG.md").read_text(encoding="utf-8") == DOC.replace(
        "- **Old added.**\n", ""
    )
    again = _script(root, env, "move", "--base", "main")
    assert again.returncode == 0 and "nothing to move" in again.stdout


def test_pick_writes_a_commits_new_entries_to_the_file_over_a_moved_changelog(
    tmp_path: Path,
) -> None:
    root, env = _repo(tmp_path)
    subprocess.run(["git", "switch", "-q", "-c", "old"], cwd=root, env=env, check=True)
    (root / "code.txt").write_text("the change\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text(
        DOC.replace("- **Old fixed.**", "- **Old fixed.**\n- **Picked.**"), encoding="utf-8"
    )
    picked = _commit(root, env, "fix: the picked change")
    subprocess.run(["git", "switch", "-q", "main"], cwd=root, env=env, check=True)
    # main's [Unreleased] moved on, so the commit's line no longer applies as it was written.
    (root / "CHANGELOG.md").write_text(
        DOC.replace("- **Old fixed.**", "- **Main's own.**"), encoding="utf-8"
    )
    _commit(root, env, "main moves on")
    done = _script(root, env, "pick", "--name", "the-pick", picked)
    assert done.returncode == 0, done.stderr
    assert (root / cf.FOLDER / "the-pick.md").read_text(encoding="utf-8") == (
        "### Fixed\n\n- **Picked.**\n"
    )
    assert "- **Picked.**" not in (root / "CHANGELOG.md").read_text(encoding="utf-8")
    shown = subprocess.run(
        ["git", "log", "-1", "--format=%s", "--name-only"],
        cwd=root,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    assert shown[:4] == ["fix:", "the", "picked", "change"]
    assert sorted(shown[4:]) == ["changelog.d/the-pick.md", "code.txt"]


def test_pick_stops_on_a_conflict_beyond_the_new_entries(tmp_path: Path) -> None:
    """A conflict beyond the new entries stops the pick, and so does anything after a clean apply
    (here a change file of that name already out of form, then a commit a hook refuses): either way
    the pick is undone, and what it never touched stays, an untracked file and the change file it
    wrote and staged put back as they were. A checkout with a change to a tracked file, or a file
    marked so git status hides one, is not picked onto at all."""
    root, env = _repo(tmp_path)
    subprocess.run(["git", "switch", "-q", "-c", "old"], cwd=root, env=env, check=True)
    (root / "code.txt").write_text("theirs\n", encoding="utf-8")
    picked = _commit(root, env, "theirs")
    subprocess.run(["git", "switch", "-q", "main"], cwd=root, env=env, check=True)
    (root / "code.txt").write_text("ours\n", encoding="utf-8")
    before = _commit(root, env, "ours")
    done = _script(root, env, "pick", "--name", "x", picked)
    assert done.returncode == 1 and "conflicts in code.txt" in done.stderr
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, env=env, capture_output=True, text=True
    ).stdout
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, env=env, capture_output=True, text=True
    ).stdout.strip()
    assert status == "" and head == before

    (root / cf.FOLDER).mkdir()
    (root / cf.FOLDER / "x.md").write_text("Prose, not an entry.\n", encoding="utf-8")
    before = _commit(root, env, "a change file out of form")
    subprocess.run(["git", "switch", "-q", "-c", "clean", "old~1"], cwd=root, env=env, check=True)
    (root / "added.txt").write_text("a file of its own\n", encoding="utf-8")
    (root / "CHANGELOG.md").write_text(
        DOC.replace("- **Old fixed.**", "- **Old fixed.**\n- **Clean.**"), encoding="utf-8"
    )
    clean = _commit(root, env, "applies cleanly")
    subprocess.run(["git", "switch", "-q", "main"], cwd=root, env=env, check=True)
    done = _script(root, env, "pick", "--name", "x", clean)
    assert done.returncode == 1 and "changelog.d/x.md:1" in done.stderr, done.stderr
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, env=env, capture_output=True, text=True
    ).stdout
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, env=env, capture_output=True, text=True
    ).stdout.strip()
    assert status == "" and head == before and not (root / "added.txt").exists()
    assert (root / cf.FOLDER / "x.md").read_text(encoding="utf-8") == "Prose, not an entry.\n"

    # From a clean checkout with an untracked file and an untracked change file of the pick's
    # name: the pick writes and stages that file, then its commit is refused.
    (root / "notes.txt").write_text("my notes\n", encoding="utf-8")
    mine = "### Added\n\n- **Mine.**\n"
    (root / cf.FOLDER / "y.md").write_text(mine, encoding="utf-8")
    hook = root / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho the hook refuses >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    done = _script(root, env, "pick", "--name", "y", clean)
    hook.unlink()
    assert done.returncode == 1 and "the hook refuses" in done.stderr, done.stderr
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=root, env=env, capture_output=True, text=True
    ).stdout
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, env=env, capture_output=True, text=True
    ).stdout.strip()
    assert status == "?? changelog.d/y.md\n?? notes.txt\n" and head == before, status
    assert (root / cf.FOLDER / "y.md").read_text(encoding="utf-8") == mine
    assert (root / "notes.txt").read_text(encoding="utf-8") == "my notes\n"
    assert not (root / "added.txt").exists()

    (root / "code.txt").write_text("local\n", encoding="utf-8")
    done = _script(root, env, "pick", "--name", "x", clean)
    assert done.returncode == 1 and "commit or stash them first" in done.stderr, done.stderr
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, env=env, capture_output=True, text=True
    ).stdout.strip()
    assert head == before and (root / "code.txt").read_text(encoding="utf-8") == "local\n"

    # The same edit under a mark that hides it from git status.
    for mark in ("--assume-unchanged", "--skip-worktree"):
        subprocess.run(["git", "update-index", mark, "code.txt"], cwd=root, env=env, check=True)
        done = _script(root, env, "pick", "--name", "x", clean)
        assert done.returncode == 1 and "assume-unchanged or skip-worktree" in done.stderr, (
            mark,
            done.stderr,
        )
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=root, env=env, capture_output=True, text=True
        ).stdout.strip()
        assert head == before and (root / "code.txt").read_text(encoding="utf-8") == "local\n"
        subprocess.run(
            ["git", "update-index", f"--no-{mark[2:]}", "code.txt"], cwd=root, env=env, check=True
        )
