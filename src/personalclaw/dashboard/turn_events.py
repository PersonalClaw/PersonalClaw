"""What a chat turn does with each kind of event its runtime streams (#4016).

Called by `turn_stream`, over the turn's ``TurnRecord`` (`turn_state`)."""

from __future__ import annotations

import logging
from typing import Any

from personalclaw import approval_grants, auto_denials
from personalclaw.acp import ungated as acp_ungated
from personalclaw.acp.types import STOP_REASON_END_TURN, is_cancelled_stop
from personalclaw.audit_subject import log_title
from personalclaw.dashboard import chat_phase, chat_questions
from personalclaw.dashboard import chat_runner as _runner
from personalclaw.dashboard import turn_endings
from personalclaw.dashboard.chat_utils import (
    LOOP_BREAKER_ACTIVITY_KIND,
    MODEL_SUBSTITUTION_ACTIVITY_KIND,
    _agent_label,
    _broadcast_compaction_result,
    strip_status_sentinel,
)
from personalclaw.dashboard.file_changes import _capture_declared_file_change, _capture_file_change
from personalclaw.dashboard.state import resolve_effective_risk, tool_input_to_str
from personalclaw.dashboard.step_notes import REFUSED_BY, REFUSED_RULE, note_on_call
from personalclaw.dashboard.turn_state import Next, TurnRecord
from personalclaw.dashboard.ungated_calls import report_ungated_call
from personalclaw.guardrails.loop_breaker import (
    WARN_THRESHOLD,
    only_reads,
    params_key,
    result_digest,
    seen_failing,
    seen_looping,
)
from personalclaw.hooks import HOOK_EVENT_POST_TOOL_USE, fire_tool_hooks
from personalclaw.llm.events import (
    COMPACTION_AUTOMATIC,
    TOOL_META_APPROVAL_WAIVED,
    TOOL_META_AUTO_DENIED,
    TOOL_META_REFUSED_BY,
    TOOL_META_REFUSED_RULE,
    is_length_stop,
    is_refusal_stop,
    refusal_audit,
    unasked_outcome,
    unasked_reason,
)
from personalclaw.llm_helpers import humanize_provider_error
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.sel import sel_log_async
from personalclaw.stats import Stats

#: The runner's own logger: a line a phase writes is the runner's, as before the split.
logger = logging.getLogger("personalclaw.dashboard.chat_runner")


def on_text(turn: TurnRecord, event: Any) -> None:
    """A chunk of the answer: shown, and kept."""
    # If we just exited a tool group, finalize the streaming
    # message so post-tool text starts a fresh message.
    if turn.in_tool_group:
        if turn.assistant_text:
            _runner._flush_segment(turn.state, turn.session, turn.assistant_text)
            turn.assistant_text = ""
        else:
            # No accumulated text, but still tell frontend to
            # finalize any streaming message before tools.
            _runner._segment_ended(turn.state, turn.session)
        # Fallback: text after tools means all preceding tools
        # are complete — mark any that weren't already marked
        # (e.g. tools with no output).
        for turn.m in reversed(turn.session.messages):
            if turn.m.get("role") == "tool" and not turn.m.get("meta", {}).get("done"):
                turn.m.setdefault("meta", {})["done"] = True
                tcid = turn.m.get("meta", {}).get("tool_call_id", "")
                if tcid:
                    turn.state.broadcast_ws(
                        "tool_result",
                        {"session": turn.session.key, "tool_call_id": tcid, "output": ""},
                    )
            elif turn.m.get("role") not in ("tool", "permission"):
                break
    turn.in_tool_group = False
    # Its answer streams: said once, on the first word after any other step.
    chat_phase.writing(turn.state, turn.session)
    safe_chunk, _ = redact_exfiltration_urls(event.text)
    safe_chunk, _ = redact_credentials(safe_chunk)
    turn.assistant_text += safe_chunk
    turn._turn_wrote_text = turn._turn_wrote_text or bool(safe_chunk.strip())
    # Grows the ONE streaming entry for this answer — never a row per chunk.
    turn.session.stream_chunk(safe_chunk)
    # Push chunk to WS clients (HTTP SSE reader drains from session._pending).
    # Grown and stamped in this one synchronous step, so a session-detail
    # snapshot's `stream_seq` is an exact resume point (see next_stream_seq).
    turn.state.broadcast_ws(
        "chat_chunk",
        {"session": turn.session.key, "content": safe_chunk, "seq": turn.state.next_stream_seq()},
    )


