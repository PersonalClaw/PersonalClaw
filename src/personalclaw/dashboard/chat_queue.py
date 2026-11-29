"""A chat's message queue: what was sent while a turn ran, each waiting for its own turn.

Kept beside ``dashboard.state`` the way ``ws_state`` and ``approval_state`` are: the chat session
(``state._ChatSession``) takes these as a slotted mixin, so every caller still asks the session.
Items are dicts: ``id`` and ``content``, and what else the message carries when it runs.

**The queue is kept in the chat's record** (``chat_record.WAITING``), so a restart loses none of
it. Every change to it here writes the record (:func:`keep`), through the keeper the chat's
loader or its first message registered (:func:`keep_in_record`): an append, a retry, a promote, a
cancel, an eviction, a soft Stop's clear and the drain. What is removed unsent (a cancel, a soft
Stop, the eviction of the oldest notice) is withdrawn (:func:`withdrawn`): its id and receipt are
kept, the newest ``chat_record.WITHDRAWN_KEPT``, so a repeat of it after a restart runs nothing
(``chat_intake``). A chat that comes back rebuilds its queue from its record (:func:`rebuild`),
each item marked :data:`RESTORED`: it waits, and nothing sends it on its own (:func:`runs_next`);
Send now runs it, or Remove withdraws it.
"""

from __future__ import annotations

import logging
import uuid
import weakref
from collections.abc import Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, cast

from personalclaw import chat_record, ids
from personalclaw.dashboard import chat_intake, chat_reactions
from personalclaw.dashboard.chat_intake import MESSAGE_ID, RECEIPT, Receipt
from personalclaw.ledger.hashing import canonical_digest
from personalclaw.own_words import OWN_WORDS, PASTES, WIDGET_ACTION
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.turn_source import ASKED_FOR_BY, DASHBOARD_SOURCE, source_of

if TYPE_CHECKING:
    from personalclaw.dashboard.state import _ChatSession

logger = logging.getLogger(__name__)

#: The item key of a message whose row is in the chat already: a steer the running turn took that
#: its agent then refused (``running_turn.end_steers``). It runs on its own, and adds no second row.
ON_RECORD = "on_record"

#: The item key of a message the owner typed in a surface they are at (the dashboard's chat, the
#: terminal's, the Inbox), or the retry of a turn that ran unbounded. A turn made only of such
#: messages runs until it is done, as one typed into an idle chat does; any other is bounded
#: (``turn_deadline``).
ATTENDED = "attended"

#: The item key of an automation's notice to the chat it came from (``send_message`` to its
#: origin), holding the automation's name. A notice is told apart by it, never by its words, so a
#: message typed to look like one is still her message.
NOTICE = "notice"

#: How many notices may wait in one chat's queue. A notice past them drops the oldest notice
#: (``chat_utils.room_for_a_notice``), never a message a person sent, a retry or a report.
NOTICE_CAP = 50

#: How many messages of any kind may wait in one chat's queue before a notice is refused: it goes
#: out as a notification instead, and nothing waiting is dropped for it.
QUEUE_BOUND = 200

#: The item key of a message that waited through a restart: rebuilt from the chat's record as the
#: chat came back (:func:`rebuild`). Nothing sends it on its own: Send now runs it.
RESTORED = "restored"

#: What writes each chat's queue into its record (``chat_persistence.keep_waiting``), by chat.
_KEEPERS: weakref.WeakKeyDictionary[Any, Callable[[dict[str, list]], bool]] = (
    weakref.WeakKeyDictionary()
)
#: The digest of what each chat's record last held of what waits in it.
_WRITTEN: weakref.WeakKeyDictionary[Any, str] = weakref.WeakKeyDictionary()
#: The messages withdrawn from each chat's queue unsent, oldest first.
_WITHDRAWN: weakref.WeakKeyDictionary[Any, list[dict[str, Any]]] = weakref.WeakKeyDictionary()


