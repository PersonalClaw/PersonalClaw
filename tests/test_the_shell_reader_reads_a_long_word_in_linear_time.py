"""The shell reader reads a word in time linear in its length, however long it is.

🔴 Red before: deciding whether a tilde in a word expands joined the whole word so far for every
character of it, so a 1 MB word took minutes. Every command the agent runs is read this way
before it runs (``security._may_push``, the deny list, a command's effects), so one long argument
held the gateway's thread for that long.

Each row holds one shape to linear time by its scaling: the CPU time (``tests/cpu_budget.py``) of
reading it at 512 KB, over the time of reading it at 256 KB, in the same process a moment apart, is
about 2 for a linear reading and about 4 for the quadratic one. A load that slows the machine slows
both, so the ratio stands where an absolute budget did not: a 1 MB read that takes 0.3 to 0.6 s on
a laptop took 2.05 s of thread CPU beside a parallel suite, past the 2 s budget it was held to.
A ceiling on the long read alone stays, far above any load, so the quadratic reading (minutes at
1 MB, tens of seconds at 512 KB) still fails at once rather than at the timeout.
"""

from __future__ import annotations

from collections.abc import Callable

import cpu_budget
import pytest

from personalclaw.shell_syntax import lex

#: The long word's length, and the short one's is half of it.
LONG = 512 * 1024
#: The most the long read may take over the short one: 2 for a linear reading, 4 for a quadratic
#: one; each shape read 1.8 to 2.3 at a time and 1.9 to 2.25 at best on a laptop (2026-11-28).
SCALING = 3.0
#: Seconds of CPU the long read may take, through :func:`cpu_budget.limit`: four times a linear
#: reading under the load that broke the old budget (2.05 s at 1 MB, about 1 s at this length;
#: 0.1 to 0.25 s alone), far below the quadratic reading's tens of seconds.
CEILING = 4.0
#: How many times each size is read; the least of each is the reading (a load only adds time).
READS = 3

SHAPES: dict[str, Callable[[int], str]] = {
    "one long word": lambda n: "a" * n,
    "a long name, then tildes": lambda n: "x" * (n // 2) + "=" + "~" * (n // 2),
    "an assignment of colon-tilde pairs": lambda n: "P=" + ":~" * (n // 2),
    "tildes": lambda n: "~" * n,
    "globs": lambda n: "*" * n,
    "a read with one long word": lambda n: "cat notes.md | grep push " + "a" * n,
}


def _scaling(read: Callable[[str], object], shape: Callable[[int], str]) -> tuple[float, float]:
    """*read*'s CPU time for *shape* at :data:`LONG`, and that over its time at half of it: each
    size read :data:`READS` times in turn, the least of each kept. The ceiling is asked after each
    long read, so a reading that is far too slow fails before it is read again."""
    half, whole = shape(LONG // 2), shape(LONG)
    halves: list[float] = []
    wholes: list[float] = []
    for _ in range(READS):
        halves.append(cpu_budget.seconds(lambda: read(half)))
        wholes.append(cpu_budget.seconds(lambda: read(whole)))
        assert wholes[-1] < cpu_budget.limit(CEILING), f"the long read took {wholes[-1]:.2f} s"
    return min(wholes), min(wholes) / max(min(halves), 1e-6)


@pytest.mark.parametrize("shape", list(SHAPES.values()), ids=list(SHAPES))
def test_a_long_word_is_read_in_linear_time(shape) -> None:
    took, ratio = _scaling(lex, shape)
    assert took < cpu_budget.limit(CEILING), f"the long read took {took:.2f} s of CPU"
    assert ratio < SCALING, f"the long read took {ratio:.2f} times the short one ({took:.2f} s)"


def test_a_quadratic_reading_fails_the_scaling() -> None:
    """The check fails what it exists for: a reading that does a quadratic part of work (one pass
    over the word so far every 1 KB, so it stays quick) reads the long word in about 4 times the
    short one."""

    def quadratic(line: str) -> int:
        return sum(line[:end].count("~") for end in range(0, len(line), 1024))

    _took, ratio = _scaling(quadratic, SHAPES["tildes"])
    assert ratio > SCALING, f"a quadratic reading scaled {ratio:.2f}, under the bound"


def test_what_the_reader_says_of_a_long_word_is_unchanged() -> None:
    """The budget changes nothing read: a long assignment's tilde after a colon still expands."""
    tokens = lex("P=" + ":~" * 1000)
    assert tokens is not None and tokens[0][1].tilde
    plain = lex("a" * 1000 + "~")
    assert plain is not None and not plain[0][1].tilde


@pytest.mark.parametrize(
    "line,at", [("ab*c", 2), ("'a b'?x", 3), ("x=~/d[0-9]", 5), ("*", 0)], ids=str
)
def test_a_words_first_glob_is_where_it_is_written(line, at) -> None:
    tokens = lex(line)
    assert tokens is not None and tokens[0][1].glob_at == at
