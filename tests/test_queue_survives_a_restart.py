"""Messages queued behind a turn survive a restart, and wait for Send now (#4013).

A chat's queue is kept in its record (``chat_record.WAITING``) on every change to it, with every key
each item carries, and what is removed unsent (a cancel, a soft Stop, the eviction of the oldest
notice) is kept as withdrawn, so a repeat of it after a restart runs nothing. A chat that comes back
rebuilds its queue from its record: each message waits, marked as one that waited through a
restart, and nothing sends it on its own; Send now runs it, through the same drain a turn's end
uses (``chat_drain.run_next_queued``), and Remove withdraws it.

Driven through the real chat handler, the real turn engine and a real native runtime answered by a
scripted model (``chat_send_world``); a restart is a second gateway over the same home, after the
first stopped with its turn's end running nothing (``DashboardState.stopping_for``).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from chat_send_world import World, new_id, rows_of, turn_starts

from personalclaw import chat_record
from personalclaw.dashboard import chat_queue
from personalclaw.dashboard.chat_persistence import save_session_to_history
from personalclaw.dashboard.chat_queue import NOTICE, NOTICE_CAP, RESTORED
from personalclaw.dashboard.chat_utils import persisted_history_key, room_for_a_notice
from personalclaw.restart_request import RESTARTING

pytestmark = pytest.mark.deep


ASKED = "Write the loader for the garden config."
LATER = "Now add a test for it."
AND = "And a README."


async def _over(world: World, key: str) -> None:
    """Until *key*'s turn has ended (a queue that waits through a restart is never empty)."""
    session = world.state._sessions[key]
    for _ in range(1500):
        if session.task is None or session.task.done():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"the turn never ended: {session.messages}")


async def _stopped_with(tmp_path, *later: str) -> tuple[str, list[dict], list[dict]]:
    """A gateway whose chat queued *later* behind a running turn, and then stopped: the chat's
    key, each queued send's receipt, and the queue as it stood when the gateway stopped."""
    before = World(tmp_path, "I'll indent it with four spaces.", hold=True)
    async with before.client() as client:
        asked = await before.send(client, ASKED, client_message_id=new_id())
        key = asked["session"]
        await asyncio.wait_for(before.model.answering.wait(), timeout=10)
        receipts = [
            await before.send(
                client, words, session=key, queue_mode="followup", client_message_id=new_id()
            )
            for words in later
        ]
        queued = [dict(item) for item in before.state._sessions[key]._queue]
        before.state.stopping_for = RESTARTING  # the gateway stops: nothing runs after the turn
        before.model.go_on.set()
        await _over(before, key)
        save_session_to_history(before.state, before.state._sessions[key], final=True)
    return key, receipts, queued


def _transcript(world: World, key: str):
    return world.log._path(persisted_history_key(world.log, key))


async def _send_now(client, key: str, queue_id: str) -> tuple[int, dict]:
    resp = await client.post(f"/api/chat/sessions/{key}/interrupt", json={"queue_id": queue_id})
    return resp.status, await resp.json()


# ── the queue survives a restart, and waits ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_queue_survives_a_restart(tmp_path):
    key, receipts, queued = await _stopped_with(tmp_path, LATER, AND)

    after = World(tmp_path)
    assert key not in after.state._sessions
    session = after.state.get_or_create_session(key)

    assert [{k: v for k, v in item.items() if k != RESTORED} for item in session._queue] == queued
    assert [item[RESTORED] for item in session._queue] == [True, True]
    assert [item["message_id"] for item in session._queue] == [r["message_id"] for r in receipts]
    assert after.model.requests == [], "nothing a restart rebuilt is sent on its own"


def test_every_key_a_queued_item_carries_is_kept(tmp_path):
    """A message's paste, its own words, its files, who asked for it, its receipt, a steer whose
    row is already written, an automation's notice and a retry: each comes back as it was."""
    world = World(tmp_path)
    session = world.state.get_or_create_session("garden")
    session.append("user", ASKED, "msg msg-u")
    save_session_to_history(world.state, session)
    session.queue_append(
        LATER,
        channel="team-chat",
        files=["/tmp/beds.png"],
        own_words="Now add a test",
        asked_for_by={"kind": "helper", "name": "planner"},
        pastes=[{"seq": 1, "text": "def load(): ...", "lines": 1}],
        attended=True,
        receipt={"accepted_at": "2026-11-25T08:00:00+00:00", "body_digest": "d" * 64},
        knowledge=["k_beds"],
        artifacts=["plan"],
    )
    session.queue_append("refused steer", on_record=True)
    session.queue_append("nightly backup finished", notice="Nightly backup")
    session.queue_retry(ASKED, regenerate_hint="shorter", attended=True, steered=["a steer"])
    queued = [dict(item) for item in session._queue]

    after = World(tmp_path).state.get_or_create_session("garden")

    assert [{k: v for k, v in item.items() if k != RESTORED} for item in after._queue] == queued


