"""A chat turn's third phase: the outcome, and the calls it left open (#4016).

Part of ``chat_runner.run_chat``, over its ``TurnRecord`` (`turn_state`)."""

from __future__ import annotations

import logging
from typing import Any

from personalclaw.dashboard import chat_runner as _runner
from personalclaw.dashboard import turn_endings
from personalclaw.dashboard.chat_session_map import stamp_cut_off
from personalclaw.dashboard.chat_utils import (
    LOOP_WORK_APPS,
    _say_compaction_notice,
    context_parts_of,
)
from personalclaw.dashboard.turn_state import Next, TurnRecord
from personalclaw.guardrails.failure import answer_cut_off, budget_refusal
from personalclaw.hooks import HOOK_EVENT_ERROR
from personalclaw.llm_helpers import humanize_provider_error
from personalclaw.security import redact_credentials, redact_exfiltration_urls

#: The runner's own logger: a line a phase writes is the runner's, as before the split.
logger = logging.getLogger("personalclaw.dashboard.chat_runner")


async def settle(turn: TurnRecord) -> Next:
    """The outcome the stream left: the runtime's stop note, an error stop, a `/compact` that
    compacted nothing."""
    # The runtime ended the turn itself and said why (the loop breaker's sentence): shown
    # where the turn stopped, after the answer streamed so far, which stays. Without it a
    # breaker stop read as a turn that simply ended. It is an ERRORED turn, like every turn
    # refused its work: a loop reading the flag must not advance on an answer never given.
    if turn._runtime_stop_note:
        if turn.assistant_text:
            _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
            turn.assistant_text = ""
        turn.session.append("error", turn._runtime_stop_note, "msg msg-err")
        turn.state.broadcast_ws(
            "chat_message",
            {"session": turn.session.key, "role": "error", "content": turn._runtime_stop_note},
        )
        turn.session._last_turn_errored = True

    # Agent process died mid-turn: re-queue message for automatic retry
    # (mirrors AcpProcessDied handling). Eager reconnect in the provider
    # restores MCPs in background; re-queue ensures the user's message
    # is not silently dropped.
    if turn._stop_reason and turn._stop_reason.startswith("error:"):
        _rc = getattr(turn.client, "exit_code", None)
        _rc_suffix = f" (exit {_rc})" if _rc is not None else ""
        # The answer streamed before the process died was on screen: keep it, ahead
        # of the error that explains why it stops.
        if turn.assistant_text:
            _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
            turn.assistant_text = ""
        if _was_stopped(turn):
            return Next.RETURN

        def _emit_error(msg: str) -> None:
            turn.session.append("error", msg, "msg msg-err")
            turn.state.broadcast_ws(
                "chat_message",
                {"session": turn.session.key, "role": "error", "content": msg},
            )

        # A re-queued retry is not the end of the turn; the branches that give up are. A turn
        # that made calls is not sent again on its own: that could make them again.
        if turn._prompt_depth == 0 and turn._steps_made():
            _emit_error(turn_endings.lost_after_steps_notice(turn._turn_agent, turn._steps_made()))
            turn.session._last_turn_errored = True
        elif turn._prompt_depth == 0 and _losses(turn) < 3:
            turn.session._acp_pipe_death_retries += 1
            turn._send_again()
            _emit_error(turn_endings.sent_again_notice(turn._turn_agent, detail=_rc_suffix))
            turn._say_resent(_losses(turn))
        elif turn._prompt_depth == 0:
            _emit_error(
                turn_endings.lost_on_every_try_notice(
                    turn._turn_agent, asked_by_person=turn._asked_by_person, detail=_rc_suffix
                )
            )
            turn.session._last_turn_errored = True
            _count_from_none(turn)
        else:
            _emit_error(f"⟳ Connection lost{_rc_suffix} — please retry.")
            turn.session._last_turn_errored = True
        return Next.RETURN

    # /compact acknowledged but compaction deferred — send a lightweight
    # follow-up to trigger the actual compaction so the user doesn't have to.
    logger.debug(
        "Compaction check: first_word=%r saw_compaction=%s slash_substituted=%s",
        turn.first_word,
        turn.saw_compaction,
        turn.slash_substituted,
    )
    if turn.first_word == "/compact" and not turn.saw_compaction and not turn.slash_substituted:
        # Clear ACP agent's streamed "Compacting conversation..." text
        turn.session.discard_stream()
        turn.assistant_text = ""
        # A segment boundary, not the turn's end: the compaction result below is still this
        # turn, and a `chat_done` here settled the page (and told a screen reader the answer
        # was complete) for up to 120 s of waiting.
        _runner._segment_ended(turn.state, turn.session)
        # Tell frontend to show compacting state and disable input
        logger.info("Deferred compaction: waiting for compaction result")
        turn.state.broadcast_ws(
            "chat_message",
            {"session": turn.session.key, "role": "compacting", "content": ""},
        )
        # ACP agent fires compaction asynchronously after EVENT_COMPLETE —
        # just wait for the result without sending another prompt.
        compaction_result = await turn.client.wait_for_compaction(timeout=120.0)
        logger.info("Deferred compaction result: %s", compaction_result)
        if compaction_result["type"] == "completed":
            summary, _ = redact_credentials(compaction_result.get("summary", ""))
            summary, _ = redact_exfiltration_urls(summary)
            msg = f"Conversation compacted: {summary}" if summary else "Conversation compacted."
        elif compaction_result["type"] == "failed":
            msg = "Compaction failed."
        else:
            msg = "Compaction timed out."
        await _say_compaction_notice(turn.state, turn.session, msg)
        # Update context usage after compaction
        turn.state.say_context_usage(
            turn.session, turn.client.context_usage_pct(), parts=context_parts_of(turn.client)
        )
    return Next.NEXT


