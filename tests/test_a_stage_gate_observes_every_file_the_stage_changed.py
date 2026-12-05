"""A Code loop's stage gate observes every file the stage changed, read with git.

The gate's judge trusts only what the supervisor observed, so the record must hold the stage's
work as its owner would review it: every file changed since the loop's run started, the diff, and
each changed file as it is now. A record that held only the stage's declared deliverable left the
judge unable to confirm a criterion about a second file, and the loop went Blocked.

Read here at its seam, ``stage_evidence.observe_changes``, on a small git repository: quick.

Closest test: ``test_a_stage_gate_judges_what_the_stage_did.py::
test_a_stage_that_changed_two_files_passes_on_what_its_gate_observed``, not extended because it is
deep: it drives a whole loop through real task worktrees and a real test run, so the rule it rests
on ran only before a loop change was done, never on the routine run.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from personalclaw.loop import stage_evidence

pytestmark = pytest.mark.quick


def _git(ws: Path, *args: str) -> str:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(ws.parent),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=ws, check=True, capture_output=True, env=env, text=True,
    )  # fmt: skip
    return done.stdout.strip()


@pytest.fixture
def workspace(tmp_path: Path) -> tuple[Path, str]:
    """A workspace with one committed file, and the commit the loop's run started from."""
    ws = tmp_path / "newsfold"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "digest.py").write_text("def title(t):\n    return t\n", encoding="utf-8")
    _git(ws, "init", "-q")
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "init")
    return ws, _git(ws, "rev-parse", "HEAD")


def test_the_record_holds_every_changed_file_its_diff_and_its_content(workspace) -> None:
    """🔴 Red before: the gate observed only the deliverable, so a second file the stage changed
    (a new test) was nowhere in what its judge read."""
    ws, base = workspace
    (ws / "src" / "digest.py").write_text(
        "def title(t):\n    return t.replace('&', '&amp;')\n", encoding="utf-8"
    )
    (ws / "tests").mkdir()
    (ws / "tests" / "test_digest.py").write_text(
        "def test_an_ampersand_is_escaped_once():\n    assert True\n", encoding="utf-8"
    )
    # The stage's task work lands as commits, as the scheduler merges each task back.
    _git(ws, "add", "-A")
    _git(ws, "commit", "-q", "-m", "the stage's two tasks")

    observed = stage_evidence.Observed()
    stage_evidence.observe_changes(observed, str(ws), base)

    assert sorted(observed.changed) == ["src/digest.py", "tests/test_digest.py"], observed.changed
    text = "\n".join(observed.blocks)
    assert "replace('&', '&amp;')" in text, "the diff of the edited file is not in the record"
    assert "test_an_ampersand_is_escaped_once" in text, "the new file's content is not in it"
    assert any("2 files" in line and "tests/test_digest.py" in line for line in observed.seen)


def test_an_unchanged_workspace_is_said_to_be_unchanged(workspace) -> None:
    ws, base = workspace
    observed = stage_evidence.Observed()
    stage_evidence.observe_changes(observed, str(ws), base)
    assert observed.changed == []
    assert "Nothing in the workspace differs" in "\n".join(observed.blocks)