def on_thinking(turn: TurnRecord, event: Any) -> None:
    """A chunk of the runtime's thinking: shown."""
    # Thinking content is not included in the main response text.
    # Broadcast as a separate WS event for frontend rendering.
    # Per-chunk redaction is best-effort (patterns spanning chunks
    # could be missed); the channel handler applies full-text
    # redaction on the accumulated result before posting.
    # This matches chat_chunk which also broadcasts raw text.
    safe_text, exfil_warnings = redact_exfiltration_urls(event.text)
    for w in exfil_warnings:
        logger.warning("Exfiltration URL redacted in thinking: %s", w)
    safe_text, cred_warnings = redact_credentials(safe_text)
    for w in cred_warnings:
        logger.warning("Credential redacted in thinking: %s", w)
    # Stamped like a chunk, so a page that read the chat again skips thinking from
    # before its snapshot rather than drawing it below the answer that came after.
    turn.state.broadcast_ws(
        "chat_thinking",
        {"session": turn.session.key, "content": safe_text, "seq": turn.state.next_stream_seq()},
    )


async def mirror_call(turn: TurnRecord, event: Any) -> None:
    """A call, said in the thread the turn is mirrored to."""
    # Mirror the call to the linked channel's stream: a line of its own, in progress
    # until the call ends. The line before it is not marked done here — it ends the way
    # its own call does (`_end_mirror_line`).
    if turn._mirror_stream_ts and turn._mirror_delivery:
        try:
            turn._mirror_task_counter += 1
            _task_id = f"tool_{turn._mirror_task_counter}"
            _task_title = event.tool_purpose or turn._title
            _task_title, _ = redact_exfiltration_urls(_task_title)
            _task_title, _ = redact_credentials(_task_title)
            _task_title = _task_title[:75]
            _ended = turn._ended_unshown.pop(event.tool_call_id or "", "")
            if not _ended:
                turn._mirror_lines[event.tool_call_id or _task_id] = (_task_id, _task_title)
            await turn._mirror_delivery.append_stream_task(
                turn._mirror_chan,
                turn._mirror_stream_ts,
                _task_id,
                _task_title,
                _ended or "in_progress",
            )
        except Exception:
            logger.debug("Mirror tool task failed", exc_info=True)


