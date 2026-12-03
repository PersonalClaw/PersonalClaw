"""Graph maintenance lets the gateway answer while it runs, and says which pass it is in.

🔴 The defect (Backlog: "Graph maintenance freezes the gateway for minutes, and nothing names
it"). A write to the library marks it dirty, and the next graph-maintenance run makes every pass
over the whole library in a gateway thread. Consolidation's planner compares the pooled items
pairwise, and with no stored vectors it falls back to token overlap, which tokenized BOTH items'
whole texts again for every pair: each a run of regular expressions over the whole string, one
stretch of C that holds the interpreter until it ends. The event loop drops the interpreter on
every file stat and socket read and waits behind that stretch to take it back, so on a library of
large items `/api/health` timed out at 20 s, chats stalled and the process sat at 98% CPU for 4 to
10 minutes, with nothing in the log naming the pass. The planner's dedup step (`pre_dedup`) did
the same before it: on a scratch home of 100 items of 1 MB, 4,950 pairs and 10,000 whole-text
tokenizings, 160 s of the pass's 163 s.

Now each item is tokenized once per pass, for the dedup and the floor alike
(`consolidation.token_lookup`), and every normalizing reads its text in bounded steps
(`consolidation.TOKEN_STEP_CHARS`), a word a step's end cuts in two held over to the next, so the
tokens are exactly the whole text's and no call holds the interpreter for more than a moment.
The consolidate action reads and plans in a worker thread, never on the loop that awaits it (a
workflow's, the Knowledge panel's), and the planner rests a moment after every slice of work
(`consolidation.Pace`), so the loop takes the interpreter back at once. Each pass's time is kept
(`MaintenanceResult.per_pass_secs`) and a slow run's log line names it; and the pass a run is in
is what the running list shows while it runs (`running_now`).

Measured as the gateway feels it: an event loop's 1 ms sleeps, each wake taking the interpreter
back, timed while the action plans. On a scratch home of 100 items of 1 MB, `/api/healthz`
answered in 7.9 s at worst while maintenance ran before, and in 0.087 s after (the row's note):
that measurement takes minutes, so the suite pins what made it, in seconds. Each wake is judged as
``tests/loop_held.py`` judges a step of the loop (#5809): held for the CPU the loop thread and the
rest of the process used while it waited, never more than its wall time, and all of it when the
loop made a blocking call. A planner that holds the interpreter uses CPU while it does; a runner
that stops the process uses none. On a macOS queue shard a wake read 555 ms in wall time against
the 100 ms bound, in a run the change never touched, and the row passed alone in 5 s (run
46466537703).
"""

from __future__ import annotations

import asyncio
import json
import random
import re
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
from loop_held import held, watch

from personalclaw.action_providers import knowledge_maintain_provider as kmp
from personalclaw.action_providers.base import ActionContext
from personalclaw.knowledge import consolidation, maintenance
from personalclaw.knowledge.consolidation import Item, cluster_items, plan_consolidation

pytestmark = pytest.mark.deep


class _Reads:
    """What the planner hands the normalizing expression: one entry per step it reads."""

    def __init__(self) -> None:
        self.real = consolidation._NOT_KEPT
        self.lengths: list[int] = []

    def sub(self, repl: str, text: str) -> str:
        self.lengths.append(len(text))
        return self.real.sub(repl, text)


def test_each_item_is_tokenized_once_a_pass(monkeypatch):
    """The dedup and the floor share one item's tokens."""
    items = [Item(id=f"k{i}", content=f"alpha{i} beta gamma delta " * 900) for i in range(6)]
    made: list[str] = []
    real = consolidation.tokens_of

    def counting(text: str, **how) -> frozenset[str]:
        made.append(text)
        return real(text, **how)

    monkeypatch.setattr(consolidation, "tokens_of", counting)
    plan_consolidation(items, min_size=2)
    assert sorted(made) == sorted(i.text for i in items), "once per item, not once per pair"


