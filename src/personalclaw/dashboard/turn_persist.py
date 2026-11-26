"""A chat turn's last phase: its last save, and the chat's queue drained (#4016).

Part of ``chat_runner.run_chat``, over its ``TurnRecord`` (`turn_state`)."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from personalclaw.acp.types import is_cancelled_stop
from personalclaw.dashboard import (
    chat_intake,
    chat_phase,
    chat_reactions,
)
from personalclaw.dashboard import chat_runner as _runner
from personalclaw.dashboard import (
    headless_run,
    parked_chat_turns,
    running_turn,
    turn_deadline,
    turn_endings,
)
from personalclaw.dashboard.chat_queue import ATTENDED, NOTICE, ON_RECORD, queued_pastes
from personalclaw.dashboard.chat_utils import _redact_for_display
from personalclaw.dashboard.file_changes import _flush_file_changes
from personalclaw.dashboard.state import SUBAGENT_COMPLETION_PREFIX
from personalclaw.dashboard.turn_state import TurnRecord
from personalclaw.own_words import (
    OWN_WORDS,
    PASTES,
    WIDGET_ACTION,
    came_from_a_widget,
    queued_words,
)
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.turn_source import ASKED_FOR_BY, shared_source
from personalclaw.turn_streams import close_stream

#: The runner's own logger: a line a phase writes is the runner's, as before the split.
logger = logging.getLogger("personalclaw.dashboard.chat_runner")


async def close(turn: TurnRecord) -> None:
    """The turn's stream closed, its outcome said, and what it changed saved."""
    # First, before anything here awaits: until the turn's stream is closed, what it holds is
    # held, and an agent CLI's session sends no other prompt.
    if turn._turn_events is not None:
        try:
            await close_stream(turn._turn_events)
        except Exception:
            logger.warning(
                "could not close the turn's stream for %s", turn.session.key, exc_info=True
            )
    # Stopped at its time limit (`turn_deadline`): it ends in the error that says so, which no
    # fault caused and no one pressed.
    _past_limit = turn_deadline.limit_passed()
    # How this turn ended, decided before anything below clears the stop state it reads.
    turn._turn_outcome = _runner.terminal_outcome_for_turn(
        stop_reason=turn._stop_reason,
        cancelled=turn._turn_cancelled and not _past_limit,
        # Asked at all: an acknowledged stop is idle again before the turn's last frame is read.
        stop_requested=turn.session._stop_asked,
        errored=turn.session._last_turn_errored or bool(_past_limit),
        # The gateway is stopping (`DashboardState.end_running_turns`) and the owner did not
        # stop this turn herself.
        ended_by_gateway=bool(turn.state.stopping_for) and not turn.session._stop_asked,
    )
    # ...which its last phase frame says (`chat_phase.end`, below or in `_says_its_phases`).
    chat_phase.ended(turn.session, turn._turn_outcome, declined=turn._deny_ending)
    # No exit leaves an answer half-written: one still streaming here — a path that
    # returned or raised without settling it — is settled where it stood, before the
    # file-change flush below attaches this turn's chips to it.
    _unsettled = turn.session.streaming_text
    if _unsettled is not None:
        try:
            _runner._flush_segment(turn.state, turn.session, _unsettled, broadcast=False)
        except Exception:
            logger.warning("could not settle the streamed answer for %s", turn.session.key)
    if _past_limit:
        turn_endings.say_the_turn_has_no_answer(
            turn.state,
            turn.session,
            turn_endings.past_limit_notice(_past_limit, steps=turn._steps_made()),
        )
    turn.session._batch_rejected = ""
    # Clear this turn from the active-job tracker — the
    # same turn-exit boundary autonudge re-arms on. Best-effort.
    try:
        from personalclaw.resilience.active_jobs import get_tracker

        get_tracker().clear(turn.session.key)
    except Exception:
        logger.debug("active-job clear failed for %s", turn.session.key, exc_info=True)
    # ── AutoNudge: re-arm the quiet period on EVERY turn exit (success OR
    # error), so a loop survives a failed turn instead of silently dying.
    # A persistently-broken worker is bounded by the service's consecutive-
    # error cap and (for goal loops) the supervisor's fail-fast. Lazy import +
    # fail-open kept deliberately: hot path; a broken nudge service must never
    # turn a finished turn into an error.
    try:
        from personalclaw.triggers.nudge import get_instance as _autonudge_get

        _autonudge = _autonudge_get()
        if _autonudge is not None and not getattr(turn.session, "_suppress_autonudge_rearm", False):
            _autonudge.notify_turn_complete(
                turn.session.key,
                errored=turn.session._last_turn_errored,
                refused=turn.session._last_turn_refusal is not None,
            )
    except Exception:
        logger.debug("autonudge.notify_turn_complete failed", exc_info=True)
    # Attach this turn's file changes onto the assistant message's meta
    # (before any queued re-dispatch resets the accumulator). Best-effort.
    try:
        _flush_file_changes(turn.session)
    except Exception:
        logger.debug("file-change flush failed", exc_info=True)


