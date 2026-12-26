"""A turn is read by the id of the message that started it: queued, running or settled.

``GET /api/chat/sessions/{session}/turns/{message_id}`` answers shared contracts §3.9's turn
document, ``{session, message_id, state, outcome, reply, attempts, usage, error, run_state}``: a
message still in the queue is ``queued``; the running turn is ``running``, with its run state; a
turn that ended is ``settled``, with how it ended and its shown answer. A steer's id, and a merged
message's, answer the turn it ran in. The turn's start row records how it ended (``meta.turn``), so
a gateway that restarted reads it from the chat's file.

Driven through the real handlers, the real turn engine, the real session manager and a real native
runtime answered by a scripted model (``chat_send_world``).
"""

from __future__ import annotations

import asyncio

import pytest
from chat_send_world import Model, World, configure, new_id, rows_of

ASKED = "Write the loader for the garden config."
LATER = "Then add a test for it."


async def _turn(client, key: str, message_id: str) -> tuple[int, dict]:
    resp = await client.get(f"/api/chat/sessions/{key}/turns/{message_id}")
    return resp.status, await resp.json()


class _Failing(Model):
    """A model whose every answer fails before its first word."""

    async def complete(self, messages, *, tools=None, model=None, reasoning_effort=""):
        self.requests.append([dict(m) for m in messages])
        raise RuntimeError("the model's endpoint answered 500")
        yield  # pragma: no cover - makes this an async generator


@pytest.mark.asyncio
async def test_the_turn_document_answers_each_state(tmp_path):
    world = World(tmp_path, "The loader, first part.", "And the test.", hold=True)
    async with world.client() as client:
        asked = await world.send(client, ASKED, client_message_id=new_id())
        key = asked["session"]
        await asyncio.wait_for(world.model.answering.wait(), timeout=10)
        later = await world.send(
            client, LATER, session=key, queue_mode="followup", client_message_id=new_id()
        )

        status, running = await _turn(client, key, asked["message_id"])
        assert status == 200, running
        assert running["state"] == "running" and running["outcome"] is None
        assert running["run_state"]["turn"]["message_id"] == asked["message_id"]
        status, queued = await _turn(client, key, later["message_id"])
        assert status == 200, queued
        assert queued["state"] == "queued" and queued["run_state"] is None
        assert queued["reply"] is None and queued["attempts"] == 0

        world.model.go_on.set()
        await world.settled(key)
        status, first = await _turn(client, key, asked["message_id"])
        _, second = await _turn(client, key, later["message_id"])

    assert status == 200, first
    assert first["session"] == key and first["message_id"] == asked["message_id"]
    assert first["state"] == "settled" and first["outcome"] == "complete"
    assert first["run_state"] is None and first["error"] is None and first["attempts"] == 1
    assert [p["text"] for p in first["reply"]["parts"] if p["kind"] == "text"] == [
        "The loader, first part."
    ]
    assert second["state"] == "settled" and second["outcome"] == "complete"
    assert second["message_id"] == later["message_id"]


@pytest.mark.asyncio
async def test_a_stopped_turn_and_a_failed_one_say_how_they_ended(tmp_path):
    world = World(tmp_path, "Half an answer", hold=True)
    async with world.client() as client:
        asked = await world.send(client, ASKED, client_message_id=new_id())
        key = asked["session"]
        await asyncio.wait_for(world.model.answering.wait(), timeout=10)
        stop = await client.post(
            f"/api/chat/sessions/{key}/stop", json={"message_id": asked["message_id"]}
        )
        assert stop.status == 200, await stop.text()
        session = await world.settled(key)
        _, stopped = await _turn(client, key, asked["message_id"])

    assert stopped["state"] == "settled" and stopped["outcome"] == "stopped", stopped
    (row,) = rows_of(session.messages, ASKED)
    assert row["meta"]["turn"]["outcome"] == "stopped"
    assert row["meta"]["turn"]["settled_at"]

    failing = World(tmp_path / "other")
    failing.model = _Failing()
    async with failing.client() as client:
        sent = await failing.send(client, ASKED, client_message_id=new_id())
        await failing.settled(sent["session"])
        _, failed = await _turn(client, sent["session"], sent["message_id"])

    assert failed["state"] == "settled" and failed["outcome"] == "error", failed
    assert failed["error"]["code"] == "turn_failed"