class ChatQueue:
    """The queue helpers of a chat session, over the session's own ``_queue``."""

    __slots__ = ()

    _queue: list[dict[str, Any]]

    def queue_append(
        self,
        content: str,
        *,
        channel: str = "",
        files: list[str] | None = None,
        own_words: str | None = None,
        source: Mapping[str, str] = DASHBOARD_SOURCE,
        asked_for_by: Mapping[str, str] | None = None,
        on_record: bool = False,
        pastes: Sequence[Mapping[str, Any]] = (),
        attended: bool = False,
        message_id: str = "",
        receipt: Mapping[str, Any] | None = None,
        from_a_widget: bool = False,
        notice: str = "",
        knowledge: Sequence[str] = (),
        artifacts: Sequence[str] = (),
        reaction: Mapping[str, Any] | None = None,
    ) -> str:
        """Append a message to the queue. Returns the generated queue ID.

        ``channel`` names the chat channel the message came from, when it came from one. That
        channel already shows it, so the turn that runs it does not send it back there.
        ``files`` are its attached files, which the message carries when it runs. ``own_words``
        are the words of it its sender typed, when it holds more than them (``own_words``).
        ``source`` is where it came from (``turn_source``), which its row records when it runs.
        ``asked_for_by`` is who asked for the work it carries on, when someone other than the owner
        did and no message of theirs is in it: a subagent's report, whose turn runs as asked for by
        them and whose row records it (``turn_source.ASKED_FOR_BY``).
        ``on_record`` says its row is in the chat already (:data:`ON_RECORD`).
        ``pastes`` are the blocks pasted into it (``own_words.PASTES``), which its row keeps.
        ``attended`` says the owner typed it where they are (:data:`ATTENDED`).
        ``message_id`` is the message's id, which the row it runs as keeps (one is minted when its
        door gave none), and ``receipt`` what its send was answered (``chat_intake.RECEIPT``).
        ``from_a_widget`` says it came from a widget (``own_words.WIDGET_ACTION``): the page is
        told, so its Edit gives it back still marked, and the row it runs as keeps the marker.
        ``notice`` names the automation whose notice it is (:data:`NOTICE`).
        ``knowledge`` and ``artifacts`` are the knowledge items and artifacts it mentions, which
        its turn reads as a message sent between turns does (``referenced_content``).
        ``reaction`` is the record of a reaction it sends (``chat_reactions``), which the row it
        runs as keeps.
        """
        qid = uuid.uuid4().hex[:12]
        item: dict[str, Any] = {"id": qid, "content": content, **source_of(source)}
        item[MESSAGE_ID] = message_id or ids.new_id("msg")
        if receipt:
            item[RECEIPT] = dict(receipt)
        if channel:
            item["channel"] = channel
        if files:
            item["files"] = list(files)
        if knowledge:
            item["knowledge"] = list(knowledge)
        if artifacts:
            item["artifacts"] = list(artifacts)
        if own_words is not None:
            item[OWN_WORDS] = own_words
        if pastes:
            item[PASTES] = [dict(p) for p in pastes]
        if asked_for_by:
            item[ASKED_FOR_BY] = dict(asked_for_by)
        if on_record:
            item[ON_RECORD] = True
        if attended:
            item[ATTENDED] = True
        if from_a_widget:
            item[WIDGET_ACTION] = True
        if notice:
            item[NOTICE] = notice
        if reaction:
            item[chat_reactions.REACTION] = dict(reaction)
        self._queue.append(item)
        keep(self)
        return qid

    def take_in_at_door(
        self, state: Any, message: str, role: str = "user", cls: str = "msg msg-u", **fields: Any
    ) -> Receipt:
        """Take *message* into this chat at a door whose message names no id of its own (a
        channel's, an automation's, a helper's report, a loop's cycle, a program's): the one way a
        message enters a chat (``chat_intake.take_in``), under an id the gateway mints. Queued while
        a turn runs, else written as the row its turn starts with, which the caller then starts.
        It starts its turn as a *role* row of *cls*; *fields* are what else the door says of it
        (``chat_intake.Intake``)."""
        intake = chat_intake.Intake.at_door(message, role=role, cls=cls, **fields)
        taken = chat_intake.take_in(state, cast("_ChatSession", self), intake)
        if isinstance(taken, chat_intake.Refusal):  # a new id names no turn and repeats nothing
            raise RuntimeError(f"a door's message was refused: {taken.code}")
        return taken

    def queue_retry(
        self,
        content: str,
        *,
        from_channel: bool = False,
        regenerate_hint: str = "",
        asked_for_by: Mapping[str, str] | None = None,
        attended: bool = False,
        steered: Sequence[str] = (),
    ) -> str:
        """Queue the turn that just ended to run again, ahead of everything. Returns the queue ID.

        A retry is the SAME message, not a new one: *content* is the text it was sent as, whose row
        is already in the transcript. So its drain adds no row and no bubble, it is never merged
        with a message queued behind it, and it runs as the same turn (`run_chat(_retry=True)`).
        ``retry`` records where the message came from (``channel``: the chat channel the session is
        linked to, which already shows it; ``here``: anywhere else), and ``hint`` a regenerate's
        hint, so the retry is asked the same way, and ``asked_for_by`` who asked for the work it
        carries on (``turn_source.ASKED_FOR_BY``), so it runs as asked for by them again.
        ``attended`` says the attempt it repeats ran unbounded (:data:`ATTENDED`), so it runs
        unbounded again; a bounded attempt's retry is bounded the same. ``steered`` holds the
        steers the attempt took, in order, which the retry is asked after her message.
        """
        qid = uuid.uuid4().hex[:12]
        item: dict[str, Any] = {
            "id": qid,
            "content": content,
            "retry": "channel" if from_channel else "here",
        }
        if regenerate_hint:
            item["hint"] = regenerate_hint
        if asked_for_by:
            item[ASKED_FOR_BY] = dict(asked_for_by)
        if attended:
            item[ATTENDED] = True
        if steered:
            item["steered"] = list(steered)
        self._queue.insert(0, item)
        keep(self)
        return qid

    def queue_pop(self, index: int = 0, *, withdrawn: bool = False) -> dict[str, Any]:
        """Pop a queue item by index. Returns {"id": ..., "content": ...}. *withdrawn* says it
        goes unsent (an eviction), so a repeat of it runs nothing (:func:`withdrawn`)."""
        item = self._queue.pop(index)
        if withdrawn:
            _withdraw(self, (item,))
        keep(self)
        return item

    def queue_take(self, queue_ids: Sequence[str]) -> list[dict[str, Any]]:
        """Take the items *queue_ids* off the queue to run, in queue order: the drain's merge."""
        wanted = set(queue_ids)
        taken = [item for item in self._queue if item["id"] in wanted]
        self._queue[:] = [item for item in self._queue if item["id"] not in wanted]
        keep(self)
        return taken

    def queue_withdraw_all(self) -> list[dict[str, Any]]:
        """Remove every queued message unsent, withdrawn (a soft Stop's clear). Returns them."""
        items = list(self._queue)
        self._queue.clear()
        _withdraw(self, items)
        keep(self)
        return items

    def queued(self, queue_id: str) -> dict[str, Any]:
        """The queued message *queue_id*, which is waiting (``KeyError`` when it is not)."""
        for item in self._queue:
            if item["id"] == queue_id:
                return item
        raise KeyError(queue_id)

    def queue_remove_by_id(self, queue_id: str) -> str | None:
        """Remove a queue item by ID, unsent: it is withdrawn, so a repeat of it runs nothing
        (:func:`withdrawn`). Returns the content or None if not found."""
        for i, item in enumerate(self._queue):
            if item["id"] == queue_id:
                del self._queue[i]
                _withdraw(self, (item,))
                keep(self)
                return item["content"]
        return None

    def queue_promote(self, queue_id: str) -> bool:
        """Move a queued item to the front, preserving its id. Returns True if found.

        Used by /interrupt's optional ``queue_id`` so the promoted message runs
        next without re-minting its id (the frontend queue card keys off id).
        """
        for i, item in enumerate(self._queue):
            if item["id"] == queue_id:
                if i > 0:
                    self._queue.insert(0, self._queue.pop(i))
                    keep(self)
                return True
        return False

    @property
    def queue_depth(self) -> int:
        """Number of prompts currently queued behind the active turn."""
        return len(self._queue)


