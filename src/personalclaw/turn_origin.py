"""Where a row came from, as the typed turn reads it: the fields a row records its source in, the
``meta`` keys of rows several queued messages or an outside text run as, which rows start a turn,
and the rows of each turn.

Kept below the gateway, which this imports nothing of, so the typed turn (``turns``, ``turn_rows``)
reads a row's source without the channels, the trust rules and the owner's names that
``turn_source`` holds beside them; ``turn_source`` re-exports every name here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, TypeVar

#: A transcript row, as whichever reader holds it: a chat's buffer, a file's lines, a copy.
Row = TypeVar("Row", bound=Mapping[str, Any])


#: The fields a row records where it came from: the thread it arrived on, who sent it, and the
#: chat channel that took it in.
SOURCE_FIELDS = ("source_thread", "source_user", "source_channel")


#: The ``meta`` key of a row several queued messages run as when they came from different places:
#: the source each of them records, in order, written by the chat's queue as it merges them. Such a
#: row records no source of its own (``turn_source.shared_source``), so this says whose they were.
QUEUED_FROM = "queued_from"


#: The ``meta`` key of a row several queued messages run as: each message's id and the source it
#: records, in order (``dashboard.chat_intake.carried``). It takes the place of :data:`QUEUED_FROM`,
#: which a row written before it keeps, and its sources say whose the messages were when the row
#: records no source of its own.
MERGED = "merged"


#: The ``meta`` key of a row whose words PersonalClaw took in from outside as they came, which no
#: model of the conversation wrote: a scheduled run's result opened as a chat
#: (``dashboard.schedule_inject``), a heartbeat task's result or a check-in written into a chat
#: (``gateway``'s ``_deliver_result``), and the list of saved prompts, as their files describe them
#: (``dashboard.chat_runner``'s ``/prompts``). It holds what a model is told they are and where they
#: came from (``what``, and the fence's ``source``, ``source_type`` and ``source_id``), and the
#: chat's own model is handed them through the door every text from outside takes into a prompt
#: (``turn_source.model_text``). The row keeps its words as a person reads them.
FROM_OUTSIDE = "from_outside"


#: The roles of the row a turn starts with: a person's message, and the row an automation's result,
#: a subagent's report or a loop's nudge starts one with. Every row after it, up to the next such
#: row, is that turn's (:func:`by_turn`): its calls, its approvals, its answer.
TURN_STARTS = frozenset({"user", "inject", "subagent", "nudge"})


#: The ``meta`` key of a row of hers the running turn took while it answered (a steer). Written only
#: by the dashboard's running turn (``running_turn.take_steer``); a send's own meta never carries it
#: (``chat_handlers`` drops it). Such a row joins the turn it was sent into and starts none.
STEERED = "steered"


#: The ``meta`` key of a row that starts a turn for work someone other than the owner asked for,
#: when no message of theirs is in it: the report of a subagent their turn started. It holds their
#: source (``memory_writes.asked_for_work``), which ``turn_source.asked_by`` reads, and a queued
#: message carries it under the same key until its row is written (``chat_queue``).
ASKED_FOR_BY = "asked_for_by"


def source_of(row: object) -> dict[str, str]:
    """The source *row* records, each field as it has it: a row may record a thread and no sender,
    or nothing at all, and a copy of it records the same."""
    if not isinstance(row, Mapping):
        return {}
    return {f: v for f in SOURCE_FIELDS if isinstance(v := row.get(f), str) and v}


def _queued(row: object) -> list[dict[str, str]] | None:
    """The sources a row several queued messages from different places run as records for them
    (:data:`QUEUED_FROM`, or :data:`MERGED` on a row that records no source of its own), or
    ``None`` for any other row."""
    meta = row.get("meta") if isinstance(row, Mapping) else None
    queued = meta.get(QUEUED_FROM) if isinstance(meta, Mapping) else None
    if isinstance(queued, list):
        return [source_of(s) for s in queued]
    merged = meta.get(MERGED) if isinstance(meta, Mapping) else None
    if not isinstance(merged, list) or source_of(row):
        return None
    return [source_of(m.get("source")) for m in merged if isinstance(m, Mapping)]


def _asked_for(row: object) -> dict[str, str]:
    """Who asked for the work the turn a row starts carries on, as the row records it
    (:data:`ASKED_FOR_BY`), or ``{}``."""
    meta = row.get("meta") if isinstance(row, Mapping) else None
    asked = meta.get(ASKED_FOR_BY) if isinstance(meta, Mapping) else None
    return source_of(asked) if isinstance(asked, Mapping) else {}


def provenance(row: object) -> dict[str, Any]:
    """What *row* records of where it came from, for a copy of it that keeps its role and text: its
    source (:func:`source_of`), for a row queued messages from different places run as, theirs,
    for a row of words taken in from outside, that (:data:`FROM_OUTSIDE`), and who asked for the
    work its turn carries on (:data:`ASKED_FOR_BY`). A reader the copy reaches tells whose words
    and whose turn it holds as it would from the row itself."""
    kept: dict[str, Any] = source_of(row)
    meta: dict[str, Any] = {}
    queued = _queued(row)
    if queued is not None:
        meta[QUEUED_FROM] = queued
    outside = _from_outside(row)
    if outside is not None:
        meta[FROM_OUTSIDE] = outside
    if asked := _asked_for(row):
        meta[ASKED_FOR_BY] = asked
    if meta:
        kept["meta"] = meta
    return kept


def _from_outside(row: object) -> dict[str, str] | None:
    """What a row of words taken in from outside records of them (:data:`FROM_OUTSIDE`), or
    ``None`` for any other row."""
    meta = row.get("meta") if isinstance(row, Mapping) else None
    taken = meta.get(FROM_OUTSIDE) if isinstance(meta, Mapping) else None
    if not isinstance(taken, Mapping):
        return None
    return {key: value for key, value in taken.items() if isinstance(value, str)}


def starts_a_turn(row: object) -> bool:
    """Whether *row* starts a turn of its conversation (:data:`TURN_STARTS`). A message she sent
    into a running turn (:data:`STEERED`) joins that turn and starts none."""
    if not isinstance(row, Mapping) or row.get("role") not in TURN_STARTS:
        return False
    meta = row.get("meta")
    return not (isinstance(meta, Mapping) and meta.get(STEERED))


def by_turn(rows: Iterable[Row]) -> list[list[Row]]:
    """*rows*, a conversation's rows in order, as its turns: each from a row that starts one
    (:func:`starts_a_turn`) up to the next, so a turn's calls, approvals, notices and answer are its
    own, and whoever asked for it (:func:`asked_by` of its first row) asked for all of them. Rows
    before the first such row are a turn no row started (a conversation brought over from another
    tool can open with an answer)."""
    turns: list[list[Row]] = []
    for row in rows:
        if not turns or starts_a_turn(row):
            turns.append([row])
        else:
            turns[-1].append(row)
    return turns
