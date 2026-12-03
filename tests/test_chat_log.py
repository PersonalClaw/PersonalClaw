"""The one way to read a chat (``chat_log.ChatLog``) reads what each reader read before it.

Over the typed turn's transcript corpus (``tests/fixtures/transcripts``, kept as a chat's file):
the messages are the typed turn of the file's rows; the dialogue is what the model read
(``ConversationLog.history_for_model``, ``recent``), with and without a background summary, so no
summary's digest changes; the search text is what the index read; the record, the list and one
part are what the chat's settings, the chat list and the chat's rows hold. The one shape where the
dialogue differs is pinned on its own: an earlier version of an answer of several rows switched
back in, which the model view read with a row of the newest version
(``tests/test_turn_rows.py``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from personalclaw import chat_record, session_search, turn_rows, turns
from personalclaw.chat_log import ChatListing, ChatLog
from personalclaw.history import TURN_ROLES, ConversationLog, summary_record
from personalclaw.memory_writes import UNREADABLE

pytestmark = pytest.mark.quick


CORPUS = Path(__file__).parent / "fixtures" / "transcripts"
FIXTURES = sorted(p.name for p in CORPUS.glob("*.jsonl"))
DIFFERS = "switched_variant.jsonl"
SAME = [name for name in FIXTURES if name != DIFFERS]
KEY = "dashboard:corpus"


def _text(name: str) -> str:
    from personalclaw.config.loader import config_dir
    from personalclaw.dashboard.chat_runner import TURN_CUT_SHORT_NOTICE, TURN_INTERRUPTED_NOTICES

    text = (CORPUS / name).read_text(encoding="utf-8")
    filled = {
        "@HOME@": str(config_dir()),
        "@INTERRUPTED@": next(iter(TURN_INTERRUPTED_NOTICES.values())),
        "@CUT_SHORT@": TURN_CUT_SHORT_NOTICE,
    }
    for mark, value in filled.items():
        text = text.replace(mark, json.dumps(value)[1:-1])
    return text


@pytest.fixture
def log(tmp_path: Path) -> ConversationLog:
    kept = ConversationLog(base_dir=tmp_path / "sessions")
    kept.init()
    return kept


def _keep(log: ConversationLog, name: str, key: str = KEY) -> ChatLog:
    log._path(key).write_text(_text(name), encoding="utf-8")
    return ChatLog(log)


def _summarize(log: ConversationLog, key: str, *, summarized: int, reduced: int) -> None:
    """A background summary of *key*'s first turns, as background compression writes it."""
    rows = log.read_messages(key)
    stat = os.stat(log._path(key))
    record = summary_record(
        rows,
        (stat.st_mtime_ns, stat.st_size),
        summary="What the chat said first.",
        summarized=summarized,
        reduced=reduced,
        reduced_cap=12,
    )
    log.write_summary(key, record)


@pytest.mark.parametrize("name", FIXTURES)
def test_messages_read_every_role(log: ConversationLog, name: str) -> None:
    chat = _keep(log, name)
    # The rows as every reader read them through the log: each stamp read as the instant it was.
    messages = chat.messages(KEY)
    assert messages == turn_rows.from_rows(log.read_messages(KEY), session_key=KEY, home=None)
    assert {m.role for m in messages} <= {"user", "assistant"} and messages


def test_the_corpus_reads_every_role_and_part_kind(log: ConversationLog) -> None:
    roles: set[str] = set()
    kinds: set[str] = set()
    for name in FIXTURES:
        for message in _keep(log, name).messages(KEY):
            roles.add(message.role)
            kinds |= {part.KIND for part in message.parts}
    assert roles == {"user", "assistant"}
    assert {"text", "tool"} <= kinds, kinds


@pytest.mark.parametrize("name", SAME)
def test_dialogue_is_what_the_model_read_before(log: ConversationLog, name: str) -> None:
    chat = _keep(log, name)
    for budget in (1, 2, 4, 1000):
        before = log.history_for_model(KEY, budget)
        assert chat.dialogue(KEY, max_messages=budget) == before, budget
        assert before == log.recent(KEY, budget, roles=set(TURN_ROLES)), budget


@pytest.mark.parametrize("name", SAME)
def test_dialogue_reads_a_background_summary_as_the_model_did(
    log: ConversationLog, name: str
) -> None:
    chat = _keep(log, name)
    held = len(chat.dialogue(KEY, max_messages=1000))
    assert held >= 2, f"{name} has too few turns to summarize"
    _summarize(log, KEY, summarized=1, reduced=min(3, held))
    for budget in (2, 3, 1000):
        before = log.history_for_model(KEY, budget)
        assert before[0]["role"] == "summary", "the summary holds over today's rows"
        assert chat.dialogue(KEY, max_messages=budget) == before, budget