@pytest.mark.asyncio
async def test_send_now_starts_a_waiting_item_in_an_idle_chat(tmp_path):
    """🔴 Red before: a restart lost the queue, and Send now in an idle chat answered "not
    running" and ran nothing."""
    key, receipts, _queued = await _stopped_with(tmp_path, LATER, AND)
    after = World(tmp_path, "A test, then.")
    session = after.state.get_or_create_session(key)
    waiting = session._queue[1]["id"]  # the second: Send now runs the one it names, alone

    async with after.client() as client:
        status, answer = await _send_now(client, key, waiting)
        await _over(after, key)

    assert (status, answer) == (200, {"ok": True, "started": True})
    (row,) = rows_of(session.messages, AND)
    assert row["meta"]["message_id"] == receipts[1]["message_id"]
    assert row["meta"]["receipt"]["accepted_at"] == receipts[1]["accepted_at"]
    assert [item["content"] for item in session._queue] == [LATER], "the other still waits"
    assert len(after.model.requests) == 1


@pytest.mark.asyncio
async def test_a_turns_end_leaves_a_message_that_waited_through_a_restart_waiting(tmp_path):
    key, _receipts, _queued = await _stopped_with(tmp_path, LATER)
    after = World(tmp_path, "Here it is.")
    async with after.client() as client:
        await after.send(client, "What did we decide?", session=key, client_message_id=new_id())
        await _over(after, key)
    session = after.state._sessions[key]

    assert [item["content"] for item in session._queue] == [LATER]
    assert rows_of(session.messages, LATER) == []
    assert len(after.model.requests) == 1
    # And the turn ended as an idle chat's does: nothing tried to run after it.
    assert [frame["outcome"] for frame in after.frames_of("chat_done")] == ["complete"]


@pytest.mark.asyncio
async def test_a_turns_end_runs_what_was_queued_since_and_leaves_the_rest_waiting(tmp_path):
    """Behind a turn started after the restart, one more message is queued: that turn's end runs
    it, and the message that waited through the restart still waits, though it is first in line."""
    key, _receipts, _queued = await _stopped_with(tmp_path, LATER)
    after = World(tmp_path, "Here it is.", "And here.", hold=True)
    async with after.client() as client:
        await after.send(client, "What did we decide?", session=key, client_message_id=new_id())
        await asyncio.wait_for(after.model.answering.wait(), timeout=10)
        await after.send(
            client, AND, session=key, queue_mode="followup", client_message_id=new_id()
        )
        after.model.go_on.set()
        session = after.state._sessions[key]
        for _ in range(1500):
            if rows_of(session.messages, AND) and (session.task is None or session.task.done()):
                break
            await asyncio.sleep(0.01)

    assert len(rows_of(session.messages, AND)) == 1, "what was queued since ran"
    assert [item["content"] for item in session._queue] == [LATER]
    assert rows_of(session.messages, LATER) == []


# ── what is removed unsent is withdrawn: a repeat of it runs nothing ───────────────────────


@pytest.mark.asyncio
async def test_a_withdrawn_message_sent_again_runs_nothing(tmp_path):
    key, receipts, _queued = await _stopped_with(tmp_path, LATER)
    after = World(tmp_path, "Unused.")
    session = after.state.get_or_create_session(key)
    async with after.client() as client:
        resp = await client.delete(f"/api/chat/sessions/{key}/queue/{session._queue[0]['id']}")
        assert resp.status == 200, await resp.text()

    again_world = World(tmp_path, "Unused.")
    async with again_world.client() as client:
        again = await again_world.send(
            client,
            LATER,
            session=key,
            queue_mode="followup",
            client_message_id=receipts[0]["message_id"],
        )
        await _over(again_world, key)

    assert again["duplicate"] is True and again["message_id"] == receipts[0]["message_id"]
    assert again_world.model.requests == []
    assert rows_of(again_world.file_rows(key), LATER) == []


