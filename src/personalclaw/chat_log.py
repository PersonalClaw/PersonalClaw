"""The one way to read a chat: its messages, the dialogue a model reads, its text for search, its
record, the list of chats and one part (shared contracts §3.6, §3.12).

A chat is kept as today's transcript rows (``history.ConversationLog``) and its record beside them
(``chat_record``). :class:`ChatLog` reads both and answers in types that do not say how they are
kept: the messages as the typed turn (``turns.Message``, read by ``turn_rows``), the
record as a :class:`ChatRecord`, the list as :class:`ChatListing` rows. When what a transcript
holds changes (the event log), only this module changes, never the readers.

Every reader of a chat moves to it, and until each has, ``tests/rails/
test_every_chat_reader_uses_the_chat_log_tree.py`` names each one that reads a chat some other way.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any

from personalclaw import chat_record, turn_rows, turns
from personalclaw.history import ConversationLog, model_view, model_window, read_memory_mode

#: How much of a chat's text the search index keeps (``session_search``).
SEARCH_CHARS = 200_000
_EMPTY: Mapping[str, Any] = MappingProxyType({})


@dataclass(frozen=True)
class ChatRecord:
    """What a chat records of itself.

    *fields* are its settings (title, pin, folder, tags, archive, memory mode, runtime binding,
    consolidation mark), as every reader of a chat's metadata has read them
    (``ConversationLog.get_metadata``). *memory_mode* is what the memory gate reads
    (``history.read_memory_mode``): ``None`` for a chat that names none, and
    ``memory_writes.UNREADABLE`` for a record or line that cannot be read, which keeps nothing.
    *queue* and *withdrawn* are what waits in the chat (``chat_record.waiting``). *readable* is
    false for a record that is there and cannot be read: its chat opens read-only."""

    key: str
    fields: Mapping[str, Any] = _EMPTY
    memory_mode: str | None = None
    queue: tuple[Mapping[str, Any], ...] = ()
    withdrawn: tuple[Mapping[str, Any], ...] = ()
    readable: bool = True

    @property
    def title(self) -> str:
        return str(self.fields.get("title") or "")


@dataclass(frozen=True)
class ChatListing:
    """One chat as the chat list shows it, newest first (``ConversationLog``'s listing): its
    *key*, *title*, how many *messages* it holds (``None`` when that is not known), when it was
    *modified* (seconds) and *created* (an ISO time), its *memory_mode* (``persistent`` when it
    names none), its *agent* (``""`` for none), and its settings as its record holds them."""

    key: str
    title: str
    messages: int | None
    modified: float
    created: str
    memory_mode: str
    agent: str = ""
    fields: Mapping[str, Any] = field(default=_EMPTY, compare=False)


class ChatLog:
    """The one way to read a chat, over the chats a :class:`~personalclaw.history.ConversationLog`
    keeps: the home's own (``ChatLog()``), or another folder's (``ChatLog(ConversationLog(d))``)."""

    def __init__(self, log: ConversationLog | None = None) -> None:
        self._log = log if log is not None else ConversationLog()

    def _rows(self, key: str) -> list[dict]:
        return self._log.read_messages(key)

    def has(self, key: str) -> bool:
        """Whether *key* is a chat this log keeps."""
        return self._log.has_session(key)

    def messages(self, key: str) -> list[turns.Message]:
        """*key*'s messages, in order, as the typed turn: each user message, and each answer as
        attempts of typed parts. ``[]`` for a chat with none, or none kept."""
        return turn_rows.from_rows(self._rows(key), session_key=key, home=self._log._dir.parent)

    def dialogue(self, key: str, *, max_messages: int) -> list[dict]:
        """What a model reads of *key*: ``{role, content}`` with where each came from, the last
        *max_messages* of them (``history.model_window``), with the chat's background summary
        standing in for the turns it summarized while it holds (``history.model_view``). For an
        agent CLI started fresh, and every reader with no live session to take the turns from."""
        said = turns.dialogue(self.messages(key))
        return model_window(model_view(said, self._log.read_summary(key)), max_messages)

    def search_text(self, key: str, *, limit: int = SEARCH_CHARS) -> str | None:
        """What *key* is found by: each message's text but a system note's, in order, as far as
        *limit* characters. Read line by line and never cached, so an index can read a whole
        history one chat at a time. ``None`` when its transcript cannot be read."""
        return text_of(self._log._path(key), limit)

    def record(self, key: str) -> ChatRecord | None:
        """What *key* records of itself (:class:`ChatRecord`), or ``None`` for no such chat."""
        path = self._log._path(key)
        if not path.exists():
            return None
        try:
            raw = chat_record.read(path)
        except chat_record.ChatRecordUnreadable:
            raw, readable = None, False
        else:
            readable = True
        queue, withdrawn = chat_record.waiting(raw)
        return ChatRecord(
            key=key,
            fields=MappingProxyType(self._log.get_metadata(key)),
            memory_mode=read_memory_mode(path),
            queue=tuple(MappingProxyType(item) for item in queue),
            withdrawn=tuple(MappingProxyType(item) for item in withdrawn),
            readable=readable,
        )

    def list_chats(self) -> list[ChatListing]:
        """Every chat this log keeps, newest first, as the chat list shows it."""
        return [
            ChatListing(
                key=str(entry["key"]),
                title=str(entry.get("title") or ""),
                messages=entry.get("messages"),
                modified=float(entry.get("modified") or 0.0),
                created=str(entry.get("created") or ""),
                memory_mode=str(entry.get("memory_mode") or "persistent"),
                agent=str(entry.get("agent") or ""),
                fields=MappingProxyType(dict(meta)),
            )
            for entry, meta in self._log.list_sessions_with_metadata()
        ]

    def part(self, key: str, part_id: str) -> turns.Part | None:
        """The part *part_id* of *key*, whole, or ``None`` when no message of the chat holds it."""
        for message in self.messages(key):
            for part in message.parts:
                if part.id == part_id:
                    return part
        return None


def text_of(path: Path, limit: int = SEARCH_CHARS) -> str | None:
    """The text of the transcript at *path* a search finds it by (:meth:`ChatLog.search_text`)."""
    parts: list[str] = []
    size = 0
    try:
        with open(path, "rb") as handle:
            for raw in handle:
                if not raw.strip():
                    continue
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(data, dict) or data.get("_type") == "metadata":
                    continue
                if data.get("role") == "system":
                    continue
                text = str(data.get("content", "") or "")
                parts.append(text)
                size += len(text) + 1
                if size >= limit:
                    break
    except OSError:
        return None
    return "\n".join(parts)
