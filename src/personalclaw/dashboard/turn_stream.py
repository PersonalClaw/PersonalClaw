"""A chat turn's second phase: the runtime's events, each to its handler (#4016).

Part of ``chat_runner.run_chat``, over its ``TurnRecord`` (`turn_state`)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any, cast

from personalclaw.acp.types import EVENT_AGENT_SWITCHED, EVENT_CLEAR_STATUS, EVENT_COMPACTION_STATUS
from personalclaw.dashboard import chat_phase
from personalclaw.dashboard import chat_runner as _runner
from personalclaw.dashboard import running_turn, turn_deadline, turn_events, turn_permission
from personalclaw.dashboard.turn_state import Next, TurnRecord
from personalclaw.llm.base import (
    EVENT_COMPLETE,
    EVENT_PERMISSION_REQUEST,
    EVENT_TEXT_CHUNK,
    EVENT_THINKING_CHUNK,
    EVENT_TOOL_CALL,
    EVENT_TOOL_CALL_UPDATE,
    EVENT_TOOL_RESULT,
)
from personalclaw.llm.events import (
    EVENT_CARRIED_ON,
    EVENT_MODEL_SUBSTITUTION,
    EVENT_RETRYING,
    EVENT_STEER,
)
from personalclaw.security import redact_credentials, redact_exfiltration_urls

#: The runner's own logger: a line a phase writes is the runner's, as before the split.
logger = logging.getLogger("personalclaw.dashboard.chat_runner")


async def stream(turn: TurnRecord) -> None:
    """The runtime's events, each to what the turn does with its kind, until its model's answer has
    ended, however it ends."""
    try:
        await _each_event(turn)
    finally:
        chat_phase.model_answered(turn.state, turn.session)


async def _each_event(turn: TurnRecord) -> None:
    # run_chat hands the turn its stream just before this phase.
    async for event in cast("AsyncIterator[Any]", turn._turn_events):
        # Security: tool_call_id originates from LLM — redact before any use
        if hasattr(event, "tool_call_id") and event.tool_call_id:
            _tcid, _ = redact_exfiltration_urls(event.tool_call_id)
            _tcid, _ = redact_credentials(_tcid)
            event.tool_call_id = _tcid
        # What a bounded turn shows of its work starts its quiet clock again (`turn_deadline`).
        turn_deadline.saw(event.kind, str(getattr(event, "tool_call_id", "") or ""))
        # ...and is its latest step, which its phase frames carry (`chat_phase`).
        chat_phase.touch(turn.state, turn.session)

        # A refusal covers the requests the agent had already sent when it was decided, which
        # wait right behind it in the stream. Anything else the agent reports first (the
        # refused call's result, the next call's card, a word of text) means it has the
        # answer, so the next call it makes is asked about again. Read as the refusal check
        # below reads it: a session with no `_batch_rejected` has refused nothing.
        if (
            getattr(turn.session, "_batch_rejected", "") in _runner._REFUSALS_OF_ONE_BATCH
            and event.kind != EVENT_PERMISSION_REQUEST
        ):
            turn.session._batch_rejected = ""

        if event.kind == EVENT_TEXT_CHUNK:
            turn_events.on_text(turn, event)
        elif event.kind == EVENT_THINKING_CHUNK:
            turn_events.on_thinking(turn, event)
        elif event.kind == EVENT_TOOL_CALL:
            await turn_events.on_call(turn, event)
        elif event.kind == EVENT_TOOL_CALL_UPDATE:
            turn_events.on_call_update(turn, event)
        elif event.kind == EVENT_TOOL_RESULT:
            await turn_events.on_call_result(turn, event)
        elif event.kind == EVENT_PERMISSION_REQUEST:
            _next = await turn_permission.on_permission(turn, event)
            if _next is Next.CONTINUE:
                continue
        elif event.kind == EVENT_COMPACTION_STATUS:
            await turn_events.on_compaction(turn, event)
        elif event.kind == EVENT_CLEAR_STATUS:
            turn_events.on_clear(turn, event)
        elif event.kind == EVENT_MODEL_SUBSTITUTION:
            turn_events.on_model_substitution(turn, event)
        elif event.kind == EVENT_RETRYING:
            turn_events.on_retrying(turn, event)
        elif event.kind == EVENT_CARRIED_ON:
            turn_events.on_carried_on(turn, event)
        elif event.kind == EVENT_STEER:  # her message, below what it said so far (take_steer)
            if turn.assistant_text:
                _runner._flush_segment(turn.state, turn.session, turn.assistant_text)
                turn.assistant_text = ""
            turn._steer_rows.append(running_turn.take_steer(turn.state, turn.session, event.text))
        elif event.kind == EVENT_AGENT_SWITCHED:
            turn_events.on_agent_switched(turn, event)
        elif event.kind == EVENT_COMPLETE:
            _next = turn_events.on_complete(turn, event)
            if _next is Next.BREAK:
                break