async def on_call(turn: TurnRecord, event: Any) -> None:
    """A call the runtime makes: shown, kept in the turn's ledgers, and its hooks fired."""
    # Flush pre-tool text silently (no broadcast) so it persists,
    # but keep the streaming message in place for correct tool ordering.
    if not turn.in_tool_group and turn.assistant_text:
        _runner._flush_segment(turn.state, turn.session, turn.assistant_text, broadcast=False)
        turn.assistant_text = ""
    turn.in_tool_group = True
    # Broadcast for real-time visibility and persist
    turn._title, _ = redact_exfiltration_urls(event.title)
    turn._title, _ = redact_credentials(turn._title)
    _kind, _ = redact_exfiltration_urls(event.tool_kind)
    _kind, _ = redact_credentials(_kind)
    # Compute the redacted+capped purpose and input ONCE, reuse for both
    # the live broadcast and the persisted meta — inline tool details
    # must survive reload, so input lands on the tool message's meta, not
    # just the volatile toolLog. tool_input is Any (dict for native, str
    # for ACP) → tool_input_to_str coerces before slicing.
    turn._purpose = redact_credentials(
        redact_exfiltration_urls((event.tool_purpose or "")[:200])[0]
    )[0]
    _input_preview = redact_credentials(
        redact_exfiltration_urls(tool_input_to_str(event.tool_input)[:4000])[0]
    )[0]
    # Structured input object for schema-driven field rendering.
    # Redacted per-value, bounded. The native runtime
    # puts its dict straight into `tool_input`; an ACP frame carries the
    # pretty-printed string there and the object beside it in
    # `tool_input_obj` (before that field
    # existed this call was handed a `str`, returned None, and every ACP
    # card fell back to the flat preview). Still None when neither shape is
    # a dict, so the string-preview fallback is unchanged.
    _input_obj = _runner._redact_tool_input_obj(
        event.tool_input_obj if event.tool_input_obj is not None else event.tool_input
    )
    # Loop-breaker identity for an ACP call. Keyed off the
    # UNREDACTED title + input: the breaker only ever compares keys to
    # each other, never renders them, and redaction is lossy enough
    # (two different secrets both become "***") to merge genuinely
    # distinct calls into one bucket.
    if turn._acp_cli and event.tool_call_id:
        turn._acp_tool_keys[event.tool_call_id] = params_key(
            event.title, tool_input_to_str(event.tool_input)
        )
        turn._acp_tool_reads[event.tool_call_id] = only_reads(
            event.title, event.tool_kind, event.tool_input
        )
    turn.state.broadcast_ws(
        "tool_call",
        {
            "session": turn.session.key,
            "tool": turn._title,
            "kind": _kind,
            "tool_call_id": event.tool_call_id,
            "purpose": turn._purpose,
            "input_preview": _input_preview,
            "input": _input_obj,
        },
    )
    # The step it is: a search, a plan, or the tool its card names (`work_phase`).
    chat_phase.step(turn.state, turn.session, turn._title, _kind)
    _risk = resolve_effective_risk(
        getattr(event, "risk_level", "") or "",
        event.title,
        event.tool_kind,
        event.tool_input,
    )
    turn.session.append(
        "tool",
        turn._title,
        "msg msg-tool",
        meta=(
            {
                "tool_call_id": event.tool_call_id,
                "purpose": turn._purpose,
                "input": _input_preview,
                **({"input_obj": _input_obj} if _input_obj is not None else {}),
                # The DECLARED tool kind, persisted. `_kind` was computed above
                # and broadcast on the live `tool_call` WS frame, but never
                # written here — so
                # the kind read absent on every persisted ACP tool row while
                # the live socket carried it, which is the `tool_kind: null`
                # of `acp-parity.md`'s re-drive sitting in the SAME row as a
                # populated `input`: the two are computed a few lines apart
                # and only one of them was written.
                # The consequence is on screen after a reload, not during
                # the turn: `iconForTool` resolves an ACP card's icon from
                # the declared kind (`toolRenderers/native.tsx` `_BY_KIND`)
                # and falls back to a keyword regex over the CLI's prose
                # title when it is absent — which is how an honestly-titled
                # provider ends up worse off than a mislabelled one.
                # Spelled `kind`, matching the live WS key the frontend
                # already reads, so the two representations of one fact
                # cannot drift. Omitted when empty: the native runtime
                # declares no kind, and a persisted `""` would claim it
                # declared an empty one. `"unknown"` IS kept — that is the
                # decoder's own placeholder for "this frame declared none"
                # and absence must stay representable.
                **({"kind": _kind} if _kind else {}),
                # As decided at call time, never recomputed: the effective risk,
                # and `read` exactly when `task_modes.reads_only` held (§3.3).
                "risk": _risk,
                "effect": "read" if _risk == "safe" else "write",
            }
            if event.tool_call_id
            else None
        ),
    )
    # Snapshot before/after for a write tool so file-change chips
    # can render below the assistant message at turn end.
    _capture_file_change(turn.session, event.title, event.tool_input)
    # …and the same chip from a backend that DECLARED the edit instead of
    # leaving it to be inferred. Both paths are live: an ACP
    # CLI may put its `diff` block on the opening frame or on the update.
    _capture_declared_file_change(turn.session, event.file_change)
    # A question the call puts to her (`owner_questions`): PersonalClaw's own tool's
    # attaches to this call; another runtime's she cannot answer here is shown so.
    chat_questions.on_tool_call(turn.state, turn.session, turn.client, event)
    if event.tool_call_id:
        # Carried to the call's ONE audit row, written where it is decided — never
        # here. This card arrives before any gate runs (the native loop yields it and
        # only then checks the deny-list, the task mode and the approval), so a row
        # written here claimed a decision nobody had made
        # (`llm.events.unasked_outcome`).
        turn._call_risk[event.tool_call_id] = _risk
    # Fire PreToolUse hooks for auto-approved tools.
    # NOTE: For EVENT_TOOL_CALL, hooks are informational only - the tool
    # is already running (auto-approved by ACP agent). Hook results cannot
    # block execution. Hook scripts can log, audit, or trigger side effects.
    turn._raw = event.title or ""
    if turn._raw.startswith("Running: "):
        turn._raw = turn._raw[9:]
    turn._calls_made.add(str(event.tool_call_id or f"call-{len(turn._calls_made)}"))
    if event.tool_call_id:
        turn._pending_tools[event.tool_call_id] = turn._raw
        # How the call was made, for the note its result may settle (a call the
        # runtime ran without asking, `TOOL_META_APPROVAL_WAIVED`).
        turn._call_inputs[event.tool_call_id] = (event.title or "", event.tool_input)
    # Provisionally an UNGATED call: an ACP tool_call frame
    # arrives before any session/request_permission for the same id, so we
    # register it here and clear it the moment the host gate sees that id.
    # Whatever is still registered when the result lands ran without the
    # host ever being asked. Scoped to ACP: the native runtime gates
    # in-loop BEFORE approval, so its auto-approved tools legitimately
    # never reach the chat_runner gate.
    if turn._acp_cli and event.tool_call_id and event.tool_call_id not in turn._gated_tool_calls:
        turn._ungated_candidates[event.tool_call_id] = (
            event.title or "",
            event.tool_kind or "",
            tool_input_to_str(event.tool_input)[:2000],
            event.risk_level or "",
        )
    await fire_tool_hooks(
        turn.state._hook_store,
        event.title,
        tool_input_to_str(event.tool_input),
        cwd=_runner.hook_folder_of(turn.session),
    )
    await mirror_call(turn, event)