def unanswered(turn: TurnRecord) -> Next:
    """A turn that ended with no answer, said to have none."""
    # ── A turn that wrote no reply ──────────────────────────────────────
    # A BLANK turn (no text AND no tool calls) that is not a benign no-op
    # self-corrects: silently re-queue once; only a SECOND consecutive blank
    # surfaces a card. Benign no-ops that legitimately produce no final text
    # are excluded — user cancel, a slash command, a compaction/clear/agent-switch
    # turn (each appends its own status line). The silent retry re-queues the
    # same prompt at the head of the queue; usage for the blank turn was already
    # recorded at EVENT_COMPLETE, and the retry is a fresh turn, so nothing is
    # double-counted. A turn that RAN STEPS and wrote nothing after the last one
    # is never resent, which would run every step again: a native runtime has
    # already asked its model once for the reply (`owed_reply.ANSWER_OWED_NOTE`), so
    # the turn ends in the error that says it has no answer, where Retry is.
    # A loop's worker and planner own a dedicated re-prompt loop (gateway _fire,
    # the planner's nudge cycles), so this handling stands aside for them — two
    # retry mechanisms on the same turn would compete.
    turn._unanswered = turn_endings.unanswered_turn(
        wrote_text=turn._turn_wrote_text,
        stop_reason=turn._stop_reason,
        saw_compaction=turn.saw_compaction,
        needs_session_reset=turn.needs_session_reset,
        is_slash=turn.is_slash,
        tool_call_count=turn._turn_tool_call_count,
        is_loop=getattr(turn.session, "_app", "") in LOOP_WORK_APPS,
    )
    if turn._unanswered:
        # Whatever streamed was whitespace: no answer to keep. Left in, it would settle
        # as the turn's reply behind the notice, and a Retry would anchor on it.
        turn.session.discard_stream()
        turn.assistant_text = ""
    # Ended after her Deny, or saying why itself: said why, never resent (`turn_endings`).
    if turn._unanswered and (
        turn._deny_note or turn._unanswered == turn_endings.UNANSWERED_SAYS_WHY
    ):
        turn.session._empty_response_retries = 0
        turn._why = turn._deny_note or turn_endings.wrote_nothing(
            turn._stop_reason, turn._turn_agent, turn._output_cap
        )
        turn._deny_ending = turn._deny_note
        turn_endings.say_the_turn_has_no_answer(turn.state, turn.session, turn._why)
    elif turn._unanswered == turn_endings.UNANSWERED_BLANK:
        if turn._prompt_depth == 0 and turn.session._empty_response_retries == 0:
            # First empty → silently re-queue the same prompt. The finally
            # block drains the queue (FIFO re-dispatch), same as the error
            # paths; no card, no history write (nothing was appended).
            turn.session._empty_response_retries += 1
            logger.info(
                "Empty assistant turn for session %s — silently re-queuing once",
                turn.session.key,
            )
            turn._send_again()
            return Next.RETURN
        elif turn.session._empty_response_retries >= 1:
            # Second consecutive empty → surface the card and reset the streak.
            turn.session._empty_response_retries = 0
            turn_endings.say_the_turn_has_no_answer(
                turn.state,
                turn.session,
                turn_endings.no_answer_notice(0, asked_by_person=turn._asked_by_person),
            )
            return Next.RETURN
    else:
        # Any other turn clears the consecutive-blank streak.
        turn.session._empty_response_retries = 0
    if turn._unanswered == turn_endings.UNANSWERED_AFTER_STEPS and not turn._deny_note:
        turn_endings.say_the_turn_has_no_answer(
            turn.state,
            turn.session,
            turn_endings.no_answer_notice(
                turn._turn_tool_call_count, asked_by_person=turn._asked_by_person
            ),
        )
        logger.warning(
            "Turn for session %s ended with no answer after %d tool call(s)",
            turn.session.key,
            turn._turn_tool_call_count,
        )
    return Next.NEXT


