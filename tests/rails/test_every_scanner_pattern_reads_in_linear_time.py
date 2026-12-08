"""Every pattern the install scanner reads with takes time in line with the length of the line.

A pattern that backtracks reads a long line in time that grows with its square or its cube, so one
untrusted file under the 16 MB read limit holds an install scan for hours (#3852). Each pattern a
scanner module holds at its top level runs on adversarial one-line texts of 4,000 and of 16,000
characters: four times the text may take about four times as long, and the check fails past eight.
Each pattern is a case of its own, named for the name that holds it alone, or for the table and
the row that hold it, so the time one case takes stays the same as the modules add patterns, and
the workers share the cases out. A pattern with more than SLICE probes is read in slices of them,
each a case, and a case stops at its first slow probe: so no case holds most of the time the
patterns take, and a pattern that backtracks fails by its own assertion, not by the time limit.

The texts are longer than the windows the execution rules read in: their lookaheads read up to
1,000 characters from where they start, and their possessive rests up to 4,000, reading each
character once; the long-line check's 32,769 characters are read only from a line's start. Inside
a window a pattern looks at each place up to the window's end, so on a text shorter than its window
the read grows faster than the text, then grows with it once the text is longer. Measured on texts
of 1,000 and 4,000 characters, the one-liner lookaheads read four times the text in six to seven
times as long, and a busy macOS runner measured eleven. On texts longer than the window the same
read takes four to five times as long. A window longer than the longer text still reads in square
time here, and fails.

A ratio over the limit is measured again, with more reads, before it is reported: a busy runner can
slow one quickest read, but a pattern that backtracks is over the limit every time. A ratio over the
limit on a longer read of over a second is reported at once: a linear pattern's longer read stays
well under a second unless its shorter one is near the 0.2 s it may take, and reading a pattern
that backtracks that slowly nine times more would hold the test for half a minute. So a slow probe
takes about 15 s at most, on a runner whose longer read lands just under a second; the three
plants whose slow probe comes near that on CI carry caps of their own (PLANT_TIMEOUTS, listed in
tests/timeout-marks.toml).

The texts are the timing probe's tokens, repeated, and each pattern's own near misses: the start of
its shortest match, cut short, repeated. A pattern has a shortest match for each alternative of
every branch in it, however deep, so an alternative behind a prefix it shares with the others
(which the parser moves out of the branch) is read too. And for each run in a pattern, the text
that reaches the run once is followed by what the run, or what comes after it, reads, repeated:
two runs that can each read the same words backtrack only on a text that starts once and then
repeats. The modules' sources say which top-level names build a pattern, so a pattern added to any
of them is timed too; a name that yields nothing to time fails.
"""

from __future__ import annotations

import ast
import importlib
import re
import time
from re import _constants as k  # type: ignore[attr-defined]
from re import _parser as parser  # type: ignore[attr-defined]
from typing import Any

import pytest
import source_index

MODULES = (
    "personalclaw.supply_chain",
    "personalclaw.install_instructions",
    "personalclaw.scan_remote_exec",
)
#: The timing probe's tokens: the words the rules start with, and the characters they skip over.
TOKENS = (
    "curl ", "| ", "python -c exec( ", "base64 -d ", "rm -rf ", "wget ", "eval ", "http://", " ",
    "\\", "a", "$(", "sh -c ", "iwr ", "-", "~/.", "import ", "os.system(", "open(", "/",
)  # fmt: skip
#: The two lengths of text each pattern reads: past the windows the patterns read in.
SHORT, LONG = 4000, 16000
#: Four times the text may take this many times as long, at most.
LIMIT = 8.0
#: A read of the longer text quicker than this is too quick for the ratio to mean anything.
FLOOR = 0.005
#: The reads a time is the quickest of: first, then again for a ratio over the limit.
READS, AGAIN = 5, 9
#: A read of the longer text slower than this, over the limit, is reported without reading again.
SLOW = 1.0
SLICE = 96
_CANDIDATES = "a x1-/ .=:(|\\\"'"