def on_call_update(turn: TurnRecord, event: Any) -> None:
    """A call's update: its input and title, on the row that shows it."""
    # Resolved input / refined summary for a tool whose initial
    # tool_call frame was empty (agents stream args in a later
    # frame). Refine the EXISTING card in place — no new message,
    # no re-fire of hooks/SEL/mirror — and re-broadcast so live and
    # reloaded clients both show the args. tool_input is already a
    # str on the ACP path; coerce defensively.
    #
    # The update's title is a refined SUMMARY (the command, the file
    # +range, …), NOT the tool name — so it lands on a separate
    # `detail` field and the stable tool NAME in `content` is kept,
    # so cards stay scannable when many tools are in play.
    if event.tool_call_id:
        # Refine the breaker key now that the real arguments arrived
        # — see _acp_tool_keys. Only when the update
        # actually carries input, so an args-less refinement frame can't
        # erase a key the first frame got right.
        if turn._acp_cli and event.tool_input:
            _prior = turn._acp_tool_keys.get(event.tool_call_id, "")
            _name = _prior.split(":", 1)[0] if _prior else event.title
            turn._acp_tool_keys[event.tool_call_id] = params_key(
                _name, tool_input_to_str(event.tool_input)
            )
            turn._acp_tool_reads[event.tool_call_id] = only_reads(
                _name, event.tool_kind, event.tool_input
            )
        # A file edit the frame DECLARED (ACP diff content
        # block) becomes a chip from the declaration alone — no name set, no
        # path resolution, no disk read, which is what makes it work for a
        # CLI whose edit tool the host has never heard of.
        _capture_declared_file_change(turn.session, event.file_change)
        chat_questions.on_tool_call_update(turn.state, turn.session, turn.client, event)
        _u_input = redact_credentials(
            redact_exfiltration_urls(tool_input_to_str(event.tool_input)[:4000])[0]
        )[0]
        _u_input_obj = _runner._redact_tool_input_obj(event.tool_input_obj)
        _u_detail = ""
        if event.title:
            _u_detail, _ = redact_exfiltration_urls(event.title)
            _u_detail, _ = redact_credentials(_u_detail)
        for turn.m in reversed(turn.session.messages):
            if (
                turn.m.get("role") == "tool"
                and turn.m.get("meta", {}).get("tool_call_id") == event.tool_call_id
            ):
                turn._meta = turn.m.setdefault("meta", {})
                _runner._keep_input(turn._meta, _u_input, _u_input_obj)
                # only treat the update title as a detail when it
                # actually differs from the tool name (some agents
                # echo the name back), so we don't render "Terminal · Terminal".
                _name = strip_status_sentinel(turn.m.get("content", ""))
                if _u_detail and _u_detail != _name:
                    turn._meta["detail"] = _u_detail
                turn.state.broadcast_ws(
                    "tool_call",
                    {
                        "session": turn.session.key,
                        "tool": _name,
                        "tool_call_id": event.tool_call_id,
                        "input_preview": turn._meta.get("input", ""),
                        # The structured object usually arrives
                        # HERE, not on the opening frame (adapters stream
                        # `rawInput: {}` first), so a refinement that
                        # carried only the string left the card's fields
                        # empty for the whole turn.
                        "input": _u_input_obj,
                        "detail": turn._meta.get("detail", ""),
                        "update": True,
                    },
                )
                break


async def result_ungated(turn: TurnRecord, event: Any) -> None:
    """A result whose call reached no gate: recorded as what decided it, and a call that should
    have asked stopped."""
    if not turn._acp_cli and event.tool_call_id not in turn._gated_tool_calls:
        # A call a control of its tool refused names the control and its rule, and
        # is never one the policy approved, whatever answered its ask.
        _control_refused = refusal_audit(turn._tmeta)
        _waived = bool(turn._tmeta.get(TOOL_META_APPROVAL_WAIVED)) and not _control_refused
        # Waived by the policy the chat's posture set (`DashboardState.chat_policy`):
        # the posture's grant is whose switch it was.
        _decided_by = (
            turn.state.standing_grant(turn.session) or approval_grants.SESSION_POLICY
            if _waived
            else unasked_reason(turn._tmeta)
        )
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=turn._tool_name or event.title,
            tool_kind=event.tool_kind,
            outcome=unasked_outcome(turn._tmeta),
            request_id=event.tool_call_id,
            tool_input=turn._called_as[1] if turn._called_as else None,
            metadata={
                "reason": _decided_by,
                "decided_by": _decided_by,
                "risk": turn._risk_of_call,
                **_control_refused,
            },
        )
        if _waived and turn._called_as is not None:
            _runner._settle_granted(
                turn.state,
                turn.session,
                tool=turn._called_as[0],
                tool_input=turn._called_as[1],
                grant=_decided_by,
            )
    # Host-authority residue check. A result for a call the
    # host was never asked about means the CLI self-approved it. We cannot
    # pre-block what the protocol never showed us — so we make the ABSENCE
    # of a card legible instead of letting it read as "nothing dangerous
    # happened", and we abort the turn when the ungated tool is BOTH
    # undeclared and mutating under a read-only posture.
    if (
        turn._acp_cli
        and event.tool_call_id in turn._ungated_candidates
        # Not a question it put to her on its card: her answer was that call's gate.
        and not turn.state.owner_questions.was_put(turn.session.key, event.tool_call_id)
    ):
        _ung_title, _ung_kind, _ung_input, _ung_declared = turn._ungated_candidates.pop(
            event.tool_call_id
        )
        _abort = report_ungated_call(
            turn.state,
            turn.session,
            agent=_agent_label(turn.session),
            session_key=turn.session_key,
            acp_cli=turn._acp_cli,
            title=_ung_title or turn._tool_name,
            tool_kind=_ung_kind,
            tool_input=_ung_input,
            request_id=event.tool_call_id,
            declared=_ung_declared,
        )
        if _abort:
            await acp_ungated.stop_turn(turn.client, "ungated tool call")


