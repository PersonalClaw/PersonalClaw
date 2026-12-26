"""The attempt a Retry or a Regenerate replaces, kept until the new one shows something.

The route takes the attempt's rows out of the chat and runs its message again
(``chat_regenerate``), because the turn that runs is put together from the chat's rows. But the
rows are also what the chat's file and its pages are written from. So the old attempt used to be
gone from both before the new one had written anything, and a gateway killed in between left the
question alone: no answer, no error, and none of the steps either attempt had made.

:func:`hold` keeps the rows aside until the new attempt's first text, tool card or error:

* In the file, a save writes them back in their place (:func:`for_the_file`) until it has one of
  these of the new attempt's to write. An answer stays until the new answer holds it as a version.
  The save that then leaves the old attempt out writes a shorter file on purpose (:func:`written`).
* On a page, a failed attempt stays where it stood (:func:`as_shown`), after a reload and in every
  window, until the turn says its first step or word (``chat_phase``), which has each open page let
  it go (:func:`leaves_the_page`). An answer being regenerated leaves the page at once.

A turn that ends having shown nothing gives the chat its old attempt back, and one that ends with no
answer in place of the one the chat had gives that answer back (:func:`settle`).
"""

from __future__ import annotations

import itertools
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from personalclaw.turn_origin import starts_a_turn
from personalclaw.turn_row_words import FOR_THE_PERSON

if TYPE_CHECKING:
    from personalclaw.dashboard.state import _ChatSession

#: The rows an attempt shows for itself: its text, its tool cards with their asks, its error.
_SHOWN = frozenset({"assistant", "streaming", "tool", "permission", "error"})

#: What the chat says ahead of the error a new answer ended on, below the answer it kept.
KEPT = "The new answer failed, so the one you had stays."


@dataclass(eq=False)
class Replaced:
    """An attempt taken out of a chat: the row that started its turn, and the rows it wrote."""

    start: dict[str, Any]
    rows: list[dict[str, Any]]
    #: The chat's pages still show it.
    on_the_page: bool


_REPLACED: weakref.WeakKeyDictionary[Any, Replaced] = weakref.WeakKeyDictionary()


def hold(
    session: _ChatSession,
    start: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    on_the_page: bool = False,
) -> None:
    """Keep *rows*, the attempt being taken out of *session*, whose turn *start* began;
    *on_the_page* too when the chat's pages go on showing it."""
    _REPLACED[session] = Replaced(start, list(rows), on_the_page)


def as_shown(session: _ChatSession, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """*rows*, the messages of *session*, as its pages show them: with the failed attempt a Retry
    replaces, for as long as they do."""
    replaced = _REPLACED.get(session)
    return _in_its_place(rows, replaced) if replaced is not None and replaced.on_the_page else rows


def leaves_the_page(session: _ChatSession) -> bool:
    """The new attempt shows something now, so *session*'s pages show the old one no longer. Whether
    they did until now: they are told once."""
    replaced = _REPLACED.get(session)
    if replaced is None or not replaced.on_the_page:
        return False
    replaced.on_the_page = False
    return True


def _in_its_place(rows: list[dict[str, Any]], replaced: Replaced) -> list[dict[str, Any]]:
    """*rows* with the attempt *replaced* back after the row that started its turn; *rows* as they
    are when that row is not among them. A message sent into that attempt, which the chat kept, goes
    back to where it was sent."""
    at = next((i + 1 for i, row in enumerate(rows) if row is replaced.start), None)
    if at is None:
        return rows
    theirs = {id(row) for row in replaced.rows}
    return [*rows[:at], *replaced.rows, *(row for row in rows[at:] if id(row) not in theirs)]


def _shows_something(rows: list[dict[str, Any]], replaced: Replaced) -> bool:
    """Whether *rows* hold something the new attempt shows, or no longer hold its start."""
    for row in reversed(rows):
        if row is replaced.start:
            return False
        if row.get("role") in _SHOWN:
            return True
    return True


def for_the_file(
    session: _ChatSession, outgoing: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], Replaced | None, bool]:
    """What a save of *session* writes for *outgoing*, the rows it is about to write; the attempt
    held, if any, which makes the save one the owner asked for though the file gets shorter; and
    whether the save leaves that attempt out.

    The versions of a regenerated answer wait beside the chat until the new answer takes them
    (``_ChatSession._pending_variants``), so the answer stays in the file for as long, whatever
    steps the new one has made."""
    replaced = _REPLACED.get(session)
    if replaced is None:
        return outgoing, None, False
    if not replaced.rows or (
        _shows_something(outgoing, replaced) and not session._pending_variants
    ):
        return outgoing, replaced, True
    return _in_its_place(outgoing, replaced), replaced, False


def written(session: _ChatSession, replaced: Replaced | None) -> None:
    """*session*'s file no longer holds the attempt *replaced*: it is let go."""
    if replaced is not None and _REPLACED.get(session) is replaced:
        del _REPLACED[session]


def settle(session: _ChatSession) -> dict[str, Any] | None:
    """The turn that ran the message again is over. One that showed nothing gives the chat its old
    attempt back, and so does one that ended while an answer's versions still waited for it: that
    answer comes back ahead of what the new attempt did. Otherwise only the file may still hold the
    old one, until the next save. Returns the first message of an answer that came back so."""
    replaced = _REPLACED.get(session)
    if replaced is None:
        return None
    waited, session._pending_variants = bool(session._pending_variants), []
    session._dirty = True
    if not waited and _shows_something(session.messages, replaced):
        replaced.rows = []
        return None
    del _REPLACED[session]
    session.messages[:] = _in_its_place(session.messages, replaced)
    if not waited:
        return None
    # The file may hold one error more than the chat does now: its next save may write it shorter.
    _REPLACED[session] = Replaced(replaced.start, [], on_the_page=False)
    return _say_the_new_one_failed(session, replaced.rows)


def _say_the_new_one_failed(
    session: _ChatSession, back: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Below the answer whose rows are *back*, the error the new attempt ended on becomes the notice
    that this one was kept: as an error it would be the turn's last word, and offer to retry a turn
    that has its answer. When what came back is a failed attempt itself, the new error takes the
    place of its own: one says why, and offers Retry. Returns the answer's first message; ``None``
    when the chat no longer holds it, or still shows a failed attempt as it was."""
    last = next((row for row in reversed(back) if row.get("role") in ("assistant", "error")), None)
    at = next((i for i, row in enumerate(session.messages) if row is last), None)
    if last is None or at is None:
        return None
    below = itertools.takewhile(lambda row: not starts_a_turn(row), session.messages[at + 1 :])
    errors = [row for row in below if row.get("role") == "error"]
    answer = next((row for row in back if row.get("role") == "assistant"), None)
    if last.get("role") == "error":
        if not errors:
            return None
        del session.messages[at]
        return answer
    for row in errors:
        meta = {**(row.get("meta") or {}), FOR_THE_PERSON: True}  # for no model, as the error was
        row.update(role="notice", cls="msg msg-notice", meta=meta)
    if errors:
        errors[-1]["content"] = f"{KEPT} {errors[-1].get('content') or ''}".strip()
    return answer
