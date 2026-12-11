# closest: tests/test_a_security_log_write_from_async_code_never_holds_the_loop.py::test_a_write_whose_caller_is_cancelled_while_it_waits_its_turn_is_still_made; not extended: it reads one home, this reads which home the suite's reset leaves a row in  # noqa: E501
"""A security row a test hands to the log's own thread lands in that test's log.

The conftest gives every test a Security Event Log of its own by forgetting the log's singleton
around each test. A row handed to the log's thread is written through whichever log is current
when the thread gets to it, so a reset that did not wait for the thread let a test's row land in
the next test's home. Under one seed, a child's open-file-limit row written that way showed up
in a test that asserts its home has none. Each reset now waits for the thread first
(``reset_sel``).
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from a_queued_security_row_lands_in_its_tests_own_home_shared import reset_sel

from personalclaw import sel

#: Deep: the row's write is held back by a fixed sleep, as a slow disk holds one.
pytestmark = pytest.mark.deep

_OPERATION = "test.queued_row"


def _rows(home: Path) -> list[dict]:
    """*home*'s rows of the operation, read through a log bound to it."""
    reset_sel()
    found = [r for r in sel.SecurityEventLog(home).recent(500) if r.get("operation") == _OPERATION]
    reset_sel()
    return found


def _a_row_the_thread_writes_late() -> None:
    time.sleep(0.2)
    sel.sel().log_api_access(caller="a test", operation=_OPERATION, outcome="failed", source="test")


def test_a_row_handed_to_the_logs_thread_lands_in_the_home_it_was_handed_in(
    tmp_path: Path,
) -> None:
    """🔴 Before: the reset forgot the log at once, the next home's log was bound before the
    thread wrote, and the row landed there."""
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    reset_sel()
    sel.SecurityEventLog(first)
    sel.sel_log_soon(_a_row_the_thread_writes_late)
    reset_sel()
    sel.SecurityEventLog(second)
    sel._WRITER.submit(lambda: None).result(timeout=10)
    assert [r.get("caller_identity") for r in _rows(first)] == ["a test"]
    assert _rows(second) == []
