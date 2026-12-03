"""Hypothesis makes its one heap scan at session start, never inside a worker's first property test.

In CI, where hypothesis's ``ci`` profile derandomizes every property test, the first property test
in a thread makes that thread's PRNG inside its first example and registers it, and
``register_random`` runs ``gc.collect()`` and ``gc.get_referrers()`` over the whole heap. In a
worker thousands of tests in, on a loaded macOS runner, that scan outran the first property test's
timeout. ``conftest._hypothesis_registers_its_prng_while_the_heap_is_small`` makes it at session
start in every process instead. These hold what that call promises:

- it was read against the hypothesis release the lock pins;
- this process's tests run on the PRNG it made at session start;
- the call is where the heap scan happens, and it leaves ``random``'s state, and numpy's, exactly
  as it found them;
- after it, a property test scans nothing.

The tests that call it stand in for ``gc`` inside hypothesis's entropy module, so they read no heap.
"""

from __future__ import annotations

import random
import threading
import tomllib
import types
from pathlib import Path

import conftest
import hypothesis.internal.entropy as entropy
import numpy
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from hypothesis.core import threadlocal

pytestmark = pytest.mark.quick


LOCK = Path(__file__).resolve().parents[1] / "uv.lock"


def _locked(name: str) -> str:
    """The version of *name* the lock pins."""
    packages = tomllib.loads(LOCK.read_text(encoding="utf-8"))["package"]
    return next(p["version"] for p in packages if p["name"] == name)


def _counted(seen: list[str]) -> types.SimpleNamespace:
    """``gc`` as hypothesis's entropy module sees it: each heap scan is recorded and none is made,
    and ``get_referrers`` answers that something holds the PRNG."""
    return types.SimpleNamespace(
        collect=lambda *_: seen.append("collect") or 0,
        get_referrers=lambda *_: seen.append("get_referrers") or [object()],
    )


def _numpy_state() -> tuple:
    kind, keys, pos, has_gauss, gauss = numpy.random.get_state()
    return kind, keys.tobytes(), pos, has_gauss, gauss


def test_the_registration_was_read_against_the_locked_hypothesis() -> None:
    assert _locked("hypothesis") == conftest.HYPOTHESIS_READ_AGAINST, (
        "the lock moved hypothesis: re-read hypothesis.internal.entropy (register_random, "
        "deterministic_PRNG), check that the session-start call still makes the one heap scan, "
        "then set tests/conftest.py's HYPOTHESIS_READ_AGAINST"
    )


def test_this_processes_tests_run_on_the_prng_made_at_session_start() -> None:
    made = conftest.HYPOTHESIS_PRNG_AT_START
    assert made is not None
    assert threadlocal._hypothesis_global_random is made
    assert any(r is made for r in list(entropy.RANDOMS_TO_MANAGE.values()))


def test_the_call_makes_the_scan_and_leaves_random_and_numpy_as_they_were(monkeypatch) -> None:
    """In a thread of its own, which has no PRNG yet, as the main thread had none at session
    start."""
    seen: list[str] = []
    monkeypatch.setattr(entropy, "gc", _counted(seen))
    monkeypatch.setattr(conftest, "HYPOTHESIS_PRNG_AT_START", conftest.HYPOTHESIS_PRNG_AT_START)
    before = random.getstate(), _numpy_state()
    outcome: dict[str, object] = {}

    def call() -> None:
        try:
            outcome["before"] = threadlocal._hypothesis_global_random
            conftest._hypothesis_registers_its_prng_while_the_heap_is_small()
            outcome["after"] = threadlocal._hypothesis_global_random
        except BaseException as error:  # handed to the test's own thread
            outcome["error"] = error

    thread = threading.Thread(target=call)
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    assert outcome["before"] is None
    assert outcome["after"] is not None
    assert seen == ["collect", "get_referrers"]
    assert (random.getstate(), _numpy_state()) == before


def test_a_property_test_after_it_scans_nothing(monkeypatch) -> None:
    """Derandomized, as every property test runs in CI: only then is a thread's PRNG first made,
    and registered, inside an example."""
    seen: list[str] = []
    monkeypatch.setattr(entropy, "gc", _counted(seen))
    before = random.getstate(), _numpy_state()

    @settings(max_examples=5, database=None, derandomize=True)
    @given(st.integers())
    def drawn(n: int) -> None:
        assert isinstance(n, int)

    drawn()
    assert seen == []
    assert (random.getstate(), _numpy_state()) == before
