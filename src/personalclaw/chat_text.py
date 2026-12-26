"""The text a chat is found by in a search, read from its transcript file: stdlib and the words of
a chat's rows only.

What a chat's search index reads of each chat (``session_search``) and what
``ChatLog.search_text`` answers, in one place below the import cycle: neither reader needs the
chat log's other imports to read it.
"""

from __future__ import annotations

import json
from pathlib import Path

from personalclaw.turn_row_words import is_for_the_person

#: How much of a chat's text a search reads, in characters.
SEARCH_CHARS = 200_000


def text_of(path: Path, limit: int = SEARCH_CHARS) -> str | None:
    """The text of the transcript at *path* a search finds it by (``ChatLog.search_text``)."""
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
                if data.get("role") == "system" or is_for_the_person(data):
                    continue
                text = str(data.get("content", "") or "")
                parts.append(text)
                size += len(text) + 1
                if size >= limit:
                    break
    except OSError:
        return None
    return "\n".join(parts)