async def result_breaker(turn: TurnRecord, event: Any) -> None:
    """An agent CLI's result, read by its breaker, and the hooks after a call."""
    # ── Loop breaker for the ACP turn ──────────────────
    # The native runtime counts failures inside its own dispatch loop and
    # can refuse the NEXT identical call before it runs. Out here the CLI
    # has already run the tool by the time we see the result, so the host
    # does what it can from between the frames: say on the call's card that it
    # keeps failing the same way, then abort the turn at the circuit threshold.
    # Same counter as native — see guardrails/loop_breaker; the only difference
    # is the seam, and it is stated rather than papered over: native refuses the
    # next call, this host says what it saw (`seen_failing`, `seen_looping`).
    if turn._acp_cli:
        _bkey = turn._acp_tool_keys.pop(event.tool_call_id, "") or params_key(
            turn._tool_name or event.title, ""
        )
        _bname = turn._tool_name or event.title or "tool"
        # Record on EVERY result, pass or fail — a success has to clear
        # its key's streak or the counter only ever ratchets up, and a
        # tool that fails, recovers, fails, recovers would be "blocked"
        # for intermittency it is actually surviving. Native records
        # unconditionally for the same reason.
        _acp_failed = turn._tool_ok is False
        _streak = turn._acp_breaker.record(_bkey, _acp_failed)
        _notice = seen_failing(_streak) if _acp_failed and _streak >= WARN_THRESHOLD else ""
        if not _acp_failed:
            # Structural (no-progress / ping-pong) detection over SUCCESSFUL
            # calls — nothing failed, so the failure path is blind to it. The CLI
            # already ran the call, so a repeated read is counted here rather
            # than refused; the circuit below is what stops the turn.
            _loop_reason = turn._acp_breaker.record_structural(
                f"{_bkey}\x1f{result_digest(turn._out)}",
                reads=turn._acp_tool_reads.pop(event.tool_call_id, False),
            )
            _notice = seen_looping(_loop_reason) if _loop_reason else ""
        if _notice:
            _line = note_on_call(
                turn.session, call_id=event.tool_call_id or "", title=_bname, note=_notice
            )
            logger.log(
                logging.WARNING if _acp_failed else logging.INFO,
                "acp loop breaker (%s): %s — %s",
                turn._acp_cli,
                log_title(_bname),
                _notice,
            )
            turn.state.broadcast_ws(
                "activity_event",
                {
                    "session": turn.session.key,
                    "kind": LOOP_BREAKER_ACTIVITY_KIND,
                    "text": _line,
                },
            )
        _abort_msg = turn._acp_breaker.stop_sentence()
        if _abort_msg and not turn._acp_breaker_aborted:
            # Once only. The stop clears the breaker (`clear_tripped` below), so
            # this flag is what keeps a later result in the same stream from
            # announcing the stop again and cancelling again.
            turn._acp_breaker_aborted = True
            logger.warning("acp loop breaker (%s): %s", turn._acp_cli, _abort_msg)
            turn.session.append("error", _abort_msg, "msg msg-err")
            turn.state.broadcast_ws(
                "activity_event",
                {
                    "session": turn.session.key,
                    "kind": LOOP_BREAKER_ACTIVITY_KIND,
                    "text": _abort_msg,
                },
            )
            turn.session._last_turn_errored = True
            await _runner._record_breaker_stop(
                turn.session,
                turn.session_key,
                event,
                _bname,
                turn._called_as,
                turn._acp_breaker,
                turn._acp_cli,
            )
            # The stop ends the run it measured: without this the totals stay over
            # their ceilings and every later turn is stopped at its first result.
            turn._acp_breaker.clear_tripped()
            # Cancel the CLI's turn rather than breaking out of the
            # stream: the stream then ends with a cancelled stop
            # reason and every post-loop finalizer (telemetry, turn
            # close, persistence) runs exactly as it does for a
            # user-pressed Stop. Breaking here would abandon the
            # generator mid-turn and skip all of it.
            await acp_ungated.stop_turn(turn.client, "breaker trip")
    try:
        _redacted_out, _ = redact_credentials(turn._out[:2000])
        _redacted_out, _ = redact_exfiltration_urls(_redacted_out)
        await turn._fire(
            HOOK_EVENT_POST_TOOL_USE,
            tool_name=turn._tool_name,
            tool_response={"output": _redacted_out},
        )
    except Exception:
        logger.debug("PostToolUse hook error", exc_info=True)