@pytest.mark.asyncio
async def test_a_soft_stop_withdraws_the_queue(tmp_path):
    world = World(tmp_path, "I'll indent it.", hold=True)
    async with world.client() as client:
        asked = await world.send(client, ASKED, client_message_id=new_id())
        key = asked["session"]
        await asyncio.wait_for(world.model.answering.wait(), timeout=10)
        later = await world.send(
            client, LATER, session=key, queue_mode="followup", client_message_id=new_id()
        )
        resp = await client.post(f"/api/chat/sessions/{key}/stop")
        assert resp.status == 200, await resp.text()
        await _over(world, key)

    after = World(tmp_path, "Unused.")
    async with after.client() as client:
        again = await after.send(
            client,
            LATER,
            session=key,
            queue_mode="followup",
            client_message_id=later["message_id"],
        )
        await _over(after, key)

    assert again["duplicate"] is True
    assert after.model.requests == []
    assert after.state._sessions[key]._queue == []


def test_an_evicted_item_is_withdrawn(tmp_path):
    world = World(tmp_path)
    session = world.state.get_or_create_session("garden")
    session.append("user", ASKED, "msg msg-u")
    save_session_to_history(world.state, session)
    for n in range(NOTICE_CAP):
        session.queue_append(f"backup {n} finished", notice="Nightly backup")
    oldest = session._queue[0]["message_id"]

    assert room_for_a_notice(world.state, session)

    after = World(tmp_path).state.get_or_create_session("garden")
    assert [item["message_id"] for item in chat_queue.withdrawn(after)] == [oldest]
    assert oldest not in [item["message_id"] for item in after._queue]
    assert len([item for item in after._queue if item.get(NOTICE)]) == NOTICE_CAP - 1


def test_a_record_keeps_the_newest_withdrawn_messages(tmp_path):
    world = World(tmp_path)
    session = world.state.get_or_create_session("garden")
    session.append("user", ASKED, "msg msg-u")
    save_session_to_history(world.state, session)
    for n in range(chat_record.WITHDRAWN_KEPT + 3):
        session.queue_remove_by_id(session.queue_append(f"message {n}"))
    kept = chat_queue.withdrawn(World(tmp_path).state.get_or_create_session("garden"))

    assert len(kept) == chat_record.WITHDRAWN_KEPT
    assert kept == chat_queue.withdrawn(session)


# ── the queue is the record's, never the transcript's ──────────────────────────────────────


def test_a_queue_change_writes_only_the_record(tmp_path):
    world = World(tmp_path)
    session = world.state.get_or_create_session("garden")
    session.append("user", ASKED, "msg msg-u")
    save_session_to_history(world.state, session)
    transcript = _transcript(world, "garden")
    before = transcript.read_bytes(), transcript.stat().st_mtime_ns

    qid = session.queue_append(LATER)
    session.queue_promote(qid)
    session.queue_remove_by_id(qid)
    session.queue_append(AND)

    assert (transcript.read_bytes(), transcript.stat().st_mtime_ns) == before
    # Nor does a clean stop write the line again for it: a queue is no change to the line.
    assert chat_record.sync_lines(transcript.parent) == 0
    assert (transcript.read_bytes(), transcript.stat().st_mtime_ns) == before
    # And a save that rewrites the transcript leaves it out of the line: v0.3.6 reads the line.
    session.append("assistant", "Here it is.", "msg msg-a")
    save_session_to_history(world.state, session)
    first = json.loads(transcript.read_text(encoding="utf-8").splitlines()[0])
    assert not set(first) & chat_record.WAITING, first
    record = chat_record.read(transcript)
    assert [item["content"] for item in record["queue"]] == [AND]
    assert record["withdrawn"][0]["message_id"]


def test_a_new_chats_queue_is_kept_once_its_transcript_is_written(tmp_path):
    """A message queued behind a new chat's first turn, before its transcript was first saved."""
    world = World(tmp_path)
    session = world.state.get_or_create_session("garden")
    session.append("user", ASKED, "msg msg-u")
    session.queue_append(LATER)
    assert not _transcript(world, "garden").exists()

    save_session_to_history(world.state, session)

    after = World(tmp_path).state.get_or_create_session("garden")
    assert [item["content"] for item in after._queue] == [LATER]


def test_a_chat_with_no_kept_queue_comes_back_with_none(tmp_path):
    world = World(tmp_path)
    session = world.state.get_or_create_session("garden")
    session.append("user", ASKED, "msg msg-u")
    save_session_to_history(world.state, session)

    after = World(tmp_path).state.get_or_create_session("garden")
    assert after._queue == [] and chat_queue.withdrawn(after) == []
    assert turn_starts(after.messages) == turn_starts(session.messages)
