"""A chat turn's fourth phase: the words its ending is said in (#4016).

Part of ``chat_runner.run_chat``, over its ``TurnRecord`` (`turn_state`)."""

from __future__ import annotations

import logging
import time

from personalclaw.acp.types import is_cancelled_stop
from personalclaw.answer_rules import over_limit_notice
from personalclaw.dashboard import chat_claims
from personalclaw.dashboard import chat_runner as _runner
from personalclaw.dashboard.chat_persistence import save_session_to_history
from personalclaw.dashboard.chat_session_map import (
    build_turn_telemetry,
    stamp_context_fed,
    stamp_finish_reason,
    stamp_model_substitution,
    stamp_turn_summary,
    stamp_turn_telemetry,
    summarize_session_turn,
    turn_answer,
)
from personalclaw.dashboard.chat_utils import _maybe_consolidate, context_parts_of, tools_said
from personalclaw.dashboard.turn_learning import _learn_from_turn
from personalclaw.dashboard.turn_state import TurnRecord
from personalclaw.hooks import HOOK_EVENT_STOP
from personalclaw.llm.events import is_length_stop
from personalclaw.own_words import sender_words
from personalclaw.security import redact_credentials, redact_exfiltration_urls

#: The runner's own logger: a line a phase writes is the runner's, as before the split.
logger = logging.getLogger("personalclaw.dashboard.chat_runner")


def say(turn: TurnRecord) -> None:
    """The answer said: its last part, the turn's line, its telemetry, the follow-ups offered."""
    if turn.assistant_text:
        turn.assistant_text += chat_claims.noted(turn.state, turn.session, turn.assistant_text)
        _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
    # Read the context measurement ONCE, here, and hand the same value to every
    # consumer: the persisted per-turn record below, the `context_usage` frame and
    # the live "Turn complete" line further down. Read twice, the persisted number
    # and the rendered number could disagree about the same turn.
    turn.pct = turn.client.context_usage_pct()
    # The "Turn complete" sentence, composed ONCE from the turn's numbers: the live
    # activity line below shows it, and the durable record carries it, so the turn's
    # details still say it after a reload. Both derived cache numbers come from
    # the shared primitives, and both helpers answer None rather than guessing: an
    # unpriced model has no saving to state, and a turn with no denominator has no hit
    # rate. The renderer keeps those Nones honest. The saving is priced at the rate the
    # turn's cost was.
    from personalclaw.routing.rates import cache_savings_usd
    from personalclaw.stats import cache_hit_pct

    turn._turn_line = _runner._turn_complete_line(
        events=turn._turn_event_count,
        tool_calls=turn._turn_tool_call_count,
        context_pct=turn.pct,
        served=_runner.served_model_phrase(turn._turn_model, turn._turn_chosen),
        input_tokens=turn._turn_input_tokens,
        output_tokens=turn._turn_output_tokens,
        cost_usd=turn._turn_cost_usd,
        priced=turn._turn_priced,
        cache_read_tokens=turn._turn_cache_read_tokens,
        cache_creation_tokens=turn._turn_cache_creation_tokens,
        cache_hit_pct=cache_hit_pct(
            cache_read_tokens=turn._turn_cache_read_tokens,
            cache_creation_tokens=turn._turn_cache_creation_tokens,
            input_tokens=turn._turn_input_tokens,
        ),
        cache_saved_usd=cache_savings_usd(
            turn._turn_provider,
            turn._turn_model,
            cache_read_tokens=turn._turn_cache_read_tokens,
            cache_creation_tokens=turn._turn_cache_creation_tokens,
            input_tokens=turn._turn_input_tokens,
            output_tokens=turn._turn_output_tokens,
        ),
    )
    # Durable per-turn telemetry. Stamped on the turn's last assistant
    # message BEFORE the save, because `save_session_to_history` rewrites the whole
    # transcript file from this buffer — a key added after it would be in-memory only
    # and would vanish on the next reload, which is exactly the gap this closes.
    # ``None`` when the turn reported no activity, which is also when no live line goes out.
    turn._turn_telemetry = build_turn_telemetry(
        input_tokens=turn._turn_input_tokens,
        output_tokens=turn._turn_output_tokens,
        cache_read_tokens=turn._turn_cache_read_tokens,
        cache_creation_tokens=turn._turn_cache_creation_tokens,
        cost_usd=turn._turn_cost_usd,
        priced=turn._turn_priced,
        duration_ms=(
            turn._turn_reported_duration_ms
            or int((time.monotonic() - turn._turn_started_at) * 1000)
        ),
        context_pct=turn.pct,
        events=turn._turn_event_count,
        tool_calls=turn._turn_tool_call_count,
        model=turn._turn_model,
        provider=turn._turn_provider,
        chosen=turn._turn_chosen,
        line=turn._turn_line,
        steps=turn._turn_steps,
    )
    stamp_turn_telemetry(turn.session, turn._turn_telemetry)
    stamp_context_fed(turn.session, turn._context_fed)
    # Durable per-turn summary LABEL, stamped in the same window and under the
    # same before-the-save constraint. Derived from the session buffer, which already
    # holds the whole turn at this point — the user row, every tool row and every
    # flushed assistant segment — so it needs no turn-scoped accumulator of its own.
    stamp_turn_summary(turn.session, summarize_session_turn(turn.session))
    # A reply cut at the model's output cap ends mid-sentence; the mark is what lets the
    # transcript say so instead of reading as the model trailing off.
    stamp_finish_reason(turn.session, turn._stop_reason)
    stamp_model_substitution(turn.session, turn._substitution_note)
    # Its model refused the tools this turn offered it: a loop's turn says so as it ends.
    tools_said(turn.state, turn.session, turn.client, said=turn._without_tools)
    # An answer that ran past its agent's own word limit says so under it (`answer_rules`); one
    # cut at the output cap is not the whole answer, and its own mark says so. A limit the
    # request sets counts whoever sent it (`sender_words`).
    if turn._answered and not (
        turn._unanswered or turn.is_slash or turn.session._last_turn_errored
    ):
        _over = over_limit_notice(
            turn.session.agent or "",
            turn.agent_system_prompt,
            turn_answer(turn.session),
            sender_words(turn._turn_row),
        )
        if _over and not is_length_stop(turn._stop_reason):
            turn.session.append("notice", _over, "msg msg-notice")
            turn.state.broadcast_ws(
                "chat_message", {"session": turn.session.key, "role": "notice", "content": _over}
            )
    # Save to history and trigger memory consolidation
    save_session_to_history(turn.state, turn.session)
    turn.session._prompt_busy_retries = 0
    turn.session._acp_pipe_death_retries = 0