def runs_next(session: ChatQueue) -> bool:
    """Whether a turn's end runs something from *session*'s queue: any item that did not wait
    through a restart (:data:`RESTORED`), which only Send now sends."""
    return any(not item.get(RESTORED) for item in session._queue)


def waiting_now(session: ChatQueue) -> dict[str, list]:
    """What waits in *session*, as its record keeps it (``chat_record.WAITING``)."""
    return {
        "queue": [dict(item) for item in session._queue],
        "withdrawn": [dict(item) for item in _WITHDRAWN.get(session, ())],
    }


def withdrawn(session: ChatQueue) -> list[dict[str, Any]]:
    """The messages withdrawn from *session*'s queue unsent, oldest first: each its
    ``message_id`` and the receipt its send was answered, which ``chat_intake`` reads as taken."""
    return [dict(item) for item in _WITHDRAWN.get(session, ())]


def _withdraw(session: ChatQueue, items: Sequence[Mapping[str, Any]]) -> None:
    held = _WITHDRAWN.setdefault(session, [])
    for item in items:
        message_id = item.get(MESSAGE_ID)
        if isinstance(message_id, str) and message_id:
            receipt = item.get(RECEIPT)
            held.append({MESSAGE_ID: message_id, **({RECEIPT: dict(receipt)} if receipt else {})})
    del held[: -chat_record.WITHDRAWN_KEPT]


