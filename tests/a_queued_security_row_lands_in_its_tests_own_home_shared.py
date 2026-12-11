"""What the suite's conftest and the behaviour module of its Security Event Log reset share.

The behaviour module:
``tests/test_a_queued_security_row_lands_in_its_tests_own_home.py``

Every test gets a log of its own: the conftest forgets the log's singleton before and after
each test, so the next ``sel()`` binds to the next test's home. A row handed to the log's own
thread (``sel_log_soon``, or a ``sel_log_async`` whose caller was cancelled) is written when
that thread gets to it, through whichever log ``sel()`` is then. A reset that does not wait for
the thread let a row a test handed over land in the log of the test after it.
"""

from __future__ import annotations

#: How long a reset waits for the log's thread to write what it was handed: well under the
#: suite's 30 s timeout, so a write that never ends fails as the reset's own wait.
DRAIN_SECONDS = 10


def reset_sel() -> None:
    """Write every row already handed to the log's thread, then forget the log's singleton.

    A writer that never started a thread was handed nothing, and is left without one: starting
    it here would put a thread in every test's process."""
    from personalclaw import sel

    try:
        if sel._WRITER._threads:
            sel._WRITER.submit(lambda: None).result(timeout=DRAIN_SECONDS)
    finally:
        sel.SecurityEventLog._instance = None
        sel.SecurityEventLog._initialized = False