@pytest.mark.asyncio
async def test_a_steers_id_answers_the_turn_it_joined(tmp_path):
    world = World(tmp_path, "The loader.", "With every case.", hold=True)
    async with world.client() as client:
        asked = await world.send(client, ASKED, client_message_id=new_id())
        key = asked["session"]
        await asyncio.wait_for(world.model.answering.wait(), timeout=10)
        steer = await world.send(
            client,
            "Also check the empty file.",
            session=key,
            queue_mode="steer",
            expected_message_id=asked["message_id"],
            client_message_id=new_id(),
        )
        assert steer["disposition"] == "steered", steer
        status, joined = await _turn(client, key, steer["message_id"])
        world.model.go_on.set()
        await world.settled(key)

    assert status == 200, joined
    assert joined["message_id"] == asked["message_id"] and joined["state"] == "running"


@pytest.mark.asyncio
async def test_a_merged_messages_id_answers_the_turn_it_ran_in(tmp_path):
    configure({"dashboard": {"merge_queued_messages": True}})
    world = World(tmp_path, "The loader.", "Both done.", hold=True)
    async with world.client() as client:
        asked = await world.send(client, ASKED, client_message_id=new_id())
        key = asked["session"]
        await asyncio.wait_for(world.model.answering.wait(), timeout=10)
        one = await world.send(
            client, LATER, session=key, queue_mode="followup", client_message_id=new_id()
        )
        two = await world.send(
            client,
            "And document it.",
            session=key,
            queue_mode="followup",
            client_message_id=new_id(),
        )
        world.model.go_on.set()
        await world.settled(key)
        _, by_one = await _turn(client, key, one["message_id"])
        _, by_two = await _turn(client, key, two["message_id"])

    assert by_one["state"] == "settled" and by_one["outcome"] == "complete", by_one
    assert by_one["message_id"] == by_two["message_id"]
    assert by_one["message_id"] not in (one["message_id"], two["message_id"])
    assert [p["text"] for p in by_one["reply"]["parts"] if p["kind"] == "text"] == ["Both done."]


@pytest.mark.asyncio
async def test_a_settled_turn_reads_the_same_after_a_restart(tmp_path):
    world = World(tmp_path, "The loader.")
    async with world.client() as client:
        asked = await world.send(client, ASKED, client_message_id=new_id())
        key = asked["session"]
        await world.settled(key)
        _, before = await _turn(client, key, asked["message_id"])

    restarted = World(tmp_path)
    async with restarted.client() as client:
        status, after = await _turn(client, key, asked["message_id"])

    assert status == 200, after
    assert after == before and after["outcome"] == "complete"


def _killed_notices(rows: list[dict]) -> list[dict]:
    from personalclaw.turn_row_words import KILLED, TURN_INTERRUPTED_NOTICES

    return [r for r in rows if r.get("content") == TURN_INTERRUPTED_NOTICES[KILLED]]


