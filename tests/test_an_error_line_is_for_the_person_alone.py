"""The errors PersonalClaw writes into a chat are for the person who reads it, and for nobody else.

"Provider error: HTTP 500", "Send your message again to retry": such a line says what to do now.
Memory was shown it beside what was said, as an ERROR line it could keep something from, and the
chat search found a chat by its words, the same few in every chat where a turn had failed. Only the
line of a killed gateway was left out. Now every error line is (``is_for_the_person``).
"""

from __future__ import annotations

import json

import pytest

from personalclaw import chat_text
from personalclaw.own_words import her_turns

pytestmark = pytest.mark.quick

SAID = ["When does the lease end?", "It ends in March.", "And the deposit?"]
FAILED = "Provider error: HTTP 500"


def test_memory_and_the_chat_search_read_what_was_said_and_no_error(tmp_path):
    """Closest test: ``test_search_finds_the_same_chats``, over kept transcripts, one of which holds
    an error line among many others."""
    rows = [
        {"role": "user", "content": SAID[0]},
        {"role": "assistant", "content": SAID[1]},
        {"role": "user", "content": SAID[2]},
        {"role": "error", "content": FAILED},
    ]
    chat = tmp_path / "chat.jsonl"
    chat.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    assert chat_text.text_of(chat) == "\n".join(SAID)
    assert [row["content"] for row in her_turns(rows)] == SAID