def keep_in_record(session: ChatQueue, keeper: Callable[[dict[str, list]], bool]) -> None:
    """Keep what waits in *session* in its record from now on, through *keeper*, which writes
    the record's :data:`~chat_record.WAITING` fields and says whether it did; and write it now,
    if the record does not hold it yet."""
    _KEEPERS[session] = keeper
    keep(session)


def keep(session: ChatQueue) -> None:
    """Write what waits in *session* into its record, when it changed since the record last held
    it. A chat no keeper was registered for keeps its queue in memory only; a write that fails is
    logged, and the next change writes it again."""
    keeper = _KEEPERS.get(session)
    if keeper is None:
        return
    now = waiting_now(session)
    digest = canonical_digest(now)
    if _WRITTEN.get(session) == digest:
        return
    try:
        if keeper(now):
            _WRITTEN[session] = digest
    except Exception:  # noqa: BLE001 — the queue stands in memory; the next change writes it
        logger.warning("the queue of %s could not be kept in its record", session, exc_info=True)


def rebuild(session: ChatQueue, record: Mapping[str, Any] | None) -> None:
    """Give *session*, a chat coming back, the queue and the withdrawn messages its *record*
    keeps: each queued item marked :data:`RESTORED`, so it waits for Send now or Remove."""
    queue, withdrawn_items = chat_record.waiting(record)
    session._queue[:] = [{**item, RESTORED: True} for item in queue]
    _WITHDRAWN[session] = withdrawn_items[-chat_record.WITHDRAWN_KEPT :]
    _WRITTEN[session] = canonical_digest(waiting_now(session))


def shown(item: Mapping[str, Any]) -> dict[str, Any]:
    """A queued message as a page is told it, in a ``queue_push`` frame or a read of the chat: its
    words with what could leak masked, as in every message a page is sent, and the blocks pasted
    into it (``own_words.PASTES``), so the queue shows each as its chip and gives it back to the
    composer with the message."""
    words, _ = redact_exfiltration_urls(str(item.get("content") or ""))
    words, _ = redact_credentials(words)
    pastes = item.get(PASTES)
    return {
        "content": words,
        **({PASTES: [dict(p) for p in pastes]} if pastes else {}),
        # A widget's message: its Edit gives it back to the composer still marked.
        **({WIDGET_ACTION: True} if item.get(WIDGET_ACTION) is True else {}),
        # One that waited through a restart: the page shows it waiting, with Send now and Remove.
        **({RESTORED: True} if item.get(RESTORED) is True else {}),
    }


def queued_pastes(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The blocks pasted into *items*, messages taken off a chat's queue to run as one turn, for
    the row that turn starts with. Each message numbers its own blocks from one, so blocks merged
    from two messages are numbered again, in order: each is then its own chip."""
    blocks = [dict(p) for item in items for p in item.get(PASTES) or ()]
    if len(items) > 1:
        for n, block in enumerate(blocks, start=1):
            block["seq"] = n
    return blocks