async def told(turn: TurnRecord) -> None:
    """What the turn tells as it ends: a stop, the context it used, its telemetry, the
    lifecycle, the mirrored thread."""
    if is_cancelled_stop(turn._stop_reason):
        logger.info("Turn ended %s for session %s", turn._stop_reason, turn.session.key)
    else:
        _maybe_consolidate(turn.state, turn.session)
        _learn_from_turn(
            turn.state,
            turn.session,
            turn._turn_row,
            turn.assistant_text,
            turn._turn_tool_call_count,
            provider=turn.client,
            asked_for_by=turn.asked_for_by,
            steers=turn._steer_rows,
        )
    turn.state.sessions.check_context_usage(turn.session_key, turn.client)
    # ``pct`` was read above (once, before the save) — ``None`` when the provider
    # measured nothing, and the ring then shows no percentage — and goes out with the
    # window this turn was served with (a slash turn assembled nothing, so it asks now).
    turn.state.say_context_usage(
        turn.session,
        turn.pct,
        window=turn._window or await _runner.resolve_window(turn.model_label, serving=turn.client),
        parts=context_parts_of(turn.client),
    )
    if not is_cancelled_stop(turn._stop_reason):
        turn.state.sessions.record_success(turn.session_key)
    # Broadcast prompt stats for the activity viewer (the "Turn complete" line). Reads
    # the provider-neutral counts carried on the terminal complete event — populated
    # identically by the native loop and the ACP client — so both agent paths render
    # the same chip. The same sentence the durable record above carries.
    if turn._turn_telemetry is not None:
        turn.state.broadcast_ws(
            "activity_event",
            {
                "session": turn.session.key,
                "kind": "stats",
                "text": turn._turn_line,
                # The model that answered and how it was chosen, which the turn's chip and the
                # composer's Auto name (the same two `meta.turn_telemetry` keeps for a reload).
                "model": turn._turn_model,
                "chosen": turn._turn_chosen,
            },
        )
    _stop_text = redact_exfiltration_urls(turn.assistant_text[:500])[0]
    _stop_text = redact_credentials(_stop_text)[0]
    await turn._fire(HOOK_EVENT_STOP, _stop_text)

    # `PostResponse`: declared, selectable in the hook UI, fired by nothing until
    # now. It is NOT a duplicate of `Stop`, which fires here too: `Stop` carries the reply TEXT
    # (truncated + redacted) for a hook that reacts to content, while `PostResponse` carries the
    # turn's SHAPE — reply size and tool-call count — for a hook that meters activity. Two
    # events at one moment is the catalog's own distinction; collapsing them would silently
    # retire an event the UI still offers.
    from personalclaw.triggers.lifecycle_fire import fire as _fire_lifecycle
    from personalclaw.triggers.lifecycle_fire import post_response_payload

    await _fire_lifecycle(
        post_response_payload(
            session_key=turn.session.key,
            agent=getattr(turn.session, "agent", "") or "",
            reply_chars=len(turn.assistant_text or ""),
            tool_calls=turn._turn_tool_call_count,
        )
    )

    # ── Bidirectional sync: mirror response to the linked channel thread ──
    # Rendering (mrkdwn, OPTIONS blocks) is the channel's concern — delegate to
    # the active ChannelDelivery so the dashboard imports no channel code.
    if turn.assistant_text and turn._mirror_delivery and turn._mirror_thread and turn._mirror_chan:
        await _runner._mirror_the_answer(
            turn.state,
            turn.session,
            turn.session_key,
            turn._mirror_delivery,
            (turn._mirror_chan, turn._mirror_thread),
            turn.assistant_text,
        )
    elif turn.assistant_text:
        await _runner._tell_her_dm(
            turn.state, turn.session_key, turn._turn_row, turn.assistant_text
        )