async def release(turn: TurnRecord) -> None:
    """The mirrored thread's line ended, a moved turn said, and the runtime released."""
    # Clean up mirror stream on any exit path — through the SAME origin handle that opened
    # it. Tearing a stream down on a different provider's handle would address a stream ts
    # that provider never issued.
    if turn._mirror_stream_ts and turn._mirror_delivery and turn._mirror_chan:
        # A line still open had no result: its call ended with the turn — stopped, broken,
        # or finished with no result reported, which is the one case left to read as done.
        _left_as = (
            "cancelled"
            if is_cancelled_stop(turn._stop_reason)
            else ("failed" if getattr(turn.session, "_last_turn_errored", False) else "complete")
        )
        for _call_id in list(turn._mirror_lines):
            await turn._end_mirror_line(_call_id, _left_as)
        try:
            await turn._mirror_delivery.stop_stream(turn._mirror_chan, turn._mirror_stream_ts)
        except Exception:
            logger.debug("Stream cleanup failed", exc_info=True)
    # Below the channel's progress lines, which the stream just finalized.
    _told = turn.arrived_from_channel or bool(turn._mirror_delivery)  # was the thread told of it?
    if not await running_turn.say_moved(
        turn.state,
        turn.session,
        turn.session_key,
        turn._answered,
        turn._send_again,
        turn._this_attempt,
        told=_told,
    ):
        _runner.say_how_an_unanswered_turn_ended(
            turn.state,
            turn.session,
            turn.session_key,
            turn._turn_outcome,
            told=_told,
            after_deny=turn._deny_note,
            # How its wait on her answer ended, when the gateway stopped while it waited.
            waited=parked_chat_turns.how_the_wait_ended(turn.session),
        )
    if turn._acquired:
        if turn.is_new and not turn._sent_a_message:
            turn.state.sessions.hand_back_opening(turn.session_key, turn.client)
        # The turn is over: a steer sent from here on queues, and one it did not take runs next.
        running_turn.end_steers(turn.state, turn.session, turn.session_key, turn.client)
        if turn.needs_session_reset:
            try:
                await turn.state.sessions.reset(turn.session_key)
            except Exception:
                logger.warning("Failed to reset session %s after agent switch", turn.session_key)
        turn.state.sessions.release(turn.session_key)