def test_every_read_is_a_bounded_step_and_the_whole_text_is_read(monkeypatch):
    items = [Item(id=f"k{i}", content=f"alpha{i} beta gamma delta " * 9000) for i in range(6)]
    reads = _Reads()
    monkeypatch.setattr(consolidation, "_NOT_KEPT", reads)
    plan_consolidation(items, min_size=2)
    assert max(reads.lengths) <= consolidation.TOKEN_STEP_CHARS
    # Each item read twice in all: once for its dedup hash and once for its tokens.
    assert sum(reads.lengths) == 2 * sum(len(i.text.lower()) for i in items), reads.lengths[:4]


def _whole(text: str) -> str:
    """`normalize_for_dedup` as it read a text, in one call over the whole string."""
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", text.lower()).split())


@pytest.mark.parametrize("step", [1, 2, 7, 64, 20_000])
def test_a_text_read_in_steps_is_the_whole_texts(monkeypatch, step):
    """🔴 The planner decides on the whole text's tokens, not on a head of it, and a word a step
    cuts in two is one word: casing, accents, other alphabets, every kind of space, and runs of
    letters longer than a step."""
    rng = random.Random(step)
    alphabet = "abcXYZ019 \t\n\r.,;-_/İKΣé中 \x1c\u00a0" + "q" * 20
    texts = ["", " ", "x", "Ab", "a b", "ΑΣ Σ", "k" * 3 * consolidation.TOKEN_STEP_CHARS]
    texts += [
        "".join(rng.choice(alphabet) for _ in range(rng.randrange(1, 400))) for _ in range(200)
    ]
    monkeypatch.setattr(consolidation, "TOKEN_STEP_CHARS", step)
    for text in texts:
        assert consolidation.normalize_for_dedup(text) == _whole(text), repr(text)
        whole = frozenset(re.findall(r"[a-z0-9]{3,}", _whole(text)))
        assert consolidation.tokens_of(text) == whole, repr(text)


def test_the_token_floor_still_groups_what_is_alike():
    alike = [
        Item(id=f"a{i}", content=f"release notes for version {i} of the parser") for i in range(5)
    ]
    other = [
        Item(id=f"b{i}", content=f"grocery list {i}: apples pears milk bread") for i in range(5)
    ]
    # The floor itself: the dedup would fold each five into one, as near-identical.
    clusters = cluster_items(alike + other, min_size=5, threshold=0.3)
    assert sorted(sorted(i.id for i in c.items) for c in clusters) == [
        [f"a{i}" for i in range(5)],
        [f"b{i}" for i in range(5)],
    ]


def test_the_dedup_still_drops_what_says_the_same_thing():
    said = "The Fed held rates steady in March, citing sticky services inflation. " * 50
    items = [Item(id="k1", content=said), Item(id="k2", content=said.upper() + " !!")]
    plan = plan_consolidation(items, min_size=2)
    assert plan.pre_dedup_merges == [("k1", "k2")], plan.pre_dedup_merges


def _many(count: int = 500) -> list[Item]:
    """Many short items, each about something else: the pairwise work of a library of notes."""
    rng = random.Random(11)
    return [
        Item(id=f"m{i}", content=" ".join(f"m{i}w{rng.randrange(600)}" for _ in range(500)))
        for i in range(count)
    ]


#: The longest a wake of the loop may be held while the action plans.
_BOUND = 0.1
#: How long the planted planner holds the interpreter, and how much of it a wake must be held for
#: to count as catching it: the CPU clock of a busy runner reads a spin short.
_PLANTED = 0.3
_CAUGHT = 0.75 * _PLANTED
#: The switch interval while the planted planner holds the interpreter: longer than its hold, so
#: the loop, waiting for the lock, is not let in between one ``sum`` and the next.
_HELD_SWITCH = 60.0