def test_a_switched_back_answer_reads_as_its_own_attempt_and_a_summary_over_it_gives_way(
    log: ConversationLog,
) -> None:
    chat = _keep(log, DIFFERS)
    said = [entry["content"] for entry in chat.dialogue(KEY, max_messages=1000)]
    assert said == ["Find the bug", "It is the off-by-one in the loop."]
    assert [entry["content"] for entry in log.history_for_model(KEY, 1000)] == [
        *said,
        "The loop stops one short.",
    ]

    # A summary of the turn before the answer holds for both readings.
    _summarize(log, KEY, summarized=1, reduced=1)
    assert [e["role"] for e in chat.dialogue(KEY, max_messages=1000)] == ["summary", "assistant"]

    # One over the switched answer was made of the rows the model view read: the dialogue's turns
    # differ there, so it gives way and the model reads the turns whole, never a stale summary.
    _summarize(log, KEY, summarized=1, reduced=3)
    assert log.history_for_model(KEY, 1000)[0]["role"] == "summary"
    assert chat.dialogue(KEY, max_messages=1000) == turns.dialogue(chat.messages(KEY))


def _found_by(text: str) -> str:
    """What the search index read of a transcript before the chat log: each message's text but a
    system note's, in order."""
    rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return "\n".join(
        str(row.get("content", "") or "")
        for row in rows
        if row.get("_type") != "metadata" and row.get("role") != "system"
    )


@pytest.mark.parametrize("name", FIXTURES)
def test_search_finds_the_same_chats(log: ConversationLog, name: str) -> None:
    chat = _keep(log, name)
    assert chat.search_text(KEY) == _found_by(_text(name))
    assert session_search._transcript_text(log._path(KEY)) == chat.search_text(KEY)


def test_search_text_reads_only_as_far_as_it_is_asked(log: ConversationLog) -> None:
    chat = _keep(log, "tools.jsonl")
    whole = chat.search_text(KEY)
    first = whole.split("\n")[0]
    assert chat.search_text(KEY, limit=len(first)) == first
    assert chat.search_text("dashboard:none") is None


def test_part_reads_one_part_whole(log: ConversationLog) -> None:
    chat = _keep(log, "tools.jsonl")
    parts = [part for message in chat.messages(KEY) for part in message.parts]
    tool = next(part for part in parts if isinstance(part, turns.ToolPart))
    assert chat.part(KEY, tool.id) == tool
    assert chat.part(KEY, "part-that-is-not-there") is None


def test_record_reads_the_chats_settings_and_what_waits_in_it(log: ConversationLog) -> None:
    chat = _keep(log, "chat.jsonl")
    path = log._path(KEY)
    log.set_title(KEY, "Weekly plan")
    log.update_metadata(KEY, {"pinned": True, "memory_mode": "persistent"})
    queued = {"id": "q1", "content": "And Friday?"}
    chat_record.update(path, {"queue": [queued], "withdrawn": [{"message_id": "m0"}]})

    record = chat.record(KEY)
    assert record is not None and record.readable
    assert (record.title, record.fields["pinned"], record.memory_mode) == (
        "Weekly plan",
        True,
        "persistent",
    )
    assert dict(record.fields) == log.get_metadata(KEY)
    assert [dict(item) for item in record.queue] == [queued]
    assert [dict(item) for item in record.withdrawn] == [{"message_id": "m0"}]
    assert chat.record("dashboard:none") is None


def test_a_record_that_cannot_be_read_keeps_nothing(log: ConversationLog) -> None:
    chat = _keep(log, "chat.jsonl")
    log.set_title(KEY, "Weekly plan")
    chat_record.path_of(log._path(KEY)).write_text("{not json", encoding="utf-8")
    record = chat.record(KEY)
    assert record is not None
    assert (record.readable, record.memory_mode, record.queue) == (False, UNREADABLE, ())


def test_list_chats_is_the_chat_list(log: ConversationLog) -> None:
    _keep(log, "chat.jsonl", "dashboard:first")
    chat = _keep(log, "tools.jsonl", "dashboard:second")
    os.utime(log._path("dashboard:first"), (1_700_000_000, 1_700_000_000))
    listed = chat.list_chats()
    assert [c.key for c in listed] == [e["key"] for e, _ in log.list_sessions_with_metadata()]
    assert [c.key for c in listed] == ["dashboard_second", "dashboard_first"]
    first = listed[1]
    assert isinstance(first, ChatListing)
    assert (first.title, first.memory_mode, first.agent) == (
        "A plain chat, with stamps and regenerated answers",
        "persistent",
        "",
    )
    assert first.messages == len(log.read_messages("dashboard:first"))


def test_a_file_attached_in_the_logs_own_home_reads_as_the_file_attached(tmp_path: Path) -> None:
    """The home whose attachment folders hold what was attached to a chat is the one its log keeps
    it in, here not this test's home: a file there reads as the file attached, never a mention."""
    home = (tmp_path / "another-home").resolve()
    kept = ConversationLog(base_dir=home / "sessions")
    kept.init()
    text = (CORPUS / "files.jsonl").read_text(encoding="utf-8")
    kept._path(KEY).write_text(
        text.replace("@HOME@", json.dumps(str(home))[1:-1]), encoding="utf-8"
    )

    message = ChatLog(kept).messages(KEY)[0]

    files = [(p.ref.id, p.name) for p in message.parts if isinstance(p, turns.FilePart)]
    assert files == [
        (f"{home}/uploads/chart.png", "chart.png"),
        (f"{home}/screenshots/snip.png", "snip.png"),
    ]
    mentioned = [p.ref for p in message.parts if isinstance(p, turns.MentionPart)]
    assert not any(ref.startswith(str(home)) for ref in mentioned), mentioned
