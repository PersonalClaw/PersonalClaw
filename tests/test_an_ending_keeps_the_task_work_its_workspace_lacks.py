"""A loop's ending keeps each task's work its workspace lacks; only a delete discards it.

A Code loop's task worker works in its own git worktree, on its own branch. When the run ends
(``manager.end_run``), a finished or stopped loop removes the worktrees whose work its workspace
already has (or that made none) and keeps the rest, an edit not yet committed included: that is
committed on the task's own branch, as git is configured to commit there, so the review its owner
reads on the loop's page is what a merge would bring in. A delete discards them all, as its dialog
says.

Read here at its seam, ``end_run`` on a loop over a small git repository with three task
worktrees, the loop's workers faked: quick.

Closest tests: ``test_a_loop_that_ends_keeps_the_work_nobody_merged.py::
test_a_stopped_run_keeps_the_work_nobody_merged`` (and its budget endings), not extended because
it is deep: it drives the whole loop (start, schedule, a task worker fanned out), so the rule ran
only before a loop change was done. ``test_loop_pause_halts_worker_turn.py::
test_an_ending_removes_task_workers_through_the_public_surface`` calls ``end_run`` quick, but
reads the workers' nudge loops, not their worktrees, so it is not extended either.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from personalclaw.loop import manager, store, worktree
from personalclaw.loop.loop import Loop, LoopStatus

pytestmark = pytest.mark.quick

#: The three tasks: one committed its work, one left an edit uncommitted, one made nothing.
COMMITTED, EDITED, NOTHING = "t-committed", "t-edited", "t-nothing"
TASKS = (COMMITTED, EDITED, NOTHING)


def _git(cwd: Path | str, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(Path(cwd).parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    done = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, env=env, text=True
    )
    return done.stdout.strip()


class _Svc:
    """The nudge service's public surface, with no rows: the workers here have none."""

    def get_by_session(self, session_name: str) -> None:
        return None

    def list_all(self) -> list[Any]:
        return []

    async def update(self, loop_id: str, **kw: Any) -> None:
        return None

    async def remove(self, loop_id: str) -> None:
        return None


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The repository and its three task worktrees, built with git once for the module; each case
    works on its own copy (``ended``), so the cases stay independent."""
    root = tmp_path_factory.mktemp("template")
    ws = root / "newsfold"
    ws.mkdir()
    (ws / "CHANGELOG.md").write_text("# Changelog\n\n### Fixed\n", encoding="utf-8")
    _git(ws, "init", "-q")
    # The identity its owner configured: what the ending commits on a task's branch carries it.
    _git(ws, "config", "user.name", "t")
    _git(ws, "config", "user.email", "t@example.com")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "init")
    # Each task's worktree on its own branch, as ``worktree.add_worktree`` makes one (no scope).
    for tid in TASKS:
        _git(ws, "worktree", "add", "-q", "-B", worktree.branch_name(tid), str(root / tid), "HEAD")
    (root / COMMITTED / "CHANGELOG.md").write_text("# Changelog\n\n### Fixed\n- Escaped once.\n")
    _git(root / COMMITTED, "commit", "-q", "-am", "escape the digest titles once")
    (root / EDITED / "NOTES.md").write_text("Digest titles: escape once.\n", encoding="utf-8")
    return root


@pytest.fixture
def ended(template: Path, tmp_path: Path) -> tuple[Loop, Path]:
    """A running Code loop over its own copy of the repository, each task's worktree copied to
    where the loop keeps it (under this test's home)."""
    ws = tmp_path / "newsfold"
    shutil.copytree(template / "newsfold", ws, symlinks=True)
    for tid in TASKS:
        path = Path(worktree.worktree_path(str(ws), tid))
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(template / tid, path, symlinks=True)
        # The two links between a repository and a worktree of it, written as `git worktree
        # repair` writes them: repair itself follows the copy's link back to the template.
        (path / ".git").write_text(f"gitdir: {ws / '.git' / 'worktrees' / tid}\n")
        (ws / ".git" / "worktrees" / tid / "gitdir").write_text(f"{path / '.git'}\n")
    loop = store.create(
        Loop(
            id="",
            name="digest titles",
            kind="code",
            task="add a Fixed line for the digest titles",
            workspace_dir=str(ws),
            kind_config={"queued_task_ids": list(TASKS)},
        )
    )
    return store.update_status(loop.id, LoopStatus.RUNNING), ws


def _end(loop: Loop, *, deleted: bool = False) -> None:
    """End the run as a Stop does, or as a delete does (before its row goes). Every other ending
    (a spent budget, a finished plan) runs the same ``end_run``."""
    state = SimpleNamespace(_sessions={}, sessions=None)
    if deleted:
        asyncio.run(manager.end_run(state, _Svc(), loop.id, discard=True))
    else:
        asyncio.run(manager.stop(state, _Svc(), loop.id))


def _held(ws: Path, tid: str) -> tuple[bool, bool]:
    """Whether the task's worktree and its branch are still there."""
    return os.path.isdir(worktree.worktree_path(str(ws), tid)), worktree.branch_exists(str(ws), tid)


def test_an_ending_keeps_the_work_its_workspace_lacks_and_removes_the_rest(ended) -> None:
    """🔴 Red before (a plant): an ending that discarded as a delete does removed the committed
    and the uncommitted work with the empty one, and nothing in the quick tier noticed."""
    loop, ws = ended
    _end(loop)

    assert _held(ws, COMMITTED) == (True, True), "the committed work went with the ending"
    assert _held(ws, EDITED) == (True, True), "the uncommitted edit went with the ending"
    assert _held(ws, NOTHING) == (False, False), "a task that made nothing kept its worktree"
    # The edit is committed on the task's own branch, so its review is what a merge brings in.
    edited = worktree.worktree_path(str(ws), EDITED)
    assert _git(edited, "status", "--porcelain") == "", "the edit was left uncommitted"
    assert "NOTES.md" in _git(ws, "show", "--name-only", "--format=", worktree.branch_name(EDITED))
    assert _git(ws, "status", "--porcelain") == "", "the ending changed the workspace itself"


def test_a_delete_discards_every_task_worktree_whatever_it_holds(ended) -> None:
    loop, ws = ended
    _end(loop, deleted=True)

    for tid in TASKS:
        assert _held(ws, tid) == (False, False), f"the delete kept {tid}'s worktree or branch"