def _wakes_while_it_plans(
    tmp_path, monkeypatch, *, then=lambda: None, cold: bool = False
) -> tuple[object, list[tuple[float, float, str]]]:
    """The consolidate action awaited on this thread's loop, and each of the loop's 1 ms sleeps
    while it plans: how long the wake held the loop past its sleep (:func:`loop_held.held`), its
    wall time past the sleep, and what it held for. *then* runs after the untimed first run and
    before the timed one (a plant); *cold* times the first run itself, with none before it."""
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    items = _many()
    monkeypatch.setattr(kmp, "_open_store", lambda: object())
    monkeypatch.setattr(kmp, "_load_items", lambda store: items)
    monkeypatch.setattr(kmp, "_vector_lookup", lambda store: None)
    monkeypatch.setattr(kmp, "_hours_since_last_pass", lambda store: 10_000.0)

    def action():
        return kmp.KnowledgeConsolidateActionProvider().execute(
            {}, ActionContext(event="", context="", payload={})
        )

    async def awaited_on_this_loop():
        # Once on a few items first, untimed: the action's first run in a process loads its
        # modules and its config from disk on the loop, about 70 ms on a Mac, a cost of the first
        # call that a worker which ran another test first has already paid, and no planner moves.
        if not cold:
            monkeypatch.setattr(kmp, "_load_items", lambda store: items[:20])
            await action()
            monkeypatch.setattr(kmp, "_load_items", lambda store: items)
        then()
        run = asyncio.ensure_future(action())
        wakes: list[tuple[float, float, str]] = []
        with watch(threading.get_ident()) as calls:
            while not run.done():
                mark = calls.mark()
                woke, cpu, process = time.monotonic(), time.thread_time(), time.process_time()
                await asyncio.sleep(0.001)
                wall = time.monotonic() - woke - 0.001
                cpu = time.thread_time() - cpu
                beside = max(0.0, time.process_time() - process - cpu)
                made = calls.since(mark)
                said = f"{wall:.3f}s wall, {cpu:.3f}s CPU, {beside:.3f}s beside, calls {made}"
                wakes.append((held(wall, cpu, beside, made), wall, said))
        return await run, wakes

    return asyncio.run(awaited_on_this_loop())


#: The longest a wake of the loop may be held in the action's first run in a process, which loads
#: its modules and reads its config on the loop, all of it the wall time of blocking calls:
#: measured on a Mac at 77 to 180 ms at a load of 18 and up to 432 ms at 40, and the plant at
#: 1.3 s against a bound of 1.0 s. Coarse, so a runner at a load past 100 stays under it; the
#: warm planner row above holds the loop to 100 ms.
_COLD_BOUND = 2.0

#: How long the planted first run blocks the loop: past :data:`_COLD_BOUND`.
_COLD_PLANTED = 2.4

#: The child that runs the action once, cold: a fresh interpreter that has imported only this
#: module, as a worker has when it collects it. With a second argument it plants a blocking load
#: of :data:`_COLD_PLANTED` in the action's first call on the loop (its store's opening). It prints
#: the worst wake, held, and what it held for.
_COLD_CHILD = textwrap.dedent("""
    import json, sys, tempfile, time
    from pathlib import Path
    sys.path.insert(0, sys.argv[1])
    import pytest
    import test_graph_maintenance_lets_the_gateway_answer as row

    def slow_open():
        time.sleep(row._COLD_PLANTED)
        return object()

    monkeypatch = pytest.MonkeyPatch()
    plant = (lambda: monkeypatch.setattr(row.kmp, "_open_store", slow_open)) if sys.argv[2:] else (
        lambda: None
    )
    try:
        result, wakes = row._wakes_while_it_plans(
            Path(tempfile.mkdtemp()), monkeypatch, then=plant, cold=True
        )
    finally:
        monkeypatch.undo()
    print(json.dumps({"ok": bool(result.success), "held": max(wakes)[0], "says": row._said(wakes)}))
    """)


