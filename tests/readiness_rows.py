"""What the readiness tests share: a fixture producer, the rows it answers, and a clean registry.

``personalclaw.readiness`` is imported when a test runs (:func:`readiness`), never when a module is
collected, so on a tree without it each test fails on its own. Every test reads a registry, a frame
sender, a coalescer and a remembered ``since`` of its own (:func:`fresh_module`, which each test
module's ``fresh`` fixture yields from), so nothing a test registers or sends crosses into the
next one.

The fixture producer reads a :class:`Board`: facts already measured, by name, the way every real
producer reads a board that already measures (the provider availability board, the MCP status
records). The board counts what it was asked: ``reads`` (a producer read it), ``loads`` (a
``per_read`` loader ran) and ``measured`` (something started a measurement), which a read must never
do. Each producer's own issue adds its rows beside :data:`FIXTURE_ROWS`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import pytest


def readiness() -> Any:
    """The module under test, imported at the call."""
    from personalclaw import readiness as module

    return module


def display_mask() -> Any:
    """The display mask every producer registers its reasons through."""
    from personalclaw.security import redact_for_display

    return redact_for_display


def fresh_module(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The readiness module with an empty registry, no frame sender, no frame due or sent and no
    remembered ``since``; ``None`` on a tree without it (each test then fails on its import)."""
    try:
        from personalclaw import readiness as module
    except ImportError:
        yield None
        return
    monkeypatch.setattr(module, "_PRODUCERS", {})
    monkeypatch.setattr(module, "_SINCE", {})
    monkeypatch.setattr(module, "_frames_to", None)
    monkeypatch.setattr(module, "_due", {})
    monkeypatch.setattr(module, "_last_sent", {})
    yield module


#: What the fixture producer measured, as its own words, and the one state each maps to. Together
#: the rows reach every state, so a state no producer can answer is a red (both directions).
FIXTURE_ROWS: tuple[tuple[str, str], ...] = (
    ("answering", "ready"),
    ("starting", "checking"),
    ("turned off by the owner", "switched_off"),
    ("defined, not yet allowed", "waiting_for_allow"),
    ("its URL is not set", "needs_setup"),
    ("signed out", "needs_sign_in"),
    ("a scope it lacks", "needs_access"),
    ("its program is missing", "needs_prerequisite"),
    ("named, not installed", "not_installed"),
    ("its quota is used up", "exhausted"),
    ("exited on start", "failed"),
    ("three failed starts", "stopped"),
    ("cannot run on this machine", "unavailable"),
    ("withdrawn by its source", "withdrawn"),
    ("its check timed out", "unknown"),
)


@dataclass
class Board:
    """What the fixture producer reads, and how often it was read, loaded or measured."""

    facts: dict[str, tuple[str, list[Any]]] = field(default_factory=dict)
    reads: int = 0
    loads: int = 0
    measured: int = 0

    def measure(self, name: str) -> None:
        """What a probe does: a read must never come here."""
        self.measured += 1

    def _load(self) -> dict[str, tuple[str, list[Any]]]:
        self.loads += 1
        return dict(self.facts)

    def producer(self, name: str, part: str) -> tuple[str, list[Any]] | None:
        """``(label, facts)`` for *name*, or ``None`` when nothing answers to it."""
        listing = readiness().per_read("fixture-board", self._load)
        self.reads += 1
        if name not in listing:
            return None
        label, facts = listing[name]
        return (f"{label} · {part}" if part else label, list(facts))


def fact_for(status: str, **fields: Any) -> Any:
    """The fact the fixture producer answers for one of its own *status* words."""
    state = dict(FIXTURE_ROWS)[status]
    return readiness().Fact(
        state=state, reason="" if state == "ready" else f"It is {status}.", **fields
    )


def register_every_kind(board: Board) -> None:
    """The fixture producer, for every subject kind, through the display mask."""
    rd = readiness()
    for kind in rd.SUBJECT_KINDS:
        rd.register_producer(kind, board.producer, mask=display_mask())
