"""A Code loop merges a task's work only as its posture and its owner's approval say.

A loop that asks nobody merges each task's reviewed work itself. An Attended loop merges one only
when its owner approved the very commit the review read: no approval, an approval of an older
commit, or a review that read no commit, and nothing merges until it is asked again.

Read here at its seam, ``sdlc.merge_decision``, the decision the scheduler's reap acts on: quick.

Closest test: ``test_an_attended_loop_merges_only_what_its_owner_approves.py``, not extended
because it is deep: it drives an Attended loop through real task worktrees, so the decision it
rests on ran on the routine run only when a change reached it. It stays, and pins the call site.
"""

from __future__ import annotations

import pytest

from personalclaw.loop.kinds.sdlc import merge_decision

pytestmark = [pytest.mark.quick, pytest.mark.security]

TIP, OLDER = "4f1c2a9", "0b77e31"


@pytest.mark.parametrize(
    ("approved", "reviewed"),
    [("", ""), ("", TIP), (TIP, TIP), (OLDER, TIP), (TIP, "")],
)
def test_a_loop_that_asks_nobody_merges_its_reviewed_work_itself(approved, reviewed) -> None:
    assert merge_decision(False, approved, reviewed) == "loop"


@pytest.mark.parametrize(
    ("approved", "reviewed", "decision"),
    [
        pytest.param(TIP, TIP, "owner", id="approved at the commit the review read"),
        pytest.param("", TIP, "wait", id="not approved"),
        pytest.param(OLDER, TIP, "wait", id="approved at an older commit"),
        pytest.param(TIP, "", "wait", id="a review that read no commit"),
        pytest.param("", "", "wait", id="no approval and no commit read"),
    ],
)
def test_an_attended_loop_merges_only_at_the_commit_its_owner_approved(
    approved, reviewed, decision
) -> None:
    """🔴 Red before as a planted bug at this seam: an Attended loop treated as asking nobody, or
    an approval of an older commit taken as approval, merges here."""
    assert merge_decision(True, approved, reviewed) == decision