async def on_call_result(turn: TurnRecord, event: Any) -> None:
    """A call's result: shown, recorded, and ended in the thread it is mirrored to."""
    turn._out = (event.tool_output or "")[:8000]
    turn._out, _ = redact_exfiltration_urls(turn._out)
    turn._out, _ = redact_credentials(turn._out)
    # Typed tool-result metadata (for the rich renderer and the projection):
    # content_type drives the rich output renderer; raw_ref/truncated/
    # original_length drive the "show full result" affordance. Empty
    # for backends (ACP) that don't supply it → UI renders as before.
    turn._tmeta = event.tool_meta or {}
    _content_type = str(turn._tmeta.get("content_type", "") or "")
    _raw_ref = str(turn._tmeta.get("raw_ref", "") or "")
    _truncated = bool(turn._tmeta.get("truncated", False))
    _orig_len = turn._tmeta.get("original_length")
    # Concrete next-steps on a failed tool — surfaced as a card note.
    _recovery = [str(h) for h in (turn._tmeta.get("recovery_hints") or [])][:6]
    # Tool-call outcome: only present (and False) when the tool FAILED, so
    # the card can color-code it; absent → success (renders as before).
    turn._tool_ok = turn._tmeta.get("ok")
    # The coded WHAT/WHY/FIX envelope (dict form)
    # on a failed call, so the tool card renders code + rows + did-you-mean.
    _agent_error = turn._tmeta.get("agent_error")
    turn.state.broadcast_ws(
        "tool_result",
        {
            "session": turn.session.key,
            "tool_call_id": event.tool_call_id,
            "output": turn._out,
            "content_type": _content_type,
            "raw_ref": _raw_ref,
            "truncated": _truncated,
            "original_length": _orig_len,
            "recovery_hints": _recovery,
            **({"agent_error": _agent_error} if _agent_error else {}),
            **({"ok": bool(turn._tool_ok)} if turn._tool_ok is not None else {}),
        },
    )
    # The step is over: the turn thinks again until its next one says more.
    chat_phase.say(turn.state, turn.session, chat_phase.thinking(turn.session))
    # The call's line on the channel ends here, the way the call did — unless its
    # approval already ended it (a refused call's result is its refusal).
    await turn._end_mirror_line(event.tool_call_id or "", _runner._line_status(turn._tmeta))
    # Mark the matching tool message as done AND persist the output so
    # both completion state and the inline tool-detail output
    # survive page reload (persisted in message meta, replayed via SSE).
    if event.tool_call_id:
        for turn.m in reversed(turn.session.messages):
            if (
                turn.m.get("role") == "tool"
                and turn.m.get("meta", {}).get("tool_call_id") == event.tool_call_id
            ):
                turn._meta = turn.m.setdefault("meta", {})
                turn._meta["done"] = True
                turn._meta["output"] = turn._out
                if _content_type:
                    turn._meta["content_type"] = _content_type
                if _raw_ref:
                    turn._meta["raw_ref"] = _raw_ref
                if _truncated:
                    turn._meta["truncated"] = True
                    if _orig_len is not None:
                        turn._meta["original_length"] = _orig_len
                if _recovery:
                    turn._meta["recovery_hints"] = _recovery
                if _agent_error:
                    turn._meta["agent_error"] = _agent_error
                if turn._tool_ok is not None and not turn._tool_ok:
                    turn._meta["ok"] = False
                # A gate of the runtime's own refused it before it ran, or it needed an
                # approval nobody could give: its part says which gate, and its rule.
                _refused_by = str(turn._tmeta.get(TOOL_META_REFUSED_BY) or "") or (
                    "no_one_to_ask" if turn._tmeta.get(TOOL_META_AUTO_DENIED) else ""
                )
                if _refused_by:
                    turn._meta[REFUSED_BY] = _refused_by
                    turn._meta[REFUSED_RULE] = str(
                        turn._tmeta.get(TOOL_META_REFUSED_RULE) or turn._out
                    )[:300]
                break
    # Fire PostToolUse hooks
    turn._tool_name = turn._pending_tools.pop(event.tool_call_id, "")
    turn._risk_of_call = turn._call_risk.pop(event.tool_call_id, "")
    # The native runtime declined this call itself: it needed an approval and the turn
    # is unattended, so no request ever reached the fail-fast above. Recorded for the
    # morning the same way that one is.
    if turn._tmeta.get(TOOL_META_AUTO_DENIED):
        _ad_title, _ = redact_exfiltration_urls(turn._tool_name or event.title or "")
        _ad_title, _ = redact_credentials(_ad_title)
        auto_denials.note_unattended(turn.state, session_key=turn.session.key, tool=_ad_title)
    # A native call nobody was asked about is audited HERE, once, from what the runtime
    # stamped on its result: refused by one of its own gates, declined because the run
    # is unattended, answered by the session's approval policy (naming whose switch set
    # it), or a tool that asks nobody. An asked call was audited where it was answered,
    # and an ACP call the CLI never asked about is the ungated check's, below.
    turn._called_as = turn._call_inputs.pop(event.tool_call_id, None)
    await result_ungated(turn, event)
    await result_breaker(turn, event)