def _cold(*plant: str) -> dict:
    """The action's first run in a fresh child interpreter (:data:`_COLD_CHILD`), as it reports."""
    child = subprocess.run(
        [sys.executable, "-c", _COLD_CHILD, str(Path(__file__).parent), *plant],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert child.returncode == 0, child.stderr[-2000:]
    cold = json.loads(child.stdout.strip().splitlines()[-1])
    assert cold["ok"], cold
    return cold


def _said(wakes: list[tuple[float, float, str]]) -> str:
    worst, longest = max(wakes), max(wakes, key=lambda w: w[1])
    return (
        f"the wake held longest: {worst[0] * 1000:.0f} ms ({worst[2]}); the longest in wall"
        f" time: {longest[1] * 1000:.0f} ms ({longest[2]}); {len(wakes)} wakes"
    )


def test_the_consolidate_action_leaves_the_loop_that_awaits_it_free(tmp_path, monkeypatch):
    """🔴 Before: a workflow or the Knowledge panel awaits the action on the gateway's own loop,
    and it planned right there, so the loop answered nothing until the plan was made (seconds
    here, minutes on a real library). And a planner in a worker thread that never rested held
    each of the loop's wakes for 140 to 200 ms here, and up to a second on 800 items. Now it plans
    in a worker thread and rests, and a wake waits about 12 ms."""
    result, wakes = _wakes_while_it_plans(tmp_path, monkeypatch)
    assert result.success, result.error
    assert max(wakes)[0] < _BOUND, _said(wakes)


def _hold_the_interpreter(seconds: float) -> None:
    """Hold the interpreter's lock for *seconds* of this thread's CPU: ``sum`` over a range runs
    in C and lets no other thread in until it returns, and the caller's switch interval
    (:data:`_HELD_SWITCH`) keeps the loop out between one ``sum`` and the next. It ends when the
    thread has used *seconds*, however slowly a loaded runner gives them."""
    cpu = time.thread_time()
    while time.thread_time() - cpu < seconds:
        sum(range(20_000))


def test_a_planner_that_holds_the_interpreter_holds_the_wake_it_blocks(tmp_path, monkeypatch):
    """🔴 The plant: the planner, in its worker thread, holds the interpreter for
    :data:`_PLANTED` once, as a planner that never rests or a long C call does. The wake it blocks
    is held for about that long, so the bound above still fails on it."""
    real, switch, planted = consolidation.Pace.__call__, sys.getswitchinterval(), []

    def plant_once(pace) -> None:
        if not planted and not consolidation._runs_a_loop():
            planted.append(True)
            sys.setswitchinterval(_HELD_SWITCH)
            try:
                _hold_the_interpreter(_PLANTED)
            finally:
                sys.setswitchinterval(switch)
        real(pace)

    try:
        result, wakes = _wakes_while_it_plans(
            tmp_path,
            monkeypatch,
            then=lambda: monkeypatch.setattr(consolidation.Pace, "__call__", plant_once),
        )
    finally:
        sys.setswitchinterval(switch)
    assert result.success, result.error
    assert planted, "the planner never called its pace"
    assert max(wakes)[0] >= max(_CAUGHT, _BOUND), _said(wakes)


def test_a_pace_rests_once_a_slice_is_worked_and_never_on_a_loop():
    now, slept = [0.0], []
    pace = consolidation.Pace(clock=lambda: now[0], sleep=slept.append)
    pace()
    assert slept == [], "no rest before a slice is worked"
    now[0] += consolidation.WORK_SLICE_SECS
    pace()
    assert slept == [consolidation.REST_SECS]
    pace()
    assert slept == [consolidation.REST_SECS], "the next slice starts after the rest"

    async def on_a_loop() -> None:
        now[0] += 1.0
        pace()

    asyncio.run(on_a_loop())
    assert slept == [consolidation.REST_SECS], "the thread of a loop is never put to sleep"
    assert pace.rests == 1


def test_the_planner_rests_before_each_comparison_and_each_step():
    calls = [0]

    def rest() -> None:
        calls[0] += 1

    items = [Item(id=f"k{i}", content=f"subject{i} word{i} other{i}") for i in range(20)]
    plan_consolidation(items, min_size=2, rest=rest)
    pairs = len(items) * (len(items) - 1) // 2
    # Each pair once in the dedup and once in the floor, and each item's one step twice.
    assert calls[0] == 2 * pairs + 2 * len(items), calls
    calls[0] = 0
    consolidation.tokens_of("word " * consolidation.TOKEN_STEP_CHARS, rest=rest)
    assert calls[0] == 5, "a rest before each of the text's five steps"


@pytest.fixture
def one_pass(monkeypatch):
    """The registry holding one pass of the test's own, restored after."""
    saved = dict(maintenance._PASSES)
    maintenance.clear_passes()
    monkeypatch.setattr(maintenance, "load_state", lambda: {"dirty_ts": 1.0})
    monkeypatch.setattr(maintenance, "clear_up_to", lambda _snapshot: None)
    yield
    maintenance._PASSES.clear()
    maintenance._PASSES.update(saved)


def test_each_pass_is_timed_and_the_running_one_is_named(one_pass):
    seen: list[maintenance.Running | None] = []

    def slow(*, batch_size: int = 0) -> int:
        seen.append(maintenance.running())
        time.sleep(0.05)
        return 0

    maintenance.register_pass("knowledge_consolidation", slow, batched=False)
    result = maintenance.execute()
    (now,) = seen
    assert now is not None and now.step == "knowledge_consolidation", now
    assert maintenance.running() is None, "nothing runs once the run is over"
    assert result.per_pass_secs["knowledge_consolidation"] >= 0.05, result.per_pass_secs


def test_the_running_list_names_the_pass_while_it_runs(one_pass):
    """What the owner sees while the gateway is slow to answer: the library's upkeep, by pass,
    where every other piece of live work is listed (`GET /api/running`)."""
    from personalclaw import running_now

    rows: list[list[dict]] = []

    def watched(*, batch_size: int = 0) -> int:
        live, _ended = running_now.read(
            running_now.Snapshot(rows=[], waits={}, helpers=[], said={}, tail=[], chats={})
        )
        rows.append([r for r in live if r["kind"] == "maintenance"])
        return 0

    maintenance.register_pass("knowledge_consolidation", watched, batched=False)
    maintenance.execute()
    ((row,),) = rows
    assert (row["work"], row["kind"], row["name"]) == (
        "maintenance:knowledge",
        "maintenance",
        "Tidying the knowledge library",
    ), row
    assert row["line"] == "Grouping items that say the same thing" and row["route"] == "#/knowledge"
    assert row["started_at"], row
    assert running_now._maintenance() == [], "nothing is listed once the run is over"


def test_a_slow_run_names_its_passes_in_the_log(monkeypatch, caplog):
    """What names the pass when the gateway was slow, without a native stack sample."""
    import logging

    from personalclaw.durability import service

    slow = maintenance.MaintenanceResult(
        ran=True,
        per_pass={"knowledge_consolidation": 0, "similarity_edges": 3},
        per_pass_secs={"knowledge_consolidation": 41.2, "similarity_edges": 0.4},
    )
    monkeypatch.setattr(maintenance, "run_maintenance", lambda: slow)
    with caplog.at_level(logging.INFO, logger=service.logger.name):
        service._tick_graph_maintenance()
    said = [r.getMessage() for r in caplog.records if "took" in r.getMessage()]
    assert said == [
        "graph maintenance took 41.6 s: knowledge_consolidation 41.2 s, similarity_edges 0.4 s"
    ], said


def test_the_actions_first_run_in_a_process_holds_the_loop_within_its_bound():
    """What this guards: the action's own first-run imports and config read on the loop, not the
    planner. The row above times the action after one untimed run, so that first run in a process
    is pinned here instead, in a fresh interpreter, against its own bound (:data:`_COLD_BOUND`)."""
    cold = _cold()
    assert cold["held"] < _COLD_BOUND, cold["says"]


def test_a_first_run_that_blocks_the_loop_fails_the_cold_bound():
    """🔴 The plant: a blocking load of :data:`_COLD_PLANTED` in the action's first call on the
    loop. The wake it blocks is held past :data:`_COLD_BOUND`, so the row above fails on it."""
    cold = _cold("plant")
    assert cold["held"] >= _COLD_BOUND, cold["says"]