@pytest.mark.asyncio
async def test_a_turn_its_gateway_was_killed_under_is_interrupted_and_the_chat_says_so(tmp_path):
    """A gateway that is killed writes nothing as it goes: its chat's file holds what the 5 s flush
    wrote last, the question with its turn started and not ended. The chat used to come back as the
    question alone, and the turn's document called it ``complete``. The line that says it is for
    the owner alone: the model, the chat search and the memory do not read it. An approval the turn
    was waiting on is closed with it: nothing is left to answer, so no answer can go astray.

    Closest test: ``test_a_settled_turn_reads_the_same_after_a_restart``, whose turn had ended, and
    been saved, when its gateway went."""
    from personalclaw import chat_text
    from personalclaw.dashboard.chat_utils import persisted_history_key
    from personalclaw.history import model_view
    from personalclaw.own_words import her_turns

    killed = World(tmp_path, "The loader, first part.", hold=True)
    async with killed.client() as client:
        asked = await killed.send(client, ASKED, client_message_id=new_id())
        key, message_id = asked["session"], asked["message_id"]
        await asyncio.wait_for(killed.model.answering.wait(), timeout=10)
        killed.state._sessions[key].append(
            "permission", "Run command", '{"request_id": "r1"}', broadcast=False
        )
        killed.state._flush_dirty_sessions()

        restarted = World(tmp_path)
        async with restarted.client() as after:
            status, document = await _turn(after, key, message_id)
        restarted.state._flush_dirty_sessions()
        rows = restarted.file_rows(key)
        found_by = chat_text.text_of(restarted.log._path(persisted_history_key(restarted.log, key)))

        later = World(tmp_path)
        async with later.client() as after:
            _, reread = await _turn(after, key, message_id)
        said_later = _killed_notices(later.state._sessions[key].messages)

        killed.model.go_on.set()
        await killed.settled(key)

    assert status == 200, document
    assert document["state"] == "settled" and document["outcome"] == "interrupted", document
    assert rows[0]["content"] == ASKED
    assert rows[-1]["role"] == "error", "Retry is offered on the error a turn ends in"
    assert _killed_notices(rows) == [rows[-1]]
    assert reread["outcome"] == "interrupted"
    assert len(said_later) == 1, "said once, however often the gateway starts"
    assert not [r for r in rows if r["role"] == "permission"], "an ask nobody waits on stays open"
    assert found_by == ASKED
    assert [r["content"] for r in her_turns(rows)] == [ASKED]
    assert [r["content"] for r in model_view(rows, None)] == [ASKED]


_AT = "2026-12-01T10:00:00+00:00"
_RUNS = {"started_at": _AT, "chat": "the-chat"}


@pytest.mark.parametrize(
    ("turn", "wrote"),
    [
        (None, []),
        ({"outcome": "complete", "settled_at": _AT}, []),
        ({"started_at": _AT, "chat": "the-chat-it-was-copied-from"}, []),
        (_RUNS, [("tool", "read_file"), ("assistant", "The loader is in place.")]),
        (_RUNS, [("system", '{"kind": "stop_event", "state": "stopped"}')]),
    ],
    ids=[
        "a row that never said",
        "a turn that ended",
        "a copy of another chat's row",
        "an answer whose ending was not saved yet",
        "a Stop whose ending was not saved yet",
    ],
)
def test_a_chat_with_no_turn_cut_short_says_nothing_when_it_comes_back(tmp_path, turn, wrote):
    """Closest test:
    ``test_a_turn_its_gateway_was_killed_under_is_interrupted_and_the_chat_says_so``, the one chat
    that has the line to say."""
    from personalclaw.dashboard import chat_phase

    session = World(tmp_path).state.get_or_create_session("the-chat")
    session.append("user", ASKED, meta={"message_id": new_id(), **({"turn": turn} if turn else {})})
    for role, content in wrote:
        session.append(role, content)

    chat_phase.say_if_cut(session)

    assert [r["role"] for r in session.messages] == ["user", *(role for role, _ in wrote)]


@pytest.mark.asyncio
async def test_a_turn_whose_runner_never_said_how_it_ended_is_recorded_as_it_was_said(tmp_path):
    """Its last frame says it stopped, so its row does too: left as started, the next start would
    take it for one its gateway was killed under.

    Closest test: ``test_every_way_a_turn_ends_sends_the_final_phase.py``, which holds the frame and
    never looks at the row."""
    from personalclaw.dashboard import chat_phase

    state = World(tmp_path).state
    session = state.get_or_create_session("the-chat")
    message_id = new_id()
    session.append("user", ASKED, meta={"message_id": message_id})

    chat_phase.begin(state, session, message_id)
    assert chat_phase.last_start(session)[1].get("started_at")
    chat_phase.end(state, session)

    assert chat_phase.last_start(session)[1].get("outcome") == "stopped"