async def on_compaction(turn: TurnRecord, event: Any) -> None:
    """The runtime compacting its context: shown."""
    logger.debug("Main loop: compaction event text=%r", event.text)
    if event.text == COMPACTION_AUTOMATIC:
        # The loop compacted its own history between two steps of this turn: said
        # here, in /compact's words, after the answer streamed so far — which stays.
        if turn.assistant_text:
            _runner._flush_segment(turn.state, turn.session, turn.assistant_text)
            turn.assistant_text = ""
        await _broadcast_compaction_result(turn.state, turn.session, event)
    elif await _broadcast_compaction_result(turn.state, turn.session, event):
        turn.saw_compaction = True
        # What streamed before the result was the agent's compaction chatter,
        # not an answer: the result message above replaces it.
        turn.session.discard_stream()
        turn.assistant_text = ""


def on_clear(turn: TurnRecord, event: Any) -> None:
    """The runtime clearing its context: shown."""
    turn.session.discard_stream()
    turn.session.messages.clear()
    turn.assistant_text = ""
    turn.session.append("assistant", "Conversation cleared.", "msg msg-a")
    turn.state.broadcast_ws("session_clear", {"session": turn.session.key})
    turn.state.broadcast_ws(
        "chat_message",
        {
            "session": turn.session.key,
            "role": "assistant",
            "content": "Conversation cleared.",
        },
    )


def on_model_substitution(turn: TurnRecord, event: Any) -> None:
    """Another model answering: shown."""
    # The turn's model failed before it said anything and the next one in its chain
    # answers. Said now, before that model's reply streams, and stamped on the reply
    # with whatever substitution the turn started with. Its retry has started.
    chat_phase.retry_started(turn.state, turn.session)
    turn.state.broadcast_ws(
        "activity_event",
        {
            "session": turn.session.key,
            "kind": MODEL_SUBSTITUTION_ACTIVITY_KIND,
            "text": event.text,
        },
    )
    turn._substitution_note = f"{turn._substitution_note} {event.text}".strip()


def on_retrying(turn: TurnRecord, event: Any) -> None:
    """The runtime retrying a request: shown."""
    # Its model call failed and is tried again, or the next model of its chain is
    # asked: said as the turn's phase from the measured event (#3833), and back to
    # thinking once the retry's call is made.
    _retry_meta = event.tool_meta or {}
    if _retry_meta.get("started"):
        chat_phase.retry_started(turn.state, turn.session)
    else:
        turn._why = _retry_meta.get("error")
        chat_phase.retrying(
            turn.state,
            turn.session,
            attempt=int(_retry_meta.get("attempt") or 2),
            of=int(_retry_meta.get("of") or 2),
            reason=humanize_provider_error(turn._why) if turn._why is not None else "",
            next_in=_retry_meta.get("next_in"),
            model=str(_retry_meta.get("model") or ""),
        )


def on_carried_on(turn: TurnRecord, event: Any) -> None:
    """A turn carried on past a limit: shown."""
    # A refusal ended the agent's turn and it was asked to go on without the call:
    # said where it happened, and what it does next is still this turn. Should it
    # still end with no answer, the turn says it stopped after her Deny.
    _carried = turn_endings.carried_on_notice(
        turn._turn_agent, _runner._redact_text(event.title), after_your_deny=turn._you_denied
    )
    turn._you_denied = False
    if turn.assistant_text:
        _runner._flush_segment(turn.state, turn.session, turn.assistant_text)
        turn.assistant_text = ""
    turn.session.append("notice", _carried, "msg msg-notice")
    turn.state.broadcast_ws(
        "chat_message", {"session": turn.session.key, "role": "notice", "content": _carried}
    )


def on_agent_switched(turn: TurnRecord, event: Any) -> None:
    """The runtime switching agent: shown and kept."""
    new_agent, _ = redact_credentials(event.text)
    new_agent, _ = redact_exfiltration_urls(new_agent)
    if new_agent:
        turn.session.agent = new_agent
        # The switch acknowledgement below replaces what streamed before it.
        turn.session.discard_stream()
        turn.assistant_text = ""
        turn.session.append(
            "assistant",
            f"Switched to agent: {new_agent}",
            "msg msg-a",
        )
        turn.state.broadcast_ws(
            "session_agent_switch",
            {"session": turn.session.key, "agent": new_agent},
        )
        turn.needs_session_reset = True


