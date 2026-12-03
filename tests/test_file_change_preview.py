"""One reconstruction of a file-writing call, read by the chip and by the approval.

The file-change chip a turn shows after a native ``write_file``/``edit_file`` call and the change
its approval shows before it is allowed both read :func:`file_change_preview.preview`: the file's
before from disk, its after from the call's arguments. Two copies of that reconstruction would
let the card ask about one change and the chip record another.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from personalclaw import file_change_preview
from personalclaw.approval_brief import compose_action
from personalclaw.dashboard import file_changes
from personalclaw.dashboard.state import _ChatSession
from personalclaw.security import is_sensitive_path

pytestmark = [pytest.mark.security, pytest.mark.quick]


def _session(tmp: Path) -> _ChatSession:
    s = _ChatSession(key="t", workspace_dir=str(tmp))
    s._file_changes = []
    return s


def test_the_chip_and_the_action_read_one_reconstruction(tmp_path: Path):
    (tmp_path / "notes.md").write_text("one\ntwo\nthree\n")
    calls = [
        ("edit_file", {"path": "notes.md", "old_str": "two", "new_str": "TWO"}),
        ("write_file", {"path": "new.md", "content": "fresh\n"}),
    ]
    for tool, args in calls:
        shown = file_change_preview.preview(tool, args, base=tmp_path, sensitive=is_sensitive_path)
        assert shown is not None and shown.shown
        session = _session(tmp_path)
        file_changes._capture_file_change(session, tool, args)
        [chip] = session._file_changes
        # The chip records what the preview reconstructed, side for side.
        assert (chip["path"], chip["before"], chip["after"]) == (
            shown.path,
            shown.before,
            shown.after,
        )
        # The approval's diff is that same before and after.
        change = compose_action(tool, "", args, cwd=str(tmp_path))["change"]
        diff, truncated = file_change_preview.unified(shown.before, shown.after, shown.path)
        assert change["diff"] == diff and change["truncated"] is truncated is False
    assert (
        file_change_preview.preview(*calls[0], base=tmp_path, sensitive=is_sensitive_path).kind
        == "edit"
    )
    assert (
        file_change_preview.preview(*calls[1], base=tmp_path, sensitive=is_sensitive_path).kind
        == "create"
    )


def test_a_call_that_writes_no_file_has_no_preview(tmp_path: Path):
    assert (
        file_change_preview.preview(
            "read_file", {"path": "a"}, base=tmp_path, sensitive=is_sensitive_path
        )
        is None
    )
    assert (
        file_change_preview.preview(
            "write_file", {"path": "a"}, base=tmp_path, sensitive=is_sensitive_path
        )
        is None
    )
    assert (
        file_change_preview.preview(
            "write_file", "not json", base=tmp_path, sensitive=is_sensitive_path
        )
        is None
    )


def test_a_file_whose_contents_are_not_read(tmp_path: Path):
    """A sensitive file, and one outside the folder: named, never read, no chip."""
    (tmp_path / ".env").write_text("TOKEN=1\n")
    for rel in (".env", "../outside.txt"):
        shown = file_change_preview.preview(
            "write_file", {"path": rel, "content": "x"}, base=tmp_path, sensitive=is_sensitive_path
        )
        assert shown is not None and not shown.shown and shown.before == shown.after == ""
        session = _session(tmp_path)
        file_changes._capture_file_change(session, "write_file", {"path": rel, "content": "x"})
        assert session._file_changes == []


def test_the_diff_says_how_many_lines_it_left_out():
    before = "".join(f"line {i}\n" for i in range(1000))
    diff, truncated = file_change_preview.unified(before, "", "big.txt")
    lines = diff.split("\n")
    assert truncated is True
    assert len(lines) == file_change_preview.DIFF_LINES + 1
    assert lines[-1] == f"… {1000 + 3 - file_change_preview.DIFF_LINES} more lines"


def test_replace_all_replaces_every_match_and_otherwise_the_first(tmp_path: Path):
    (tmp_path / "a.txt").write_text("x x x\n")

    def after(**extra):
        args = {"path": "a.txt", "old_str": "x", "new_str": "y", **extra}
        shown = file_change_preview.preview(
            "edit_file", args, base=tmp_path, sensitive=is_sensitive_path
        )
        assert shown is not None
        return shown.after

    assert after() == "y x x\n"
    assert after(replace_all=True) == "y y y\n"


def test_a_side_past_the_snapshot_cap_is_cut(tmp_path: Path):
    """Each side is read up to MAX_SNAPSHOT characters, and a diff of a cut side says so even when
    its lines fit."""
    big = "z" * (file_change_preview.MAX_SNAPSHOT + 10)
    diff, truncated = file_change_preview.unified("a\n", big, "a.txt")
    assert truncated is True and len(diff.split("\n")) < file_change_preview.DIFF_LINES
    assert big not in diff and "z" * file_change_preview.MAX_SNAPSHOT in diff
    _, before_cut = file_change_preview.unified(big, "a\n", "a.txt")
    assert before_cut is True
    assert file_change_preview.unified("a\n", "b\n", "a.txt")[1] is False