@pytest.mark.asyncio
async def test_an_unknown_message_id_is_not_found(tmp_path):
    world = World(tmp_path, "The loader.")
    async with world.client() as client:
        key = (await world.send(client, ASKED))["session"]
        await world.settled(key)
        status, answer = await _turn(client, key, new_id())
        missing_status, missing = await _turn(client, "no-such-chat", new_id())

    assert status == 404 and answer["error"]["code"] == "turn_not_found", answer
    assert missing_status == 404 and missing["error"]["code"] == "session_not_found", missing


@pytest.mark.asyncio
async def test_a_malformed_id_is_refused(tmp_path):
    world = World(tmp_path, "The loader.")
    async with world.client() as client:
        key = (await world.send(client, ASKED))["session"]
        await world.settled(key)
        status, answer = await _turn(client, key, "msg_1")

    assert status == 400 and answer["error"]["code"] == "invalid_message_id", answer


def test_a_long_result_is_cut_in_the_document():
    """Each result the reply carries is its first 8,000 characters."""
    from personalclaw.dashboard import chat_turns

    long = "x" * 9_000
    reply = {"parts": [{"kind": "tool", "result": {"text": long, "truncated": False}}]}
    cut = chat_turns.cut_results(reply)

    result = cut["parts"][0]["result"]
    assert len(result["text"]) == chat_turns.RESULT_CHARS == 8_000
    assert result["truncated"] is True and result["original_length"] == 9_000
    assert len(reply["parts"][0]["result"]["text"]) == 9_000, "the reply read is left whole"


def test_a_turns_end_skips_a_row_it_cannot_read():
    """A chat's rows are mappings, but a turn's end never fails over one that is not: it writes how
    the turn ended on the row the id names, and its document reads it back past the other."""
    from types import SimpleNamespace

    from personalclaw.dashboard import chat_phase, chat_turns

    mid = new_id()
    started = {"role": "user", "content": ASKED, "meta": {"message_id": mid}}
    session = SimpleNamespace(messages=[started, ("assistant", "a row of another shape", "x")])

    chat_phase._record_ending(session, mid, "completed")

    assert started["meta"]["turn"]["outcome"] == "completed"
    assert chat_turns._recorded_outcome(session, mid) == "completed"


@pytest.mark.asyncio
async def test_a_name_that_would_leave_the_sessions_folder_is_no_chat_and_reads_nothing(
    tmp_path, monkeypatch
):
    """The route holds a chat's name to the folder the chats are kept in before it reads anything:
    a name that would leave it is no chat, 404 ``session_not_found``, and nothing is read for it."""
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard import chat_persistence
    from personalclaw.dashboard.chat_turns import api_chat_turn

    world = World(tmp_path, "The loader.")
    (tmp_path / "outside.jsonl").write_text('{"_type": "metadata", "title": "Not a chat"}\n')
    read: list[str] = []
    real = chat_persistence._rehydrate_session_from_history

    def rehydrate(state, name, **kwargs):
        read.append(name)
        return real(state, name, **kwargs)

    monkeypatch.setattr(chat_persistence, "_rehydrate_session_from_history", rehydrate)
    app = web.Application()
    app["state"] = world.state
    mid = new_id()
    for name in ("..", ".", "../outside", "../history/../outside", "a/b", "./x"):
        request = make_mocked_request(
            "GET",
            f"/api/chat/sessions/x/turns/{mid}",
            match_info={"session": name, "message_id": mid},
            app=app,
        )
        resp = await api_chat_turn(request)
        assert resp.status == 404, name
        assert b'"session_not_found"' in resp.body, name

    assert read == [], "nothing is read for a name outside the folder"
