"""A running turn says its phase again on the gateway's clock, so silence never reads as work.

A model can think for minutes without a word, and a turn whose phase was said once could not be
told from a turn that died without saying so. So while a turn runs, the gateway sends its chat's
``work_phase`` again every fifteen seconds (``chat_phase.RESEND_SECS``) — the same phase, with the
time of its latest step — as a frame that carries data, never a keep-alive comment. A surface
that hears nothing for longer than that knows the turn's state is unconfirmed and reads the chat
again. The timer is one per running turn, and it stops where the turn's last frame is sent.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest
from test_work_phase_classifier import _answer, _call, _result, _World

from personalclaw.dashboard import chat_phase
from personalclaw.hooks import HOOK_EVENT_STOP
from personalclaw.instants import utc_iso
from personalclaw.llm.events import EVENT_THINKING_CHUNK, AgentEvent
from personalclaw.work_phase import WorkPhase

#: Where the test's clock starts: an instant, in seconds.
T0 = 1_800_000_000.0
#: What a turn whose model has gone silent says.
WAITS = "Waiting for the model to answer"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setattr("personalclaw.dashboard.state.config_dir", lambda: tmp_path)


@pytest.mark.asyncio
async def test_a_silent_models_turn_is_said_again_with_its_latest_step(tmp_path, monkeypatch):
    clock = {"now": T0}
    ticks: asyncio.Queue[None] = asyncio.Queue()
    asked: list[float] = []

    async def sleep(secs: float) -> None:
        asked.append(secs)
        await ticks.get()
        clock["now"] += secs

    monkeypatch.setattr(chat_phase, "_now", lambda: clock["now"])
    monkeypatch.setattr(chat_phase, "_sleep", sleep)
    gate = asyncio.Event()

    async def stream() -> AsyncIterator[AgentEvent]:
        yield AgentEvent(kind=EVENT_THINKING_CHUNK, text="Let me think")
        await gate.wait()  # forty seconds without a word
        for event in _answer():
            yield event

    w = _World(tmp_path, stream)
    task = w.start()
    for _ in range(500):
        if w.count("chat_thinking"):
            break
        await asyncio.sleep(0.01)
    said = len(w.phases())

    for _tick in range(2):
        ticks.put_nowait(None)
        for _ in range(500):
            if len(w.phases()) > said:
                break
            await asyncio.sleep(0.01)
        said = len(w.phases())
    clock["now"] += 10  # forty seconds since the step, two re-sends in

    again = w.phases()[-2:]
    assert [f["phase"] for f in again] == ["thinking", "thinking"]
    assert [f["line"] for f in again] == ["Thinking", WAITS], "said once it is silent for 30 s"
    assert {f["last_step_at"] for f in again} == {utc_iso(T0)}
    assert again[0]["seq"] < again[1]["seq"]
    assert again[0]["turn"] == again[1]["turn"] is not None
    assert asked[:2] == [chat_phase.RESEND_SECS, chat_phase.RESEND_SECS] == [15.0, 15.0]

    gate.set()
    await asyncio.wait_for(task, timeout=10)
    assert w.phases()[-1]["turn"] is None
    # The timer stopped with the turn: another tick says nothing more.
    ended = len(w.phases())
    ticks.put_nowait(None)
    await asyncio.sleep(0.05)
    assert len(w.phases()) == ended
    assert "heartbeat" not in {kind for kind, _ in w.frames}


def _clocked(monkeypatch) -> dict[str, float]:
    """The gateway's clock, standing at :data:`T0` until the test moves it, with no tick of its own:
    the test asks for one (:func:`_tick`)."""
    clock = {"now": T0}
    monkeypatch.setattr(chat_phase, "_now", lambda: clock["now"])
    monkeypatch.setattr(chat_phase, "_sleep", lambda _secs: asyncio.Event().wait())
    return clock


def _tick(w: _World) -> dict:
    """The frame a tick of the gateway's clock sends for the chat's running turn."""
    run = w.session._run
    said = len(w.phases())
    went_quiet = chat_phase._went_quiet(w.state, w.session, run, run.turn)
    chat_phase._send(w.state, w.session, run, again=not went_quiet)
    (frame,) = w.phases()[said:]
    return frame


def _says(frame: dict) -> tuple[str, str]:
    return frame["phase"], frame["line"]


@pytest.mark.asyncio
async def test_a_silent_model_is_waited_for_and_never_said_to_be_writing(tmp_path, monkeypatch):
    """A model that began its answer and then sent nothing for ten minutes was said to be writing
    all that time. Its line says who the turn waits for, until it sends again, and none of it is a
    message of the chat.

    Closest test: ``test_a_silent_models_turn_is_said_again_with_its_latest_step``, whose model had
    only thought, so its words were never wrong."""
    clock = _clocked(monkeypatch)
    gate = asyncio.Event()

    async def stream() -> AsyncIterator[AgentEvent]:
        first, *rest = _answer(words=2)
        yield first
        await gate.wait()
        for event in rest:
            yield event

    w = _World(tmp_path, stream)
    task = w.start()
    await w.until("streaming")

    clock["now"] = T0 + 29
    assert _says(_tick(w)) == ("streaming", "Writing")
    for seconds in (30, 45, 600):
        clock["now"] = T0 + seconds
        frame = _tick(w)
        assert _says(frame) == ("thinking", WAITS), seconds
        assert frame["last_step_at"] == utc_iso(T0)
        assert chat_phase.served(w.session)["line"] == WAITS, "a page that opens now reads it too"
    assert not any(WAITS in str(row.get("content")) for row in w.session.messages)

    before = len(w.phases())
    gate.set()
    await asyncio.wait_for(task, timeout=10)
    after = [_says(f) for f in w.phases()[before:]]
    assert after[0] == ("streaming", "Writing"), "said at the first word, not at the next tick"
    assert WAITS not in [line for _, line in after]


@pytest.mark.asyncio
async def test_only_a_turn_that_waits_on_its_model_alone_says_so(tmp_path, monkeypatch):
    """A turn not started yet, a tool that takes minutes, an ask the owner has not answered and a
    stop under way are not the model's silence. A model that thinks again without a word is no
    longer waited for, at once.

    Closest test: ``test_a_silent_model_is_waited_for_and_never_said_to_be_writing``, the one state
    in which the line is right."""
    clock = _clocked(monkeypatch)
    w = _World(tmp_path, lambda: _streamed(_answer()))
    chat_phase.begin(w.state, w.session)
    clock["now"] = T0 + 600
    assert _says(_tick(w)) == ("queued", "Waiting to start")
    chat_phase.model_asked(w.state, w.session)
    chat_phase.say(w.state, w.session, WorkPhase.TOOL, "bash")
    clock["now"] = T0 + 640
    assert _tick(w)["line"] == "bash"

    chat_phase.say(w.state, w.session, WorkPhase.THINKING)
    asked = {"id": "a1", "session": w.session.key, "tool": "bash", "ts": T0}
    w.state._pending_approvals["a1"] = asked
    assert _tick(w)["phase"] == "approval"
    del w.state._pending_approvals["a1"]
    assert _tick(w)["line"] == WAITS

    before = len(w.phases())
    chat_phase.touch(w.state, w.session)
    await asyncio.sleep(0)
    assert [_says(f) for f in w.phases()[before:]] == [("thinking", "Thinking")]

    clock["now"] = T0 + 1200
    assert _tick(w)["line"] == WAITS
    w.session._stopping = True
    chat_phase.restate(w.state, w.session)
    assert _says(w.phases()[-1]) == ("thinking", "Thinking")
    chat_phase.end(w.state, w.session)
    assert WAITS not in w.phases()[-1]["line"]


@pytest.mark.asyncio
async def test_a_turn_whose_answer_has_ended_waits_for_no_model(tmp_path, monkeypatch):
    """The turn is not over with its answer: a Stop hook of the owner's can hold it for a while. The
    model has answered by then, so the line would say something untrue.

    Closest test: ``test_only_a_turn_that_waits_on_its_model_alone_says_so``, whose states all come
    before the answer has ended."""
    clock = _clocked(monkeypatch)
    held, gate = asyncio.Event(), asyncio.Event()

    async def fire(event: str, *_args, **_kwargs) -> list:
        if event == HOOK_EVENT_STOP:
            held.set()
            await gate.wait()
        return []

    w = _World(tmp_path, lambda: _streamed(_answer()))
    w.state._hook_store.fire_for_ids = fire
    task = w.start()
    await asyncio.wait_for(held.wait(), timeout=10)

    clock["now"] = T0 + 40
    _tick(w)
    gate.set()
    await asyncio.wait_for(task, timeout=10)
    assert WAITS not in [f["line"] for f in w.phases()]


@pytest.mark.asyncio
async def test_the_wait_counts_from_when_the_model_was_asked(tmp_path, monkeypatch):
    """What a turn does before it asks, its hooks and its context, can take longer than the wait.
    The line used to come at the first tick after the model was asked.

    Closest test: ``test_a_silent_model_is_waited_for_and_never_said_to_be_writing``, whose model is
    asked as the turn begins."""
    clock = _clocked(monkeypatch)
    w = _World(tmp_path, lambda: _streamed(_answer()))
    chat_phase.begin(w.state, w.session)
    clock["now"] = T0 + 40
    chat_phase.model_asked(w.state, w.session)
    for seconds in (41, 69):
        clock["now"] = T0 + seconds
        assert _says(_tick(w)) == ("thinking", "Thinking"), seconds
    clock["now"] = T0 + 70
    assert _says(_tick(w)) == ("thinking", WAITS)
    chat_phase.end(w.state, w.session)


@pytest.mark.asyncio
async def test_a_silent_model_that_is_lost_is_waited_for_no_longer_at_once(tmp_path, monkeypatch):
    """An answer can end without another word from its model: the connection was lost. The line goes
    with the answer, not with the turn's next step.

    Closest test: ``test_a_turn_whose_answer_has_ended_waits_for_no_model``, whose line was never
    shown."""
    clock = _clocked(monkeypatch)
    w = _World(tmp_path, lambda: _streamed(_answer()))
    chat_phase.begin(w.state, w.session)
    chat_phase.model_asked(w.state, w.session)
    clock["now"] = T0 + 30
    assert _says(_tick(w)) == ("thinking", WAITS)
    chat_phase.model_answered(w.state, w.session)
    assert _says(w.phases()[-1]) == ("thinking", "Thinking")
    clock["now"] = T0 + 90
    assert _says(_tick(w)) == ("thinking", "Thinking")
    chat_phase.end(w.state, w.session)


@pytest.mark.asyncio
async def test_a_call_named_with_the_waiting_words_is_a_call(tmp_path):
    """An agent names its own calls. One with these very words was taken for the line, and the turn
    ended in an error at its next event.

    Closest test: ``test_a_turn_that_moves_on_is_said_once_per_change_not_per_tick``, whose turn
    makes no call."""
    w = _World(tmp_path, lambda: _streamed([_call(WAITS, "t1"), _result("t1"), *_answer()]))
    await w.turn()
    assert ("tool", WAITS) in w.said()
    assert w.said()[-1][0] == "done", w.said()


@pytest.mark.asyncio
async def test_a_turn_that_moves_on_is_said_once_per_change_not_per_tick(tmp_path, monkeypatch):
    """The clock only re-says the phase; a change is said when it happens."""
    monkeypatch.setattr(chat_phase, "_sleep", lambda _secs: asyncio.Event().wait())
    w = _World(tmp_path, lambda: _streamed(_answer(words=3)))
    await w.turn()
    assert [f["phase"] for f in w.phases()] == ["queued", "thinking", "streaming", "done"]


async def _streamed(events: list[AgentEvent]) -> AsyncIterator[AgentEvent]:
    for event in events:
        yield event