def on_usage(turn: TurnRecord, event: Any) -> None:
    """The usage the runtime reports: shown, priced and recorded."""
    if _runner._reported_usage(event):
        stats = Stats()
        stats.inc_input_tokens(event.input_tokens)
        stats.inc_output_tokens(event.output_tokens)
        if event.cache_creation_tokens:
            stats.inc_cache_creation_tokens(event.cache_creation_tokens)
        if event.cache_read_tokens:
            stats.inc_cache_read_tokens(event.cache_read_tokens)
        # Realtime burst signal for the topbar token tickers — the
        # 3s /api/system poll is too coarse to catch a turn's usage.
        turn.state.broadcast_ws(
            "token_usage",
            {
                "session": turn.session.key,
                "input": int(event.input_tokens or 0),
                "output": int(event.output_tokens or 0),
            },
        )
        if event.num_turns:
            stats.inc_turns(event.num_turns)
        if event.duration_ms:
            stats.inc_duration_ms(event.duration_ms)
            turn._turn_reported_duration_ms = int(event.duration_ms)
        # The model that ANSWERED is what the turn cost: the native loop names it on
        # this event (the next model of the chain when the turn fell back). An ACP
        # backend names none, so its turn keeps the chat's pick. When the user left
        # model on "auto", some ACP backends report the resolved model only via an
        # `init` event that arrives mid-turn, so session.model may still be empty
        # here — read it back from the provider for the estimate. Use it ONLY for
        # the estimate, never write it onto session.model (the user's selection);
        # the ACP CLI's internal model would clobber the user's choice with a model
        # no model-provider offers.
        from personalclaw.providers.provider_bridge import how_chosen
        from personalclaw.routing.rates import price_event
        from personalclaw.usage_ledger import answered_model, answered_provider

        _record_model = answered_model(event, turn.session.model)
        if not _record_model:
            turn._prov_model = getattr(getattr(turn.client, "client", None), "_model", "") or ""
            if (
                isinstance(turn._prov_model, str)
                and turn._prov_model
                and turn._prov_model != "auto"
            ):
                _record_model = turn._prov_model
        # The provider entry that answered, which the rate is found by (a rate the
        # owner set for it, its endpoint on this machine, its app's declaration); an
        # agent CLI names none and keeps the runtime it ran on.
        _record_provider = answered_provider(event, turn.provider_kind or "")
        # Price the turn now that the model is resolved: the cost the provider
        # reported (most set cost_usd=0.0), else its tokens at the effective rate,
        # so the cost ticker + usage ledger show a real number. Nothing prices it →
        # 0.0 and priced False (honest unpriced), never a free turn.
        _turn_price = price_event(event, provider=_record_provider, model=_record_model)
        if not event.cost_usd and _turn_price.dollars:
            event.cost_usd = _turn_price.dollars
        if event.cost_usd:
            stats.inc_cost_usd(event.cost_usd)
        # Durable per-turn ledger (the chat write-site): one row beside the
        # in-memory Stats bump.
        _runner._record_turn_usage(
            event,
            session_key=turn.session_key,
            source=getattr(turn.session, "_app", "") or "chat",
            agent=turn.session.agent or "",
            provider=turn.provider_kind or "",
            model=_record_model or "",
        )
        # Capture for the "Turn complete" cost line. priced is False only when
        # nothing priced the turn → "unpriced".
        turn._turn_input_tokens = int(event.input_tokens or 0)
        turn._turn_output_tokens = int(event.output_tokens or 0)
        turn._turn_cache_read_tokens = int(event.cache_read_tokens or 0)
        turn._turn_cache_creation_tokens = int(event.cache_creation_tokens or 0)
        turn._turn_cost_usd = float(event.cost_usd or 0.0)
        turn._turn_priced = _turn_price.priced
        turn._turn_model = _record_model or ""
        turn._turn_provider = _record_provider
        # What the chat runs on now, while it is on Auto: the ask before a switch to a
        # dearer model prices its next reply against it (`chat_switch_price`).
        if _record_model:
            turn.session.answered_by = (_record_provider, _record_model)
        turn._turn_chosen = how_chosen(turn.client, getattr(event, "served_model_ref", "") or "")


def on_complete(turn: TurnRecord, event: Any) -> Next:
    """The runtime's end of the turn: its stop reason, and the usage it reports."""
    # The inferences the runtime says it made, whether or not it reports what they used.
    turn._turn_steps = int(getattr(event, "num_turns", 0) or 0)
    on_usage(turn, event)
    turn._stop_reason, turn._output_cap = event.stop_reason, getattr(event, "output_cap", 0)
    turn._answered = not is_cancelled_stop(turn._stop_reason)
    if is_cancelled_stop(turn._stop_reason) and event.text:
        turn._runtime_stop_note = event.text
    turn._turn_event_count = event.event_count
    turn._turn_tool_call_count = event.tool_call_count
    if (
        turn._stop_reason
        and turn._stop_reason != STOP_REASON_END_TURN
        and not is_cancelled_stop(turn._stop_reason)
        and not is_length_stop(turn._stop_reason)
        and not is_refusal_stop(turn._stop_reason)
    ):
        logger.warning(
            "Unexpected stop_reason %r for session %s",
            turn._stop_reason,
            turn.session.key,
        )
    return Next.BREAK