def _losses(turn: TurnRecord) -> int:
    """How many tries of the turn's message were lost, its agent gone or busy all along: a message
    has the same tries whichever of the two it meets, and in whatever order."""
    return turn.session._acp_pipe_death_retries + turn.session._prompt_busy_retries


def _send_again_or_give_up(turn: TurnRecord, *, busy: bool = False) -> None:
    """After a try lost before any step, its agent gone or still *busy*: send the message again and
    say so in the chat and as the turn's phase, or end the turn once it was sent as often as it may
    be. A turn that did make a call is never sent again here either."""
    if turn._steps_made() or _losses(turn) > 3:
        _give_up(turn, busy=busy)
    else:
        turn._send_again()
        said = turn_endings.sent_again_notice(turn._turn_agent, busy=busy)
        turn.session.append("error", said, "msg msg-err")
        turn._say_resent(_losses(turn), busy=busy)


def _give_up(turn: TurnRecord, *, busy: bool = False) -> None:
    """End the turn, whose message was sent again as often as it may be, in the error that says
    what happened and what to do."""
    said = turn_endings.lost_on_every_try_notice(
        turn._turn_agent, asked_by_person=turn._asked_by_person, busy=busy
    )
    turn.session.append("error", said, "msg msg-err")
    turn.session._last_turn_errored = True
    _count_from_none(turn)


def _count_from_none(turn: TurnRecord) -> None:
    """The turn gave up on its message: the next one sent in the chat has every try of its own, as
    after a turn that was answered."""
    turn.session._acp_pipe_death_retries = turn.session._prompt_busy_retries = 0


def _was_stopped(turn: TurnRecord) -> bool:
    """Whether a Stop was asked of the turn that failed: it stopped, which the chat says, so there
    is no error to say beside it, and its message is never sent again."""
    if not turn.session._stop_asked:
        return False
    logger.info("The turn of session %s failed after the stop asked of it", turn.session.key)
    return True


def on_process_died(turn: TurnRecord, exc: Any) -> None:
    """The runtime's process died under the turn."""
    logger.warning("ACP process died in session %s: %s — resetting session", turn.session.key, exc)
    turn.needs_session_reset = True
    if turn.assistant_text:
        _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
    if _was_stopped(turn):
        return
    if turn._prompt_depth == 0 and turn._steps_made():
        # It made calls before it was lost: sent again, it could make them again.
        turn_endings.say_the_turn_has_no_answer(
            turn.state,
            turn.session,
            turn_endings.lost_after_steps_notice(turn._turn_agent, turn._steps_made()),
        )
    elif turn._prompt_depth == 0:
        turn.session._acp_pipe_death_retries += 1
        _send_again_or_give_up(turn)
    else:
        turn.session.append("error", "⟳ Connection lost — please retry.", "msg msg-err")
        turn.session._last_turn_errored = True


def on_busy_exhausted(turn: TurnRecord) -> None:
    """The runtime stayed busy through every retry of the prompt."""
    # Provider was killed after prompt-busy retries exhausted — reset + re-queue.
    logger.info(
        "Prompt busy exhausted in session %s — resetting session and re-queuing", turn.session.key
    )
    turn.needs_session_reset = True  # checked in finally block
    if turn.assistant_text:
        _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
    if _was_stopped(turn):
        return
    if turn._prompt_depth == 0 and turn._steps_made():
        # It made calls before its runtime was killed: sent again, it could make them again.
        turn_endings.say_the_turn_has_no_answer(
            turn.state,
            turn.session,
            turn_endings.lost_after_steps_notice(turn._turn_agent, turn._steps_made()),
        )
    elif turn._prompt_depth == 0:
        turn.session._prompt_busy_retries += 1
        _send_again_or_give_up(turn, busy=True)
    else:
        turn.session.append("error", "⟳ Connection lost — please retry.", "msg msg-err")
        turn.session._last_turn_errored = True