def _patterns(value: Any) -> list[re.Pattern[str]]:
    """The patterns *value* holds: itself, a capped pattern's own, or those in a table of them."""
    if isinstance(value, re.Pattern):
        return [value]
    if isinstance(getattr(value, "regex", None), re.Pattern):
        return [value.regex]
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, (list, tuple, set, frozenset)):
        return [p for item in value for p in _patterns(item)]
    return []


def _builds_a_pattern(node: ast.AST) -> bool:
    return any(
        isinstance(call, ast.Call)
        and isinstance(call.func, (ast.Attribute, ast.Name))
        and (call.func.attr if isinstance(call.func, ast.Attribute) else call.func.id)
        in {"compile", "CappedPattern"}
        for call in ast.walk(node)
    )


def _pattern_names(module: str) -> list[str]:
    """The top-level names *module*'s source assigns a value built with ``re.compile``."""
    rel = "src/" + module.replace(".", "/") + ".py"
    (path,) = [p for p in source_index.package_files() if source_index.rel(p) == rel]
    names: list[str] = []
    for node in source_index.tree(path).body:
        if isinstance(node, ast.Assign) and _builds_a_pattern(node.value):
            names += [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and node.value and _builds_a_pattern(node.value):
            names += [node.target.id] if isinstance(node.target, ast.Name) else []
    return names


def _row_names(value: Any) -> dict[str, str]:
    """The name each row of the table *value* gives the one pattern it holds, by that pattern's
    source: a dict's key, or the string a tuple row starts with. A row with no name, or with more
    than one pattern, gives none."""
    if isinstance(value, dict):
        rows = list(value.items())
    elif isinstance(value, (list, tuple)):
        rows = [(row[0], row) for row in value if isinstance(row, tuple) and row]
    else:
        return {}
    named: dict[str, str] = {}
    for row_name, row in rows:
        held = _patterns(row)
        if isinstance(row_name, str) and len(held) == 1:
            named.setdefault(held[0].pattern, row_name)
    return named


def _timed() -> dict[str, tuple[str, re.Pattern[str]]]:
    """Every pattern the modules hold, by its source, with the name it was found under: the first
    name that holds it alone, if one does, else the first table that holds it, and the row's
    name after a colon where that table names its rows."""
    found: dict[str, tuple[str, re.Pattern[str]]] = {}
    alone: set[str] = set()
    for module in MODULES:
        loaded = importlib.import_module(module)
        for name in sorted(vars(loaded)):
            value = getattr(loaded, name)
            held = _patterns(value)
            rows = _row_names(value) if len(held) > 1 else {}
            for pattern in held:
                if len(held) == 1 and pattern.pattern not in alone:
                    alone.add(pattern.pattern)
                    found[pattern.pattern] = (f"{module}.{name}", pattern)
                else:
                    row = rows.get(pattern.pattern)
                    where = f"{module}.{name}:{row}" if row else f"{module}.{name}"
                    found.setdefault(pattern.pattern, (where, pattern))
    return found


def _in(ch: str, items: list[tuple[Any, Any]]) -> bool:
    word = ch.isalnum() or ch == "_"
    category = {
        k.CATEGORY_DIGIT: ch.isdigit(),
        k.CATEGORY_NOT_DIGIT: not ch.isdigit(),
        k.CATEGORY_SPACE: ch.isspace(),
        k.CATEGORY_NOT_SPACE: not ch.isspace(),
        k.CATEGORY_WORD: word,
        k.CATEGORY_NOT_WORD: not word,
    }
    negate, hit = False, False
    for op, av in items:
        negate |= op == k.NEGATE
        hit |= (
            (op == k.LITERAL and ord(ch) == av)
            or (op == k.RANGE and av[0] <= ord(ch) <= av[1])
            or (op == k.CATEGORY and category.get(av, False))
        )
    return hit != negate


_REPEATS = (k.MAX_REPEAT, k.MIN_REPEAT, k.POSSESSIVE_REPEAT)
#: How many of the items after a run make up the texts read after it, at most.
_AFTER = 8


def _member(items: list[tuple[Any, Any]]) -> str:
    """A character the class *items* holds: a probe character if one is in it, else its first."""
    found = next((c for c in _CANDIDATES if _in(c, items)), None)
    if found is not None:
        return found
    if not any(op == k.NEGATE for op, _ in items):
        for op, av in items:
            if op == k.LITERAL:
                return chr(av)
            if op == k.RANGE:
                return chr(av[0])
    return "a"


def _shortest(sub: Any) -> str:
    """A shortest text the parsed *sub* matches, its assertions aside."""
    out = []
    for op, av in sub:
        if op == k.LITERAL:
            out.append(chr(av))
        elif op in (k.NOT_LITERAL, k.ANY):
            out.append("a" if av != ord("a") else "b")
        elif op in (k.IN, k.CATEGORY):
            out.append(_member(av if op == k.IN else [(op, av)]))
        elif op in _REPEATS:
            out.append(_shortest(av[2]) * av[0])
        elif op == k.SUBPATTERN:
            out.append(_shortest(av[-1]))
        elif op == k.BRANCH:
            out.append(_shortest(av[1][0]))
    return "".join(out)


def _texts(sub: Any) -> list[str]:
    """Shortest texts the parsed *sub* matches: one with every branch at its first alternative,
    then one for each other alternative of every branch, however deep, and one with each run
    read once."""
    items = list(sub)
    base = [_shortest([item]) for item in items]
    out = ["".join(base)]
    for i, (op, av) in enumerate(items):
        if op == k.BRANCH:
            variants = [t for alternative in av[1] for t in _texts(alternative)]
        elif op == k.SUBPATTERN:
            variants = _texts(av[-1])
        elif op in _REPEATS:
            variants = [t * max(av[0], 1) for t in _texts(av[2])]
        else:
            continue
        for variant in variants:
            text = "".join(base[:i]) + variant + "".join(base[i + 1 :])
            if text not in out:
                out.append(text)
    return out


def _near_misses(pattern: re.Pattern[str]) -> set[str]:
    """Each shortest match cut short, alone and with a space after it."""
    out: set[str] = set()
    for whole in _texts(parser.parse(pattern.pattern, pattern.flags)):
        for cut in {len(whole) // 2, len(whole) - 1, len(whole)} - {0}:
            out |= {whole[:cut], whole[:cut] + " "}
    return out


def _runs(sub: Any, head: str = "") -> set[tuple[str, str]]:
    """For each run in the parsed *sub* (a repeat of more than one), however deep: the shortest
    text that reaches it, once, and each text that the run, or what follows it, reads."""
    items = list(sub)
    base = [_shortest([item]) for item in items]
    out: set[tuple[str, str]] = set()
    for i, (op, av) in enumerate(items):
        before = head + "".join(base[:i])
        if op in _REPEATS and av[1] > 1:
            after = {"".join(base[i + 1 : i + 1 + m]) for m in range(1, _AFTER + 1)}
            out |= {(before, unit) for unit in {_shortest(av[2]), *after} if unit}
            out |= _runs(av[2], before)
        elif op == k.SUBPATTERN:
            out |= _runs(av[-1], before)
        elif op == k.BRANCH:
            for alternative in av[1]:
                out |= _runs(alternative, before)
    return out


def _probes(pattern: re.Pattern[str]) -> list[tuple[str, str]]:
    """Each text *pattern* is timed on, as ``(head, token)``: *head* once, then *token* repeated."""
    tokens = {("", token) for token in (*TOKENS, *_near_misses(pattern))}
    return sorted(tokens | _runs(parser.parse(pattern.pattern, pattern.flags)))


def _line(token: str, n: int, head: str = "") -> str:
    return (head + token * (n // len(token) + 1))[:n]


def _seconds(pattern: re.Pattern[str], text: str, reads: int = READS) -> float:
    """The quickest of *reads* reads, in this process's own CPU time (``process_time``): a read
    that grows faster than its line still shows in it, and a busy machine's other work, which a
    wall clock counts, does not."""
    best = float("inf")
    for _ in range(reads):
        start = time.process_time()
        pattern.search(text)
        best = min(best, time.process_time() - start)
    return best


def test_every_pattern_a_scanner_module_holds_is_timed() -> None:
    timed = _timed()
    sourced = [f"{module}.{name}" for module in MODULES for name in _pattern_names(module)]
    assert len(sourced) >= 12, f"found only {sourced}: this check would pass vacuously"
    untimed = [name for name in sourced if not _patterns(_resolve(name))]
    assert untimed == [], f"top-level names that build a pattern but yield none to time: {untimed}"
    assert _resolve("personalclaw.scan_remote_exec.REMOTE_EXEC").pattern in timed


def _resolve(dotted: str) -> Any:
    module, _, name = dotted.rpartition(".")
    return getattr(importlib.import_module(module), name)


def _over_the_limit(pattern: re.Pattern[str], head: str, token: str) -> str | None:
    """Why *pattern* reads *head*, then *token* repeated, in more than linear time, or None: a
    short text that takes too long, a ratio over the limit on a long read that takes too long, or
    a ratio over the limit at the first measurement and at the second. The first measurement makes
    all its reads however slow they are, so a pattern that backtracks costs five reads of each text
    before it is reported."""
    short = _seconds(pattern, _line(token, SHORT, head))
    if short > 0.2:
        return f"{short:.2f} s for {SHORT:,} characters"
    long = _seconds(pattern, _line(token, LONG, head))
    if long <= FLOOR or long <= LIMIT * short:
        return None
    first = long / max(short, 1e-9)
    if long > SLOW:
        return f"x{first:.0f} for four times the text, {long:.1f} s for {LONG:,} characters"
    short = _seconds(pattern, _line(token, SHORT, head), AGAIN)
    long = _seconds(pattern, _line(token, LONG, head), AGAIN)
    if long <= FLOOR or long <= LIMIT * short:
        return None
    return f"x{first:.0f}, then x{long / max(short, 1e-9):.0f}, for four times the text"


def _cases() -> list[Any]:
    """The full read's cases. A name more than one pattern was found under numbers the later
    ones, in the order of their sources. A pattern with more than SLICE probes is read in the
    fewest runs of its sorted probes that hold at most SLICE each, as even in size as they can be,
    each a case of its own."""
    cases: list[Any] = []
    count: dict[str, int] = {}
    for name, pattern in sorted(_timed().values(), key=lambda found: (found[0], found[1].pattern)):
        count[name] = count.get(name, 0) + 1
        case = name if count[name] == 1 else f"{name}-{count[name]}"
        probes = _probes(pattern)
        k = max(1, -(-len(probes) // SLICE))
        size = -(-len(probes) // k)
        for j in range(k):
            case_id = case if k == 1 else f"{case}/probes-{j + 1}-of-{k}"
            part = tuple(probes[j * size : (j + 1) * size])
            cases.append(pytest.param(case, pattern, part, id=case_id))
    return cases


@pytest.mark.parametrize(("name", "pattern", "probes"), _cases())
def test_every_scanner_pattern_reads_a_line_in_time_linear_in_its_length(
    name: str, pattern: re.Pattern[str], probes: tuple[tuple[str, str], ...]
) -> None:
    assert probes, f"{name} has no probe to read"
    for head, token in probes:
        why = _over_the_limit(pattern, head, token)
        if why is not None:
            text = f"{head!r} then {token!r}" if head else repr(token)
            pytest.fail(
                f"{name} ({pattern.pattern[:60]!r}) reads a long line in more than linear time,"
                f" on {text}: {why}"
            )


PLANT_TIMEOUTS = {
    "nested-runs": pytest.mark.timeout(60),
    "the-quarantine-rule-unbounded": pytest.mark.timeout(60),
    "the-archive-password-rule-unbounded": pytest.mark.timeout(60),
}


# Test list first: the new plants extend this test, the one that already plants a pattern
# that backtracks and asks the probes to reach its square-time read.
@pytest.mark.parametrize(
    "planted",
    [
        # backtracks: each `dd ` restarts the unbounded run to the line's end
        pytest.param(r"\bdd\s+[^\n]*\bof=/dev/sd", id="an-unbounded-run"),
        # the same run behind a prefix every alternative shares, which the parser moves out of
        # the branch: only the second alternative's near misses reach it
        pytest.param(r"\bcat\s+x|\bdd\s+[^\n]*\bof=/dev/sd", id="a-later-alternative"),
        # two runs that each read the same flags: only a text that starts once, then repeats a
        # flag of the class's own, reaches it
        pytest.param(
            r"\bzap:\s+(?:-\w+\s+)*-\w*[kq]\w*\s+(?:-\w+\s+)*done\b",
            id="nested-runs",
            marks=PLANT_TIMEOUTS["nested-runs"],
        ),
        # two install-instruction rules as they were before their gaps were bounded
        pytest.param(
            r"\bxattr\s+(?:-\w+\s+)*-\w*[dw]\w*\s+(?:-\w+\s+)*[\"']?com\.apple\.quarantine\b"
            r"|\bxattr\s+(?:-\w+\s+)*-\w*c\w*(?=\s|$)"
            r"|\bspctl\s+(?:--master-disable|--global-disable|--disable)\b",
            id="the-quarantine-rule-unbounded",
            marks=PLANT_TIMEOUTS["the-quarantine-rule-unbounded"],
        ),
        pytest.param(
            r"\bunzip\s+(?:-\w+\s+)*-P\s*\S+"
            r"|\b7z[az]?\s+[ex]\b[^\n]*?\s-p\S*"
            r"|\bunrar\s+[ex]\b[^\n]*?\s-p\S+",
            id="the-archive-password-rule-unbounded",
            marks=PLANT_TIMEOUTS["the-archive-password-rule-unbounded"],
        ),
        # a lookahead whose window is longer than the texts: square time on every text here
        pytest.param(
            r"\bpython\s+-c\b(?=[^\n]{0,100000}?\burlopen\b)", id="a-window-past-the-texts"
        ),
    ],
)
def test_the_check_finds_a_pattern_that_reads_in_square_time(planted: str) -> None:
    pattern = re.compile(planted)
    assert any(
        _over_the_limit(pattern, head, token) for head, token in _probes(pattern)
    ), "the probes no longer reach the square-time read"


# Test list first: the closest existing test is the plant test above, which reads planted patterns
# through _over_the_limit on the real clock. It is not extended because no real read can be made to
# take no time, or over a second, on demand; these swap _seconds for a clock that returns set times,
# so each holds one branch the real reads do not reach every run: the read past SLOW that is not
# measured again, the read past SLOW under the limit that is not reported, and a shorter read of
# 0.0 s that the ratio does not divide by.
def _set_clock(monkeypatch: pytest.MonkeyPatch, times: list[float]) -> list[tuple[int, int]]:
    """``_seconds`` returns *times* in order (then the last again); the list returned records each
    call as ``(length of its text, its reads)``."""
    calls: list[tuple[int, int]] = []
    left = iter(times)

    def clock(pattern: re.Pattern[str], text: str, reads: int = READS) -> float:
        calls.append((len(text), reads))
        return next(left, times[-1])

    monkeypatch.setitem(globals(), "_seconds", clock)
    return calls


def test_a_slow_longer_read_over_the_limit_is_reported_without_reading_it_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _set_clock(monkeypatch, [0.1, 1.5])
    why = _over_the_limit(re.compile("a"), "", "a")
    assert why is not None and "1.5 s for 16,000 characters" in why, why
    assert calls == [(SHORT, READS), (LONG, READS)], "a read past SLOW was measured again"


def test_a_slow_longer_read_under_the_limit_is_not_reported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _set_clock(monkeypatch, [0.2, 1.5])
    assert _over_the_limit(re.compile("a"), "", "a") is None, "a read under the limit was reported"
    assert calls == [(SHORT, READS), (LONG, READS)], "a read under the limit was measured again"


def test_a_shorter_read_of_no_time_is_measured_again_without_dividing_by_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _set_clock(monkeypatch, [0.0, 0.01, 0.0, 0.01])
    why = _over_the_limit(re.compile("a"), "", "a")
    assert why is not None and ", then x" in why, why
    assert calls == [(SHORT, READS), (LONG, READS), (SHORT, AGAIN), (LONG, AGAIN)]