def drain(turn: TurnRecord) -> None:
    """The next message the chat queued, run."""
    # Process queued messages (FIFO) — keep SSE stream alive. Not while the gateway stops,
    # nor for a deleted chat (`_goes_on_after_its_turn`).
    if turn.session._queue and _runner._goes_on_after_its_turn(turn.state, turn.session):
        # This turn is over, unless what runs next is this turn sent again (its retry): its
        # last phase frame goes out before the next turn says it is waiting to start.
        if not turn.session._queue[0].get("retry"):
            chat_phase.end(turn.state, turn.session)
        if turn.session._stopping:
            turn.session.append(
                "error",
                "⟳ Session reset — processing next message with conversation history",
                "msg msg-err",
            )
        turn.session._stopping = False
        turn.state.push_sessions_update()
        # ── Merge or pop: combine queued messages if configured ──
        try:
            _cfg = _runner.AppConfig.load()
            merge = _cfg.dashboard.merge_queued_messages
        except Exception:
            logger.warning(
                "Failed to load config; falling back to sequential dequeue", exc_info=True
            )
            merge = False
        next_msg, consumed = _runner._dequeue_next_message(turn.session, merge_enabled=merge)
        # Notify frontend to remove each consumed queued card
        for item in consumed:
            _c, _ = redact_exfiltration_urls(item["content"])
            _c, _ = redact_credentials(_c)
            _redacted = _redact_for_display(_c)
            turn.state.broadcast_ws(
                "queue_pop",
                {"session": turn.session.key, "content": _redacted, "queue_id": item["id"]},
            )
        retry = consumed[0].get("retry", "")
        if retry:
            # The turn that just ended, sent again as the same message and the same turn
            # (`_ChatSession.queue_retry`): its row is already in the transcript, so nothing
            # is appended and no bubble is echoed.
            next_turn = _runner.run_chat(
                turn.state,
                turn.session,
                next_msg,
                regenerate_hint=consumed[0].get("hint", ""),
                arrived_from_channel=retry == "channel",
                asked_for_by=consumed[0].get(ASKED_FOR_BY),
                _retry=True,
                steered=consumed[0].get("steered", ()),
            )
        elif consumed[0].get(ON_RECORD):  # her steer an agent refused: its row is written
            next_turn = _runner.run_chat(turn.state, turn.session, next_msg)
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
            _queued_own = queued_words(consumed)
            if _queued_own is not None:
                queued_meta[OWN_WORDS] = _queued_own
            # And the blocks pasted into them, which the row shows as their chips.
            _pasted = queued_pastes(consumed)
            if _pasted:
                queued_meta[PASTES] = _pasted
            # Each message keeps its id and receipt (`chat_intake.write_drained`).
            _queued_source = shared_source(consumed)
            # A subagent's report runs alone, as asked for by whoever asked for its work, and
            # its row says so, as a message's says who sent it.
            carried = next((i[ASKED_FOR_BY] for i in consumed if i.get(ASKED_FOR_BY)), None)
            if carried:
                queued_meta[ASKED_FOR_BY] = dict(carried)
            chat_intake.write_drained(
                turn.session,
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
                turn.state.broadcast_ws(
                    "chat_user_message",
                    {
                        "session": turn.session.key,
                        "content": _disp,
                        "ts": turn.session.messages[-1].get("ts", ""),
                        "message_id": turn.session.messages[-1]["meta"][chat_intake.MESSAGE_ID],
                        **({PASTES: _pasted} if _pasted else {}),
                        # A reaction's line is drawn as its row is on a reload.
                        **chat_reactions.carried_by(consumed),
                        # A widget's message says so live, as its row does on a reload.
                        **(
                            {WIDGET_ACTION: True}
                            if came_from_a_widget(turn.session.messages[-1].get("meta"))
                            else {}
                        ),
                    },
                )

            # A message the channel sent while this turn ran is not sent back to it. Merged
            # with one typed here, the merged text is new to the channel, so it is.
            from_channel = all(item.get("channel") for item in consumed)
            next_turn = _runner.run_chat(
                turn.state,
                turn.session,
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
                turn_deadline.run_within(
                    turn.state, turn.session, next_turn, _runner.CHAT_TURN_IDLE_LIMIT
                )
            )
        turn.session.task = task
        turn.state._background_tasks.add(task)
        task.add_done_callback(turn.state._background_tasks.discard)
        if retry:
            # The same turn goes on in its retry, which ends it.
            chat_phase.carry_on(turn.state, turn.session, task)
    else:
        turn.session._stopping = False
        # A headless run's Trust ends with its turn, before anyone is told the turn has ended.
        headless_run.end_the_runs_trust(turn.state, turn.session, why="its turn ended")
        # Only send "done" when queue is empty — keeps SSE reader alive
        turn.session.signal_done()
        # Its last phase frame, before the task is cleared and before `chat_done`: whatever
        # reads the chat idle also reads how its turn ended (the run state's `last_outcome`),
        # so a tab that missed the frame (a reconnect, the stall reconciler) reads the outcome
        # it carries, and the chat list it pushes reads the chat idle.
        chat_phase.end(turn.state, turn.session)
        turn.session.task = None
        turn.state.broadcast_ws(
            "chat_done", {"session": turn.session.key, "outcome": turn._turn_outcome}
        )
        turn.state.push_refresh("history")
        # A title, follow-ups, an offer and a plan draft: none while the gateway stops, nor for
        # a deleted chat (`_goes_on_after_its_turn`).
        if _runner._goes_on_after_its_turn(turn.state, turn.session):
            # Auto-title: fire in background so it doesn't block the response
            if not turn.session._titled:
                t = asyncio.create_task(_runner._maybe_auto_title(turn.state, turn.session))
                turn.state._background_tasks.add(t)
                t.add_done_callback(turn.state._background_tasks.discard)
            # Follow-up chips: suggest 2-3 next messages via one cheap
            # background call. Fire-and-forget — never blocks the turn; the handle is
            # stored so the next run_chat dispatch cancels a still-pending generation.
            # "Check this work" offer: deterministic, model-free,
            # OFFER-only — the skill runs when the user clicks the chip, never here.
            _runner.maybe_offer_check_work(turn.state, turn.session, turn._turn_tool_call_count)
            # Chat plan mode: when this chat is inside the planning walkthrough,
            # the turn's reply IS the step's artifact — hand it to the EXISTING planning
            # session so its review gate opens on real content. A single sidecar read
            # and a no-op for every chat that never opened a walkthrough, so a quick
            # task is untouched (`_submit_plan_draft`).
            _runner._submit_plan_draft(turn.state, turn.session, turn._ran_in)
            ft = asyncio.create_task(_runner._maybe_followups(turn.state, turn.session))
            turn.session._followups_task = ft
            turn.state._background_tasks.add(ft)
            ft.add_done_callback(turn.state._background_tasks.discard)