async def on_acp_error(turn: TurnRecord, exc: Any) -> None:
    """The agent CLI answered with an error."""
    logger.warning("ACP error in session %s: %s", turn.session.key, exc)
    _msg = str(exc)
    # Retry-eligible transients:
    #   - "already in progress": prompt busy (ACP agent side)
    #   - "process exited" / "not running": ACP subprocess died, need cold-start
    # For both: reset the session and re-queue the message so auto-nudges
    # (and dashboard messages) get executed on a fresh provider instead of
    # surfacing a bare error card with no work done.
    _retry_eligible = (
        "already in progress" in _msg or "process exited" in _msg or "not running" in _msg
    )
    if _retry_eligible:
        logger.info(
            "ACP transient (%s) in session %s — resetting session%s",
            _msg[:80],
            turn.session.key,
            " and re-queuing" if turn._prompt_depth == 0 else "",
        )
        turn.needs_session_reset = True  # checked in finally block
        if turn.assistant_text:
            _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
        if _was_stopped(turn):
            return
        if turn._prompt_depth == 0 and turn._steps_made():
            turn_endings.say_the_turn_has_no_answer(
                turn.state,
                turn.session,
                turn_endings.lost_after_steps_notice(turn._turn_agent, turn._steps_made()),
            )
        elif turn._prompt_depth == 0:
            turn.session._prompt_busy_retries += 1
            _send_again_or_give_up(turn, busy="already in progress" in _msg)
        else:
            turn.session.append("error", "⟳ Connection lost — please retry.", "msg msg-err")
            turn.session._last_turn_errored = True
    else:
        if turn.assistant_text:
            _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
        if _was_stopped(turn):
            return
        turn._err_text, _ = redact_exfiltration_urls(humanize_provider_error(exc))
        turn._err_text, _ = redact_credentials(turn._err_text)
        turn.session.append(
            "error",
            turn._err_text,
            "msg msg-err",
        )
        turn.session._last_turn_errored = True
        # The `Error` lifecycle hook once fired ZERO times across two sweeps (kiro,
        # claude-code) despite real, user-visible ACP failures. Measured
        # cause: `HOOK_EVENT_ERROR` had exactly ONE fire site — the generic `except Exception`
        # below — so every `AcpError`, i.e. the entire error class an ACP session can raise,
        # terminated here with an error card and no hook. An `Error` hook on an ACP chat was a
        # control that could never fire. Same text the user sees, so a policy hook observes the
        # failure the human observed.
        await turn._fire(HOOK_EVENT_ERROR, turn._err_text)


async def on_error(turn: TurnRecord, exc: Any) -> None:
    """The turn failed."""
    _runner._log_turn_failure(turn.session.key, exc)
    # The model's answer was cut off: what arrived is kept, marked as the part it is, and the
    # error row records whose stream it was and what never came.
    _cut = answer_cut_off(exc)
    if turn.assistant_text:
        _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
        if _cut is not None and not turn.session._stop_asked:
            stamp_cut_off(turn.session)
    if _was_stopped(turn):
        return
    turn._err_text, _ = redact_exfiltration_urls(humanize_provider_error(exc))
    turn._err_text, _ = redact_credentials(turn._err_text)
    turn.session._last_turn_refusal = _cap = budget_refusal(exc)  # a known ending, not a crash
    _err_meta = _cap.chat_meta() if _cap else (_cut.chat_meta() if _cut else None)
    turn.session.append("error", turn._err_text, "msg msg-err", meta=_err_meta)
    # Definitive turn-outcome flag (the last message isn't a reliable signal:
    # the finally block below appends more — queued re-dispatch etc.). Read
    # by the autonudge re-arm and the gateway goal-loop done-callback.
    turn.session._last_turn_errored = True
    await turn._fire(HOOK_EVENT_ERROR, turn._err_text)
    await turn.state.sessions.record_failure(turn.session_key)
