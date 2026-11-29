"""What runs next from a chat's queue: the one drain, at a turn's end and for Send now.

A turn's end runs the next message waiting in its chat (``chat_runner.run_chat``), and so does Send
now in a chat where no turn runs (``chat_handlers.api_chat_session_interrupt``): both through
:func:`run_next_queued`, so a message runs the same way whichever started it, its id carried to the
row it runs as (``chat_intake.write_drained``). A turn's end leaves a message that waited through a
restart waiting (``chat_queue.RESTORED``): only Send now, naming it, runs it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from personalclaw.config.loader import AppConfig
from personalclaw.constants import CHAT_TURN_IDLE_LIMIT
from personalclaw.dashboard import chat_intake, chat_phase, chat_reactions, turn_deadline
from personalclaw.dashboard.chat_queue import ATTENDED, NOTICE, ON_RECORD, RESTORED, queued_pastes
from personalclaw.dashboard.chat_utils import _dequeue_next_message, _redact_for_display
from personalclaw.dashboard.state import SUBAGENT_COMPLETION_PREFIX, DashboardState, _ChatSession
from personalclaw.own_words import (
    OWN_WORDS,
    PASTES,
    WIDGET_ACTION,
    came_from_a_widget,
    queued_words,
)
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.turn_source import ASKED_FOR_BY, shared_source

logger = logging.getLogger(__name__)


def _merges() -> bool:
    """Whether queued messages merge into one turn (``dashboard.merge_queued_messages``)."""
    try:
        return bool(AppConfig.load().dashboard.merge_queued_messages)
    except Exception:
        logger.warning("Failed to load config; falling back to sequential dequeue", exc_info=True)
        return False


def _next_of(session: _ChatSession, queue_id: str) -> dict[str, Any]:
    """The item that runs next: the one *queue_id* names, else the first that did not wait
    through a restart."""
    return next(
        item
        for item in session._queue
        if (item["id"] == queue_id if queue_id else not item.get(RESTORED))
    )


def run_next_queued(
    state: DashboardState, session: _ChatSession, *, queue_id: str = "", turn_ended: bool = True
) -> None:
    """Run what is next in *session*'s queue as its next turn: the item *queue_id* names, alone
    (Send now), else the first that did not wait through a restart, merged with those behind it
    when the owner asked for that. *turn_ended* says a turn just ended (its last phase frame goes
    out first); Send now in an idle chat passes ``False``. The caller has checked that something
    runs (``chat_queue.runs_next``, or that *queue_id* waits)."""
    from personalclaw.dashboard.chat_runner import run_chat  # it imports this module

    # This turn is over, unless what runs next is this turn sent again (its retry): its
    # last phase frame goes out before the next turn says it is waiting to start. A chat that
    # was idle (Send now) has no turn to end.
    if turn_ended and not _next_of(session, queue_id).get("retry"):
        chat_phase.end(state, session)
    if session._stopping:
        session.append(
            "error",
            "⟳ Session reset — processing next message with conversation history",
            "msg msg-err",
        )
    session._stopping = False
    state.push_sessions_update()
    # ── Merge or pop: combine queued messages if configured; one Send now names runs alone ──
    next_msg, consumed = _dequeue_next_message(
        session, merge_enabled=not queue_id and _merges(), queue_id=queue_id
    )
    # Notify frontend to remove each consumed queued card
    for item in consumed:
        _c, _ = redact_exfiltration_urls(item["content"])
        _c, _ = redact_credentials(_c)
        _redacted = _redact_for_display(_c)
        state.broadcast_ws(
            "queue_pop",
            {"session": session.key, "content": _redacted, "queue_id": item["id"]},
        )
    retry = consumed[0].get("retry", "")
    if retry:
        # The turn that just ended, sent again as the same message and the same turn
        # (`_ChatSession.queue_retry`): its row is already in the transcript, so nothing
        # is appended and no bubble is echoed.
        next_turn = run_chat(
            state,
            session,
            next_msg,
            regenerate_hint=consumed[0].get("hint", ""),
            arrived_from_channel=retry == "channel",
            asked_for_by=consumed[0].get(ASKED_FOR_BY),
            _retry=True,
            steered=consumed[0].get("steered", ()),
        )
    elif consumed[0].get(ON_RECORD):  # her steer an agent refused: its row is written
        next_turn = run_chat(state, session, next_msg)
    else:
        # Redact merged message before storing in session
        next_msg, _ = redact_exfiltration_urls(next_msg)
        next_msg, _ = redact_credentials(next_msg)
        # An automation's notice runs alone, and its item names the automation
        # (`chat_queue.NOTICE`): a message typed to look like one is still hers.
        cron_label = consumed[0].get(NOTICE, "")
        is_cron = bool(cron_label)
        is_subagent = next_msg.startswith(SUBAGENT_COMPLETION_PREFIX)
        cron_label, _ = redact_exfiltration_urls(cron_label)
        cron_label, _ = redact_credentials(cron_label)
        # What the queued messages came with besides their words (`chat_intake.CARRIED`):
        # their files, knowledge items and artifacts, which the turn reads as its own.
        queued_meta: dict[str, Any] = chat_intake.what_they_carry(consumed)
        queued_meta.update(chat_reactions.carried_by(consumed))  # a reaction's record
        # And which of the row's words their senders typed (`queued_words`).
        if (_queued_own := queued_words(consumed)) is not None:
            queued_meta[OWN_WORDS] = _queued_own
        # And the blocks pasted into them, which the row shows as their chips.
        if _pasted := queued_pastes(consumed):
            queued_meta[PASTES] = _pasted
        # Each message keeps its id and receipt (`chat_intake.write_drained`).
        _queued_source = shared_source(consumed)
        # A subagent's report runs alone, as asked for by whoever asked for its work, and
        # its row says so, as a message's says who sent it.
        carried = next((i[ASKED_FOR_BY] for i in consumed if i.get(ASKED_FOR_BY)), None)
        if carried:
            queued_meta[ASKED_FOR_BY] = dict(carried)
        chat_intake.write_drained(
            session,
            consumed,
            next_msg,
            role="subagent" if is_subagent else "inject" if is_cron else "user",
            cls=json.dumps({"cronLabel": cron_label}) if is_cron else "msg msg-u",
            meta=queued_meta,
            source=_queued_source,  # where its messages came from
        )
        # A queued user message is persisted here but session.append suppresses
        # the SSE echo for role="user" (the live page normally adds the user
        # bubble optimistically on send — which never happened for a queued
        # message, only its strip card did). Emit a typed event so the bubble
        # renders LIVE as the queue drains; without it the message only appeared
        # after a manual reload (which rehydrated the persisted user turn).
        # Mirrors the approval-card live-render fix above. cron/subagent rows
        # have their own live rendering and must not show as user bubbles.
        if not is_cron and not is_subagent:
            _disp, _ = redact_exfiltration_urls(next_msg)
            _disp, _ = redact_credentials(_disp)
            _disp = _redact_for_display(_disp)
            state.broadcast_ws(
                "chat_user_message",
                {
                    "session": session.key,
                    "content": _disp,
                    "ts": session.messages[-1].get("ts", ""),
                    "message_id": session.messages[-1]["meta"][chat_intake.MESSAGE_ID],
                    **({PASTES: _pasted} if _pasted else {}),
                    # A reaction's line is drawn as its row is on a reload.
                    **chat_reactions.carried_by(consumed),
                    # A widget's message says so live, as its row does on a reload.
                    **(
                        {WIDGET_ACTION: True}
                        if came_from_a_widget(session.messages[-1].get("meta"))
                        else {}
                    ),
                },
            )

        # A message the channel sent while this turn ran is not sent back to it. Merged
        # with one typed here, the merged text is new to the channel, so it is.
        from_channel = all(item.get("channel") for item in consumed)
        next_turn = run_chat(
            state,
            session,
            next_msg,
            arrived_from_channel=from_channel,
            asked_for_by=carried,
        )
    # The owner's own messages run until they are done, as one typed into an idle chat
    # does; a turn that carries anything else is bounded by its silence (`turn_deadline`).
    if all(item.get(ATTENDED) for item in consumed):
        task = asyncio.create_task(next_turn)
    else:
        task = asyncio.create_task(
            turn_deadline.run_within(state, session, next_turn, CHAT_TURN_IDLE_LIMIT)
        )
    session.task = task
    state._background_tasks.add(task)
    task.add_done_callback(state._background_tasks.discard)
    if retry:
        # The same turn goes on in its retry, which ends it.
        chat_phase.carry_on(state, session, task)
