"""A chat turn's first phase: the prompt, the runtime and the posture it runs under (#4016).

Part of ``chat_runner.run_chat``, over its ``TurnRecord`` (`turn_state`)."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, cast

from personalclaw import (
    agent_cli_self_approval,
    approval_grants,
    memory_reads,
    memory_writes,
    place,
    secret_file_grants,
    subagent_endings,
)
from personalclaw.agents.instructions import agent_instructions
from personalclaw.audit_subject import FILE_CHANGE_KINDS
from personalclaw.context_engine import headroom_components
from personalclaw.context_headroom import HeadroomState
from personalclaw.context_parts import assembly_parts
from personalclaw.dashboard import chat_phase, chat_questions
from personalclaw.dashboard import chat_runner as _runner
from personalclaw.dashboard import parked_chat_turns, running_turn, turn_deadline, turn_endings
from personalclaw.dashboard.chat_persistence import background_summary, in_flight_index
from personalclaw.dashboard.chat_utils import (
    _BLOCKED_SLASH_COMMANDS,
    _SLASH_COMMANDS,
    MODEL_SUBSTITUTION_ACTIVITY_KIND,
    SLASH_FALLBACK_ACTIVITY_KIND,
    _agent_label,
    _apply_incognito_prefix,
    _history_key_for,
    _maybe_inject_persona,
    _normalize_model,
    compact_before_opening,
    model_substitution_notice,
    runs_as_command,
    stream_slash_command,
    task_mode_framing,
    tools_said,
)
from personalclaw.dashboard.file_changes import _file_change_base
from personalclaw.dashboard.handlers import MAX_PROMPT_BYTES
from personalclaw.dashboard.referenced_content import (
    _expand_prompt_mention,
    _inject_artifact_content,
    _inject_investigate_context,
    _inject_knowledge_content,
)
from personalclaw.dashboard.screen_frames import _apply_screen_frame
from personalclaw.dashboard.turn_state import Next, TurnRecord
from personalclaw.history import model_view
from personalclaw.hooks import (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_SESSION_START,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
)
from personalclaw.loop import posture as loop_posture
from personalclaw.security import mask_child_output, redact_credentials, redact_exfiltration_urls
from personalclaw.sel import sel_log_async
from personalclaw.session_pid import tie_to_session
from personalclaw.turn_source import asked_by, started_on

if TYPE_CHECKING:
    from personalclaw.context import ContextBuilder

#: The runner's own logger: a line a phase writes is the runner's, as before the split.
logger = logging.getLogger("personalclaw.dashboard.chat_runner")


async def begin(turn: TurnRecord) -> None:
    """Where the turn starts: the attempt it is, how it is sent again, and the follow-ups a turn
    before it left running."""
    turn._carrying_on = turn.resume is not None
    # Reset the per-turn error flag; the except block sets it True on a crash.
    turn.session._last_turn_errored, turn.session._last_turn_refusal = False, None
    turn.session._last_turn_declined = (
        []
    )  # what she declines this turn (`declined_calls.declined_step`)
    # No stop has been asked of this turn yet (`_ChatSession._stop_asked`).
    turn.session._stop_asked = False
    if not (turn._retry or turn._prompt_depth):
        # A new message has every try of its own (`turn_settle`): an earlier one that a Stop or
        # another error ended leaves it none of the tries it used up.
        turn.session._acp_pipe_death_retries = turn.session._prompt_busy_retries = 0
        turn.session._empty_response_retries = 0
    turn._ran_in = getattr(turn.session, "_task_mode", "agent") or "agent"  # `_submit_plan_draft`
    # The text this turn's dispatcher appended to the buffer, captured before anything
    # below rewrites ``message`` (attachments, @prompt expansion, preambles). It is how
    # the history restore finds — and leaves out — the message now being sent.
    turn._in_flight_text = turn.message
    turn.message = "\n\n".join([turn.message, *turn.steered]) if turn.steered else turn.message
    # Whether a person's own message started this turn, rather than the row an automation, a
    # subagent's report or an auto-nudge dispatched it with: a turn with no answer says how to
    # retry it (`turn_endings.no_answer_notice`). A turn with no row of its own was asked for
    # directly.
    _started_at = in_flight_index(turn.session, turn._in_flight_text, nested=turn._prompt_depth > 0)
    # That row itself: what its sender typed is read off it once the turn is done (`own_words`).
    turn._turn_row = turn.session.messages[_started_at] if _started_at is not None else None
    turn._asked_by_person = turn._turn_row is None or turn._turn_row.get("role") == "user"
    # Where the rows this attempt writes begin: after its own row, or, for a turn with no row of
    # its own, where the transcript ended when it began.
    turn._attempt_from = len(turn.session.messages) if _started_at is None else _started_at + 1

    def _this_attempt() -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """The row that started this turn and the rows its attempt wrote, as the transcript holds
        them now, for a door that would send the turn again (`running_turn.say_moved`)."""
        msgs = turn.session.messages
        at = next((i for i, m in enumerate(msgs) if m is turn._turn_row), None)
        return (turn._turn_row or {}), (
            msgs[at + 1 :] if at is not None else msgs[turn._attempt_from :]
        )

    turn._this_attempt = _this_attempt

    # Who asked for the turn, when the owner did not (`turn_source.asked_by`), or for the work it
    # carries on (`asked_for_by`): what the turn, its tools and the work it starts would change of
    # her memory waits for her own word.
    memory_writes.asked_for(
        (asked_by(turn._turn_row) if turn._turn_row is not None else {})
        or dict(turn.asked_for_by or {})
    )
    memory_writes.started_on(started_on(turn._turn_row))  # where a helper it starts answers
    # What this attempt takes from the session that rides one turn only, as the way to put each
    # back: a retry of the turn (`_send_again`) is handed the same context the first attempt was.
    turn._taken_once = []

    def _send_again(steered: Sequence[str] = ()) -> None:
        """Queue this turn to run again: the same message, as the same turn.

        It re-sends the text the dispatcher appended (its row is already in the transcript), not
        the model-bound message this attempt built from it: that one carries the context blocks,
        and queued as a message it showed up as a second message of hers, with the blocks in it.
        The retry builds them again from her row, after what this attempt took is put back.
        """
        for put_back in turn._taken_once:
            put_back()
        turn._taken_once.clear()
        turn.session.queue_retry(
            turn._in_flight_text,
            from_channel=turn.arrived_from_channel,
            regenerate_hint=turn.regenerate_hint,
            asked_for_by=turn.asked_for_by,
            # Bounded again only if this attempt was (`turn_deadline.bounded`).
            attended=not turn_deadline.bounded(),
            steered=steered,
        )

    turn._send_again = _send_again

    #: A turn whose agent CLI was lost, or stayed busy, before any step is sent again up to this
    #: many times.
    turn._RESENDS = 3

    def _say_resent(resends: int, *, busy: bool = False) -> None:
        """Say the turn sent again after its agent's connection was lost, or while the agent was
        still *busy*, as its phase (#3833): retrying, this attempt of the first and every resend,
        until the resent turn starts."""
        chat_phase.retrying(
            turn.state,
            turn.session,
            attempt=resends + 1,
            of=turn._RESENDS + 1,
            reason=turn_endings.why_sent_again(turn._turn_agent, busy=busy),
        )

    turn._say_resent = _say_resent

    # The turn checkpoint: open a numbered turn and
    # record the identity set. Only at depth 0 — a nested `run_chat` (prompt expansion,
    # auto-continue) is the SAME user turn, and numbering it separately would make
    # /rewind-to-turn N mean something the transcript's turn N does not. A retry is the same
    # turn too, sent again. The record walks the chat's folder (up to 20,000 files), so it is a
    # worker thread's: on the event loop it held up every other chat, stream and request for as
    # long as the walk took. The turn waits for it, because what its tools change must come after.
    if turn._prompt_depth == 0 and not turn._retry:
        try:
            from personalclaw import turn_checkpoints

            await asyncio.to_thread(
                turn_checkpoints.begin_turn, turn.session.key, cwd=_file_change_base(turn.session)
            )
        except Exception:  # noqa: BLE001 — a checkpoint failure must never break a turn
            logger.debug("turn checkpoint: begin_turn skipped", exc_info=True)
        try:
            # The pre-edit read gate's observations are per-TURN. Reset here, at
            # the site that already declares a turn, so the two turn notions cannot
            # drift; a nested _run_chat is the same user turn and must keep them.
            from personalclaw.agents.native import read_gate

            read_gate.begin_turn(turn.session.key)
        except Exception:  # noqa: BLE001 — never break a turn over the gate's bookkeeping
            logger.debug("read gate: begin_turn skipped", exc_info=True)
    # Cancel any still-pending follow-up-chip generation from the PRIOR turn — the user
    # is sending again, so its chips are moot; the FE hides them on the
    # next stream. Fire-and-forget cancel; the task swallows CancelledError cleanly.
    # getattr-guarded so lightweight session doubles (test_prompts) without the slot work.
    _prev_followups = getattr(turn.session, "_followups_task", None)
    if _prev_followups is not None and not _prev_followups.done():
        _prev_followups.cancel()
    if hasattr(turn.session, "_followups_task"):
        turn.session._followups_task = None


def hooks(turn: TurnRecord) -> None:
    """The hooks the turn fires, and how what they say is shown."""

    def _agent_hook_ids() -> list[str]:
        """Resolve THIS session's agent's referenced lifecycle-trigger IDs
        (agent-scoped firing). Resolved per-fire so an in-session agent switch is
        honored. Returns [] (→ fire_for_ids fires nothing) on any resolution
        failure, so a broken lookup can never silently fall back to global firing."""
        try:
            _cfg = _runner.AppConfig.load()
            return list(
                _runner.resolve_agent_bindings(_cfg, turn.session.agent or None).triggers or []
            )
        except Exception:
            logger.debug(
                "trigger-id resolution failed for session %s", turn.session.key, exc_info=True
            )
            return []

    turn._agent_hook_ids = _agent_hook_ids

    def _show_hook_results(results: list[Any]) -> None:
        """Each hook's result on the chat's activity line: the context it added, by its size, and
        a block, in its words masked."""
        for r in results:
            if r.exit_code == 0 and r.stdout:
                turn.state.broadcast_ws(
                    "activity_event",
                    {
                        "session": turn.session.key,
                        "kind": "hook",
                        "text": f"Hook {r.hook_name}: injected {len(r.stdout)} chars",
                    },
                )
            elif r.exit_code == 2:
                turn.state.broadcast_ws(
                    "activity_event",
                    {
                        "session": turn.session.key,
                        "kind": "hook",
                        "text": f"Hook {r.hook_name} BLOCKED: "
                        + (mask_child_output(r.stderr, limit=100) if r.stderr else "denied"),
                    },
                )

    turn._show_hook_results = _show_hook_results

    async def _fire(
        event: str,
        context: str = "",
        tool_name: str = "",
        tool_input: dict | None = None,
        tool_response: dict | None = None,
    ) -> list[str]:
        """Fire script hooks. Returns stdout texts from exit-0 hooks (for context injection).

        Agent-scoped — only the hooks the session's agent references fire,
        via ``fire_for_ids``. There is no global firing path. Never the pre-tool hooks: a call
        meets those at the one step every path asks them (``pre_tool_hooks``).
        """
        injected: list[str] = []
        if turn.state._hook_store is None:
            return injected
        try:
            results = await turn.state._hook_store.fire_for_ids(
                event,
                turn._agent_hook_ids(),
                context,
                tool_name=tool_name,
                tool_input=tool_input,
                tool_response=tool_response,
                cwd=_runner.hook_folder_of(turn.session),
            )
            for r in results:
                if r.exit_code == 0 and r.stdout:
                    injected.append(r.stdout)
                    # Its size, never its text: what a hook prints is the context it adds to the
                    # turn, and a hook can print a credential it read. The log keeps neither.
                    logger.info("Hook %s injected %d chars", r.hook_name, len(r.stdout))
                elif r.exit_code == 2:
                    injected.append(
                        f"BLOCKED:{r.hook_name}:{r.stderr[:200] if r.stderr else 'hook denied'}"
                    )
                    logger.warning(
                        "Hook %s blocked tool: %s",
                        r.hook_name,
                        mask_child_output(r.stderr) if r.stderr else "exit 2",
                    )
                elif r.exit_code not in (0, 2) and r.stderr:
                    # Non-zero, non-block: show warning
                    logger.warning("Hook %s warning: %s", r.hook_name, mask_child_output(r.stderr))
            turn._show_hook_results(results)
        except Exception as exc:
            logger.warning("Hook fire error: %s", exc)
        return injected

    turn._fire = _fire


async def ledgers(turn: TurnRecord) -> None:
    """The turn's ledgers, kept from its first event: what it said, called, changed and cited."""
    turn.session_key = _history_key_for(turn.session.key)

    # Inherit channel link: if this dashboard session mirrors a channel thread,
    # copy the link so bidirectional sync works.
    if turn.session_key.startswith("dashboard:"):
        _link = turn.state.sessions.get_channel_link(turn.session_key)
        if not (_link and _link[0]):
            turn._raw = turn.session_key[len("dashboard:") :]
            _link = turn.state.sessions.get_channel_link(turn._raw)
            if _link and _link[0] and _link[1]:
                turn.state.sessions.set_channel_link(turn.session_key, _link[0], _link[1])

    turn.assistant_text = ""
    # Whether any text this turn streamed was more than whitespace. `assistant_text` holds only
    # what followed the last tool call, so it cannot tell a turn that answered and then made one
    # closing call from a turn that never wrote a word (`turn_endings.unanswered_turn`).
    turn._turn_wrote_text = False
    turn._steer_rows = []  # hers it took as it ran, which it learns from too
    turn.in_tool_group = False
    turn._pending_tools = {}  # tool_call_id -> tool_name
    # tool_call_id -> the call's effective risk, logged with its `invoked` row and again with the
    # `auto_approved` row a waived ask gets at its result (`TOOL_META_APPROVAL_WAIVED`).
    turn._call_risk = {}
    # tool_call_id -> (title, input) as the call was made: a call the runtime ran without asking
    # settles, at its result, the note an earlier unanswered ask of it left (`_settle_granted`).
    turn._call_inputs = {}
    # Host-authority bookkeeping for ACP turns. An ACP CLI decides for
    # ITSELF which tools ask the client for permission; anything it never asks about
    # runs before the host has a decision point, so the deny-list, the task-mode gate
    # and blocking PreToolUse hooks — all of which hang off session/request_permission
    # — never run for it. We cannot pre-block what the protocol never shows us, so we
    # do the two things we can: notice, and never let the card's ABSENCE read as
    # "nothing dangerous happened".
    turn._gated_tool_calls = set()  # tool_call_ids that reached the host gate
    # The calls the turn made and the ones it refused: a call made and not refused may have run,
    # so a turn that loses its connection after one is not sent again on its own.
    turn._calls_made = set()
    turn._calls_refused = set()
    # tool_call_id -> (title, declared kind, input) for calls not yet gated
    turn._ungated_candidates = {}
    # Loop-breaker bookkeeping for ACP turns. The native runtime counts
    # its own tool failures inside its dispatch loop; an ACP CLI runs its tools out of
    # process, so the host has to do the counting from the neutral event stream — the
    # SAME observer, so the thresholds and the wording can't diverge (six consecutive ACP
    # failures were once measured producing no warn, block or trip at all).
    # …and it lives on the SESSION, not here. `LoopBreaker` calls its own
    # ceiling "this RUN's total failures" (default 30, `guardrails.loop_breaker`); a fresh instance
    # per turn reset the count every turn, so an unattended loop repeating a failing
    # tool for twenty turns never reached thirty and the circuit rung was unreachable
    # by construction. The session is the host-side run. Each turn still starts its repeat
    # count afresh, and a turn with no failed call ends the failure run (`begin_turn`).
    turn._acp_breaker = turn.session._acp_breaker
    turn._acp_breaker.begin_turn()
    # tool_call_id -> the breaker's (tool, params) key. Recorded at tool_call and
    # REFINED at tool_call_update, because ACP adapters routinely send the first frame
    # with empty rawInput and stream the real arguments in the update — keying off the
    # first frame alone would bucket every call to one tool together and make the
    # params-awareness a lie.
    turn._acp_tool_keys = {}
    # tool_call_id -> whether the call only reads (`loop_breaker.only_reads`), kept and refined
    # beside its key: a read answering the same again and again is what the repeat circuit counts.
    turn._acp_tool_reads = {}
    # The circuit trips once per turn: the counter stays over threshold afterwards.
    turn._acp_breaker_aborted = False
    turn.needs_session_reset = False
    turn.saw_compaction = False
    # Reset the per-turn file-change accumulator here — all dispatch paths
    # (handler, orchestrator, queued re-dispatch) funnel through run_chat.
    turn.session._file_changes = []
    turn.session._declared_file_change_idx = {}
    # Same for the per-turn episodic-citation manifest: populated from the assembled
    # context below (new session only), attached to each assistant message's meta.
    turn.session._memory_citations = []
    # Same for the per-turn skills-used list: a turn that loads no skill must not inherit
    # the previous turn's chip.
    turn.session._skills_used = []

    # ── Attachments: inject extracted file content into the prompt ──
    # Uploaded attachments begin content-extraction at upload time (knowledge
    # EXTRACTION graph only — text read / ASR / OCR / ffmpeg). Here we AWAIT any
    # pending extraction for THIS turn's attached files and prepend the text, so
    # "summarize this file" sees the content. The user's turn was already accepted;
    # blocking here blocks only the RESPONSE until extraction finishes (depth 0 only,
    # so re-entrant prompt-expansion / queue dispatch don't re-inject).
    if turn._prompt_depth == 0:
        try:
            turn.message = await _runner._inject_attachment_content(turn.session, turn.message)
        except Exception:
            logger.warning("attachment content injection failed", exc_info=True)
        try:
            turn.message = _inject_knowledge_content(turn.state, turn.session, turn.message)
        except Exception:
            logger.warning("knowledge content injection failed", exc_info=True)
        try:
            # Off the event loop: a referenced document is read from its file, however long.
            turn.message = await asyncio.to_thread(
                _inject_artifact_content, turn.state, turn.session, turn.message
            )
        except Exception:
            logger.warning("artifact content injection failed", exc_info=True)
        # Read the way `_inject_investigate_context` and every other reader read it: a session
        # with no `_investigate_ctx` has nothing staged, the same as one holding None.
        _staged_investigation = getattr(turn.session, "_investigate_ctx", None)
        try:
            turn.message = _inject_investigate_context(turn.state, turn.session, turn.message)
        except Exception:
            logger.warning("investigate context injection failed", exc_info=True)
        if getattr(turn.session, "_investigate_ctx", None) is not _staged_investigation:
            turn._taken_once.append(
                _runner._give_back_value(turn.session, "_investigate_ctx", _staged_investigation)
            )


async def answer_locally(turn: TurnRecord) -> Next:
    """A command the runner answers itself, before any runtime: a blocked one, and `/prompts`."""

    def _answered_locally() -> None:
        """This turn's reply was composed here, before any runtime was asked, and it is complete.

        These replies return before the ``try`` below, so they never reach its terminal path; the
        last phase frame its wrapper sends (:func:`_says_its_phases`) says it ended complete.
        """
        chat_phase.ended(turn.session, _runner.TURN_COMPLETE)

    # ── Slash commands: detect early, before session acquisition ──
    turn.first_word = turn.message.split()[0] if turn.message.strip() else ""
    turn.is_slash = turn.first_word in _SLASH_COMMANDS

    # Block dangerous/local-only commands before acquiring a session
    if turn.first_word in _BLOCKED_SLASH_COMMANDS:
        turn.session.append(
            "assistant",
            f"`{turn.first_word}` is not available in the dashboard.",
            "msg msg-a",
        )
        _answered_locally()
        return Next.RETURN

    # ── /prompts: handle locally instead of forwarding to ACP agent ──
    if turn.first_word == "/prompts":

        args = turn.message.split(None, 2)  # /prompts [get] [name]
        sub = args[1] if len(args) > 1 else ""

        if sub == "get" and len(args) > 2:
            # /prompts get <name> — invoke the prompt in this chat
            name = args[2]
            shown = _runner._as_quoted(name)
            expanded, status = _expand_prompt_mention(
                f"@{name}", turn.state, turn.session, turn_row=turn._turn_row, invocation_words=3
            )
            if status == "ok":
                await sel_log_async(
                    _runner.sel().log_tool_invocation,
                    session_key="",
                    agent=_agent_label(turn.session),
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="ok",
                    metadata={
                        "mention": f"@{name}",
                        "session": turn.session.key,
                        "via": "/prompts get",
                    },
                )
                # Re-enter run_chat with the expanded message (depth=1, no further expansion)
                await _runner.run_chat(turn.state, turn.session, expanded, _prompt_depth=1)
            elif status == "blocked":
                await sel_log_async(
                    _runner.sel().log_tool_invocation,
                    session_key="",
                    agent=_agent_label(turn.session),
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="blocked",
                    metadata={
                        "mention": f"@{name}",
                        "session": turn.session.key,
                        "via": "/prompts get",
                    },
                )
                turn.session.append(
                    "assistant", f"Prompt `{shown}` blocked — sensitive path.", "msg msg-a"
                )
                _answered_locally()
            elif status == "too_large":
                await sel_log_async(
                    _runner.sel().log_tool_invocation,
                    session_key="",
                    agent=_agent_label(turn.session),
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="too_large",
                    metadata={
                        "mention": f"@{name}",
                        "session": turn.session.key,
                        "via": "/prompts get",
                    },
                )
                turn.session.append(
                    "assistant",
                    f"Prompt `{shown}` exceeds size limit ({MAX_PROMPT_BYTES // 1000}KB).",
                    "msg msg-a",
                )
                _answered_locally()
            else:
                await sel_log_async(
                    _runner.sel().log_tool_invocation,
                    session_key="",
                    agent=_agent_label(turn.session),
                    source="dashboard",
                    tool_name="prompt_expansion",
                    tool_kind="prompt",
                    outcome="not_found",
                    metadata={
                        "mention": f"@{name}",
                        "session": turn.session.key,
                        "via": "/prompts get",
                    },
                )
                turn.session.append("assistant", f"Prompt `{shown}` not found.", "msg msg-a")
                _answered_locally()
            return Next.RETURN

        # /prompts or /prompts list — show available prompts
        try:
            prompts = _runner._list_provider_prompts()
        except Exception:
            prompts = []
        if not prompts:
            turn.session.append(
                "assistant",
                "No prompts found. Create prompts in `~/.personalclaw/prompts/`.",
                "msg msg-a",
            )
            _answered_locally()
            return Next.RETURN
        lines = ["**Available Prompts** — type `@name` to invoke\n"]
        for p in prompts:
            desc = f" — {p['description']}" if p["description"] else ""
            lines.append(f"- `@{p['fullName']}`{desc}")
        text = "\n".join(lines)
        text, _ = redact_credentials(text)
        text, _ = redact_exfiltration_urls(text)
        turn.session.append("assistant", text, "msg msg-a", meta=_runner._the_prompt_list())
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key="",
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name="prompt_list",
            tool_kind="prompt",
            outcome="ok",
            metadata={"count": len(prompts), "session": turn.session.key, "via": "/prompts"},
        )
        _answered_locally()
        return Next.RETURN
    return Next.NEXT


def calls(turn: TurnRecord) -> None:
    """What the turn keeps of its calls, and of the thread it is mirrored to."""
    turn._acquired = False
    # "Ran on X instead of Y: …" when this turn's runtime serves in place of the chosen model.
    turn._substitution_note = ""
    # This turn's attached images that ride as pixels, as ``(path, data_url)`` — decided once
    # the serving runtime is known, staged just before the stream opens.
    turn._turn_pixels = []
    turn._mirror_stream_ts = ""
    turn._mirror_chan = ""
    #: The progress lines still open on the channel's stream, by the call each one is for: a line
    #: ends the way its call did (`_end_mirror_line`), not when the next call starts.
    turn._mirror_lines = {}
    #: How each call that ended before it was shown ended, by the call: a runtime can ask its
    #: approval before it reports the call (the scripted fixture does), and that call's line is
    #: then drawn ended, not opened in progress for the end of the turn to call done.
    turn._ended_unshown = {}
    turn._mirror_thread = ""
    turn._mirror_task_counter = 0
    # The delivery for the channel this session CAME FROM — resolved once, below, and used by
    # all three mirror sites. Not `state.channel_delivery`: that answers "any channel that can
    # reach the owner", and a mirror carries the origin channel's id, so it is answerable by
    # exactly one provider. Handing it to another one is #959 — a Discord answer delivered to
    # Telegram with a Discord channel id, silently lost.
    turn._mirror_delivery = None

    async def _end_mirror_line(call_id: str, status: str) -> None:
        """End *call_id*'s progress line on the channel's stream with *status* — how the call
        ended (``channel_delivery.TASK_STATUSES``). A line ends once: a call refused at its
        approval is not ended again, as failed, by the result the runtime then reports."""
        line = turn._mirror_lines.pop(call_id, None)
        if line is None:
            if call_id:
                turn._ended_unshown.setdefault(
                    call_id, status
                )  # how it ended first is how it ended
            return
        if not (turn._mirror_stream_ts and turn._mirror_delivery):
            return
        try:
            await turn._mirror_delivery.append_stream_task(
                turn._mirror_chan, turn._mirror_stream_ts, line[0], line[1], status
            )
        except Exception:
            logger.debug("Mirror tool task failed", exc_info=True)

    turn._end_mirror_line = _end_mirror_line

    async def _refuse_call(event: Any, ended_as: str = "rejected", **screen: str) -> None:
        """Refuse *event*'s call without running it (``turn_endings.refuse``, with a *screen*'s
        ``why`` and ``kind``), and end its progress line on the channel with how (*ended_as*)."""
        turn._calls_refused.add(str(event.tool_call_id or ""))
        turn_deadline.call_ended(str(event.tool_call_id or ""))
        await turn_endings.refuse(turn.client, event.request_id, ended_as, **screen)
        await turn._end_mirror_line(event.tool_call_id or "", ended_as)

    turn._refuse_call = _refuse_call

    async def _let_through(event: Any) -> None:
        """Answer yes to *event*'s call, whoever decided it. An agent CLI's file change is backed
        up first (``turn_checkpoints.back_up_named_files``): the CLI writes with its own tools,
        and this answer is the last moment before it does, so a rewind puts those files back as
        it does the native file tools' own. Never on the event loop: it reads the files."""
        named = tuple(getattr(event, "named_files", ()) or ())
        if named and str(event.tool_kind or "").lower() in FILE_CHANGE_KINDS:
            try:
                from personalclaw import turn_checkpoints

                await asyncio.to_thread(
                    turn_checkpoints.back_up_named_files,
                    turn.session.key,
                    named,
                    cwd=_file_change_base(turn.session),
                    roots=list(getattr(turn.session, "_extra_tool_roots", []) or []),
                )
            except Exception:  # noqa: BLE001 — a missed backup must never hold the answer back
                logger.debug("turn checkpoint: backing up named files skipped", exc_info=True)
        await turn.client.approve_tool(event.request_id)

    turn._let_through = _let_through

    def _steps_made() -> int:
        """How many of the turn's calls may have run: made, and not refused."""
        return len(turn._calls_made - turn._calls_refused)

    turn._steps_made = _steps_made

    # Read by the finally's done-branch (maybe_offer_check_work), which runs on EVERY
    # turn exit — including a turn that raises before the telemetry block inside the try
    # (e.g. ProviderResolutionError when no model provider is bound, #2856). Its in-loop
    # value comes from the terminal complete event; initialized here, beside the other
    # finally-inputs, so cleanup always has it instead of an UnboundLocalError.
    turn._turn_tool_call_count = 0
    # The rest of what the finally reads to say how the turn ended (`terminal_outcome_for_turn`):
    # the provider's stop reason from the terminal complete event, and whether the task itself was
    # cancelled, which a force stop can do before the provider reports any stop reason.
    turn._stop_reason, turn._output_cap = "", 0  # and the output cap a length stop names
    # The runtime's own sentence for a turn IT stopped (the loop breaker's), from the terminal
    # complete event; shown as the turn's error row after the stream ends.
    turn._runtime_stop_note = ""
    # ...and whether it ended with its answer rather than a cancel (`running_turn.say_moved`).
    turn._turn_cancelled = turn._answered = False
    # Who serves the turn, and what it says if its agent ends it after her Deny (`turn_endings`).
    turn._turn_agent = turn._deny_note = ""
    # ...and whether she denied a call since the turn was last carried on (`EVENT_CARRIED_ON`).
    turn._you_denied = False
    # The sentence the turn ends on when its agent stopped after her Deny: a declined turn, which
    # its last phase frame reads as done (`chat_phase.ended`).
    turn._deny_ending = ""
    # The app that started this conversation (`started_by_app`), "" for one of yours. Read again by
    # the approval gate below, which must not let YOLO into an app's conversation.
    turn._app_chat = ""
    # The turn's stream. Its reading below stops at the terminal event, or part way on an error, a
    # Stop or a cancel, so the finally closes it on every way out (`turn_streams`).
    turn._turn_events = None
    # Whether this turn sent its runtime a message: one that is new and was sent none keeps its
    # opening for the next message (`SessionManager.hand_back_opening`, in the finally).
    turn._sent_a_message = False


def posture(turn: TurnRecord) -> None:
    """The agent the turn runs as, and the posture it runs under: attended or not, its mode, its
    model."""
    # Resolve agent bindings early so we pass the correct ACP agent
    # name (e.g. "personalclaw") instead of the PersonalClaw session name
    # (e.g. "default") which has no matching ~/.personalclaw/agents/ config.
    turn.provider_agent = None
    turn.memory_store = None
    turn.agent_system_prompt = ""
    turn.agent_voice = ""
    turn.provider_kind = ""
    turn.acp_mode = ""
    turn.agent_approval_mode = ""
    turn.global_approval_mode = ""
    try:
        cfg = _runner.AppConfig.load()
        turn.global_approval_mode = approval_grants.approval_mode_now()  # a chat's own floor only
        bindings = _runner.resolve_agent_bindings(cfg, turn.session.agent or None)
        turn.provider_agent = bindings.provider_agent
        turn.acp_mode = getattr(bindings, "acp_mode", "") or ""
        turn.memory_store = bindings.memory_store_name
        turn.agent_system_prompt, turn.agent_voice = agent_instructions(
            turn.session.agent or None, cfg
        )
        # The bound agent's EXPLICIT persistent approval grant (the "Always allow for
        # this agent" the card's scope picker writes → AgentProfile.approval_mode).
        # Consumed below to seed a NEW session's trust — the single seam that makes the
        # grant auto-approve in chat. Only an explicit per-agent value counts: a "" that
        # would inherit an owner's global "auto" must NOT silently auto-approve every chat
        # (that would make the Normal permission mode meaningless).
        turn.agent_approval_mode = getattr(bindings, "approval_mode", "") or ""
        # The runtime kind resolved from the agent's actual PROFILE. Thread it
        # to the factory so routing honors the user's selection — we pass
        # provider_agent (the ACP-internal name) as ``agent`` below, which the
        # bridge cannot map back to the profile to re-derive the kind.
        turn.provider_kind = getattr(bindings, "provider", "") or ""
    except Exception:
        logger.warning("Failed to resolve agent bindings in run_chat", exc_info=True)

    # Task-mode framing — a LAYER on the resolved system prompt, threaded as
    # system_prompt_suffix (NOT folded into the override): for the default
    # agent bindings.system_prompt is empty (its prompt is the one bound in
    # Settings → Prompts), and folding the framing into it made build_message
    # treat the 4-line posture block as the ENTIRE system prompt — silently
    # dropping identity/{{bot_name}}, widget instructions, output format, and
    # safety rules on every default-agent chat. The agent's voice rides beside
    # it (agent_voice) for the same reason.
    turn._tm_framing = task_mode_framing(turn.session)

    # Ephemeral discovered-ACP-agent override (picked live in the chat picker,
    # NOT a saved definition). When the session carries one it WINS over the
    # named-definition resolution above: bind the chosen runtime + modeId
    # directly. reasoning_effort is already a session field (forwarded below).
    _acp_provider = getattr(turn.session, "acp_provider", "") or ""
    if _acp_provider:
        turn.provider_kind = _acp_provider
        turn.provider_agent = getattr(turn.session, "acp_provider_agent", "") or ""

    # Honesty rail. ``_acp_meta_binding`` is what this session's persisted meta
    # line asked its runtime to be, recorded on restore whether or not the binding
    # was honoured. If the turn is NOT resolving on that axis, SAY SO: the harm in a
    # lost ACP binding is never the binding itself, it is a turn that runs with a
    # different tool set and different confinement while looking completely normal.
    # One-shot — consumed here so a restored session says it once, not every turn.
    _meta_binding = getattr(turn.session, "_acp_meta_binding", "") or ""
    if _meta_binding:
        turn.session._acp_meta_binding = ""
        if not turn.provider_kind.startswith("acp"):
            turn.state.broadcast_ws(
                "activity_event",
                {
                    "session": turn.session.key,
                    "kind": "session",
                    "text": (
                        f"Could not restore this session's {_meta_binding} runtime — "
                        "running on the built-in agent instead, which has different "
                        "tools and different confinement"
                    ),
                },
            )

    # Who answers this turn's asks. A session whose owner decided it says
    # so (``session._unattended``): the loop manager sets it from the loop's Mode each time it
    # arms a worker, True for an Unattended loop and False for an Attended one, because a
    # loop's key names a loop and not whether anybody is watching it. Every other session is
    # classified by its key (``is_unattended_session``: the kinds ``session_keys`` marks
    # unattended), the by-construction classifier that also picks the HEADLESS safety
    # profile. So a cron or scheduled turn on an ACP provider is unattended without anyone
    # flagging it (it used to park its permission prompts on a human who was asleep), and an
    # Attended loop's worker puts its asks to a person instead of having each one declined
    # unasked.
    #
    # An INTERACTIVE session matches no prefix, so it stays attended and keeps
    # The clamp. That is the safety-critical direction of this change and it
    # has its own regression test.
    from personalclaw.guardrails.policy import is_unattended_session

    _decided = getattr(turn.session, "_unattended", None)
    turn._unattended_turn = (
        bool(_decided) if _decided is not None else is_unattended_session(turn.session.key)
    )
    # An unattended turn on an agent CLI asks its CLI for the ASKING mode, as every turn does:
    # each call the CLI asks about reaches the gate below (the task mode, the deny-list and the
    # owner-only screen, the run's bounds), where the run's standing grant answers what it
    # covers and the unattended fail-fast refuses the rest with its reason. Its CLI approves its
    # own calls only where the owner chose that for this loop (`agent_cli_self_approval`, read
    # now), while the loop's own grant stands (`loop_posture.runs_on_its_loops_grant`: its
    # trust window ends both, and a Trust of another kind, an agent's "Always allow" seeded
    # after it, answers none of it), and the operator ceiling bounds even that
    # (`permission_authority.sanitize_mode`).
    turn._self_approving = bool(
        turn._unattended_turn
        and turn.provider_kind.startswith("acp")
        and loop_posture.runs_on_its_loops_grant(turn.session)
        and agent_cli_self_approval.chosen_for(turn.session.key, turn.provider_kind)
    )
    if turn._self_approving and not turn.acp_mode:
        turn.acp_mode = agent_cli_self_approval.SELF_APPROVING_MODE

    # Plan task-mode → forward acp_mode=plan so an ACP backend that supports it
    # (claude) plans NATIVELY (cleaner output). Permission AUTHORITY stays with the host
    # gate: an auto-approve mode (acceptEdits/dontAsk/bypassPermissions) is forwarded only
    # for a loop its owner let approve its own calls (above), and plan replaces even that.
    # Plan is behavioral, not an approval bypass — the adapter denies execution in plan, it
    # does not auto-allow. Runtimes without a plan mode (the default dialect) ignore it; the
    # host task-mode gate suppresses execution universally regardless.
    if getattr(turn.session, "_task_mode", "agent") == "plan":
        turn.acp_mode = "plan"

    turn.session.model = _normalize_model(turn.session.model or "") or ""


async def runtime(turn: TurnRecord) -> Next:
    """The runtime the turn runs on, acquired, and whether the message is a command to it."""
    # A native chat's stored level goes only where its model declares it (Auto declares none),
    # or where nothing says what the model takes. The composer resets a level its model lacks,
    # but only while it has the chat open; a turn through the API or another channel sent it.
    # An agent CLI's level is its runtime's to judge.
    from personalclaw.providers import model_efforts

    turn_effort = turn.session.reasoning_effort or ""
    if turn_effort and model_efforts.native_runtime(turn.provider_kind):
        turn_effort = await model_efforts.turn_effort(turn.session.model, turn_effort)
    turn.client, turn.is_new, turn.resumed = await turn.state.sessions.get_or_create(
        turn.session_key,
        agent=turn.provider_agent or turn.session.agent or None,
        model=turn.session.model or None,
        cwd=turn.session.workspace_dir or None,
        hooks_take_no_folder=bool(_runner.started_by_app(turn.session)),
        reasoning_effort_override=turn_effort or None,
        provider_kind=turn.provider_kind or None,
        acp_mode=turn.acp_mode or None,
        asked_apart=_runner._asks_apart(
            turn.session, turn._in_flight_text, turn._prompt_depth, turn.provider_kind
        ),
        # Brownfield Code/Goal-Loop workers: let the native file tools also reach
        # the project files dir (engine files live outside the workspace cwd).
        extra_tool_roots=list(getattr(turn.session, "_extra_tool_roots", []) or []) or None,
        # Unattended worker/scheduled turn: strip interactive tools + fail the
        # approval gate fast so a background run can't wedge waiting for a human.
        # Consumed by the native runtime AND by the ACP branch of the bridge,
        # which tells the agent CLI nobody can answer its own questions.
        unattended=turn._unattended_turn,
        # The owner let this loop's agent CLI approve its own calls (above): the one input
        # that lets the client forward a self-approving mode, and a change of it rebuilds
        # the cached runtime (`session._POSTURE_KEYS`).
        self_approval=turn._self_approving,
        # The Project this session scopes under — the native runtime binds it per
        # turn so artifact_save stamps the artifact's project_id, tying artifacts
        # created here back to the Project. "" for an unscoped session.
        project_id=getattr(turn.session, "project_id", "") or "",
        # A loop's worker and planner sessions resolve — and are metered on — the ``loops``
        # axis; a chat working in a folder of its own takes Code & tools, and every other
        # session the chat binding (`model_axis_for`).
        model_axis=_runner.model_axis_for(turn.session),
        # An Attended loop's sessions are answered by a person: the cap does not count them.
        unmetered=not loop_posture.spend_metered(turn.session),
    )
    turn._acquired = True
    if _runner.refused_on_a_substitute(turn.state, turn.session, turn.client):
        return Next.RETURN
    if _runner.refused_a_model_that_trains(turn.state, turn.session, turn.client):
        return Next.RETURN
    if parked_chat_turns.cannot_carry_on(turn.resume, turn.client):
        # The runtime serving the chat now cannot go on from the middle of a call.
        turn.session.append("error", _runner.TURN_NOT_CARRIED_ON_NOTICE, "msg msg-err")
        return Next.RETURN
    # A slash word its runtime runs (`runs_as_command`), and `/compact` on a session that holds
    # none of the chat yet (answered here), is a command: it sends the model no message, so a
    # new session's opening waits for the first one that does. Any other is a message.
    turn._compacts_nothing = turn.first_word == "/compact" and turn.is_new and not turn.resumed
    turn.is_command = turn.is_slash and (
        turn._compacts_nothing or runs_as_command(turn.client, turn.message)
    )
    return Next.NEXT


def runtime_said(turn: TurnRecord) -> None:
    """What the turn says of its runtime: the model that answers, a substitute, the tools it
    has."""
    # The model this turn runs on is the one its work may hand anything to: in an Incognito or
    # Temporary chat its tools, recall, fallbacks and the subagents it starts stay on it.
    from personalclaw.providers.provider_bridge import turn_model_ref

    memory_writes.answered_by(turn_model_ref(turn.client))
    # The chosen model could not run and another answers: said now, before the reply streams
    # (an activity line is not drawn once tool cards arrive), and stamped on the reply below
    # so a reload still says it.
    turn._substitution_note = model_substitution_notice(turn.client)
    turn._without_tools = tools_said(
        turn.state, turn.session, turn.client
    )  # a loop's turn says it, live
    if turn._substitution_note:
        turn.state.broadcast_ws(
            "activity_event",
            {
                "session": turn.session.key,
                "kind": MODEL_SUBSTITUTION_ACTIVITY_KIND,
                "text": turn._substitution_note,
            },
        )
    # Register this turn on the active-job tracker —
    # bookkeeping so the mid-turn cancel-and-replace decision can tell this
    # interactive turn apart from unattended work. Best-effort; never blocks a turn.
    try:
        from personalclaw.resilience.active_jobs import get_tracker

        get_tracker().register(turn.session.key, now=time.time())
    except Exception:
        logger.debug("active-job register failed for %s", turn.session.key, exc_info=True)
    # Display-only: when the user left the model on "auto", show the model the
    # provider actually resolved (AcpAgentProvider stores it on client._model)
    # in the status line — but do NOT write it back onto session.model. That
    # field is the USER'S selection; persisting an ACP CLI's internal default
    # (e.g. claude-code's bundle DEFAULT_MODEL "claude-opus-4-8") would clobber
    # the user's "auto"/chosen model with a model no model-provider offers,
    # which surfaces as the dropdown silently switching mid-session.
    turn.agent_label = turn.provider_agent or turn.session.agent or "default"
    if turn.session.model:
        turn.model_label = turn.session.model
    else:
        turn._prov_model = getattr(getattr(turn.client, "client", None), "_model", "") or ""
        turn.model_label = (
            turn._prov_model
            if (
                isinstance(turn._prov_model, str)
                and turn._prov_model
                and turn._prov_model != "auto"
            )
            else "auto"
        )
    # Surface WHICH backend is actually serving the turn (transparency): the
    # in-process native loop vs an external ACP CLI (claude-code /
    # codex). The user otherwise had no way to know an external backend was
    # running its own tools. Derive from the live provider: NativeAgentRuntime
    # reports provider_id "native"; ACP reports "acp:<cli>".
    turn._runtime_label = getattr(turn.client, "provider_id", "") or turn.provider_kind or "native"


async def history(turn: TurnRecord) -> Next:
    """The history the runtime is given, the posture the chat is shown, and a prompt the message
    names."""
    # WHICH of four things is true of this turn's session. ``get_or_create`` returns a pair
    # of flags, and the sentence must not collapse them:
    #   is_new and resumed        → its runner LOADED a persisted session (ACP
    #                               ``session/load``) that no message has opened → "resumed"
    #   is_new, not resumed, and
    #   this message restores the
    #   key's prior history       → the bootstrap below hands it the conversation →
    #                               "restored from history"
    #   is_new otherwise          → nothing opened it and nothing restores → "created"
    #   not is_new                → a message opened it before this turn → "continued"
    # ``is_new`` holds until a message is sent the runtime, so a command, which sends none,
    # restores nothing: the turn after it does, and says so.
    #
    # The restore is the honest boundary for a provider that cannot resume
    # (no ``loadSession``, or an id the agent refused): the conversation IS
    # continued, but from OUR compressed transcript, not the agent's own state,
    # and the two are not equivalent — the bootstrap carries user/assistant text
    # only, so anything that lived in a tool result is gone. Printing "resumed"
    # there would claim a protocol resume that did not happen; printing "created"
    # denies a restore that did. ``_restoring_history`` is computed from the very
    # transcript the bootstrap consumes (one source, so the label cannot drift
    # from the behaviour it names): THIS session's turns before the one being
    # sent — never the in-flight message, never another session's.
    # Built as a fresh runtime's turn when someone else asked for it (`_turn_history`).
    turn._prior_transcript, _apart = _runner._turn_history(
        turn.session, turn._in_flight_text, turn._prompt_depth
    )
    turn._fresh = turn.is_new or _apart
    _restores = (
        turn._fresh
        and not turn.resumed
        and not turn.is_command
        and not turn._carrying_on
        and bool(turn.state.context_builder)
    )
    if _restores and turn._prior_transcript and not _apart:
        # What the fresh runtime is handed of those turns: while the chat's background
        # summary (`bg_compress`) still describes its oldest span, the summary stands in
        # for that span. The chat itself — the buffer and the file — is never shortened.
        turn._prior_transcript = model_view(
            turn._prior_transcript, background_summary(turn.state, turn.session)
        )
    turn._restoring_history = bool(_restores and turn._prior_transcript)
    if not turn.is_new:
        _session_verb = "continued"
    elif turn.resumed:
        _session_verb = "resumed"
    elif turn._restoring_history:
        _session_verb = "restored from history"
    else:
        _session_verb = "created"
    turn.state.broadcast_ws(
        "activity_event",
        {
            "session": turn.session.key,
            "kind": "session",
            "text": f"Session {_session_verb} · {turn.agent_label} · {turn.model_label} · via {turn._runtime_label}",  # noqa: E501
        },
    )

    # ── Attached images: pixels or text, by the model that serves THIS turn ──
    # Decided here — the first point the serving runtime is known — and before the
    # turn's context is assembled, so an image sent as text is budgeted and assembled
    # exactly like any other attachment's text. Pixels are staged later, just before
    # the stream opens. Depth 0 only, like the other attachment injection.
    if turn._prompt_depth == 0 and not turn.is_slash and not turn._carrying_on:
        try:
            turn.message, turn._turn_pixels = await _runner._prepare_image_attachments(
                turn.session, turn.client, turn.message
            )
        except Exception:
            logger.warning("attached-image delivery failed", exc_info=True)

    # A conversation an app started approves nothing on its own, set here every turn, and never
    # takes the floor below (the per-agent grant is yours, for your chats).
    turn._app_chat = _runner.started_by_app(turn.session)
    if turn._app_chat:
        turn.session._agent_floor_seeded = True
        turn.session._trust = False
        turn.session._trust_reads = False
        turn.session._trust_from_floor = ""
    # Otherwise the bound agent's persistent approval floor seeds it (`_apply_approval_floor`).
    else:
        _runner._apply_approval_floor(
            turn.session,
            session_key=turn.session_key,
            agent_approval_mode=turn.agent_approval_mode,
            global_approval_mode=turn.global_approval_mode,
        )

    # The runtime runs a call unasked, and a subagent inherits that, only while the chat's
    # posture answers this turn's calls (`DashboardState.chat_policy`): its Trust and YOLO are
    # yours, so neither reaches a conversation an app started, nor a turn someone else asked
    # for, whose calls the gate below puts to you.
    turn.state.push_chat_policy(turn.session)

    # Propagate the task mode to the runtime so its tool gate (ask/plan/build)
    # holds regardless of approval — the runtime enforces it before approval,
    # so a Trust/YOLO auto-approve can't bypass a read-only posture.
    turn.state.sessions.set_task_mode(
        turn.session_key, getattr(turn.session, "_task_mode", "agent")
    )

    # Tie the agent process to this session, so its tool server names the chat it serves.
    # Keyed by ACP agent PID to avoid races between concurrent sessions.
    try:
        tie_to_session(turn.state.sessions.get_pid(turn.session_key), turn.session_key)
    except Exception:
        pass

    # ── @prompt expansion: resolve @name to SOP/prompt content ──
    if turn.message.startswith("@") and not turn.is_slash and turn._prompt_depth < 1:
        original = turn.message
        turn.message, _status = _expand_prompt_mention(
            turn.message, turn.state, turn.session, turn_row=turn._turn_row
        )
        if _status == "ok":
            await sel_log_async(
                _runner.sel().log_tool_invocation,
                session_key=turn.session_key,
                agent=_agent_label(turn.session),
                source="dashboard",
                tool_name="prompt_expansion",
                tool_kind="prompt",
                outcome="ok",
                metadata={"mention": original.split()[0], "session": turn.session.key},
            )
        elif _status in ("blocked", "too_large"):
            await sel_log_async(
                _runner.sel().log_tool_invocation,
                session_key=turn.session_key,
                agent=_agent_label(turn.session),
                source="dashboard",
                tool_name="prompt_expansion",
                tool_kind="prompt",
                outcome=_status,
                metadata={"mention": original.split()[0], "session": turn.session.key},
            )
            label = (
                "sensitive path"
                if _status == "blocked"
                else f"size limit ({MAX_PROMPT_BYTES // 1000}KB)"
            )
            turn.session.append("system", f"Prompt blocked — {label}.", "msg msg-info")
            turn.state.push_sessions_update()
            return Next.RETURN
        elif _status == "not_found":
            await sel_log_async(
                _runner.sel().log_tool_invocation,
                session_key=turn.session_key,
                agent=_agent_label(turn.session),
                source="dashboard",
                tool_name="prompt_expansion",
                tool_kind="prompt",
                outcome="not_found",
                metadata={"mention": original.split()[0], "session": turn.session.key},
            )

    turn._window = None  # the window an assembled turn resolves below
    return Next.NEXT


async def owed_context(turn: TurnRecord) -> None:
    """The context the message is owed: a cancelled turn's note, context left pending, the reply
    style, a loop's tools."""
    turn.compressed = None
    # is_new = new ACP agent/dashboard process, NOT new conversation.
    # The conversation persists across processes, so we compress its
    # history to bootstrap the fresh session's context window. The gate is
    # ``_restoring_history`` — the same value the activity line printed
    # "restored from history" from, so the sentence and the bootstrap can
    # never disagree about whether a restore happened.
    if turn._restoring_history:
        from personalclaw.context import (  # circular: context -> chat
            compress_thread_history,
        )

        turn.compressed = await compress_thread_history(
            turn._prior_transcript, turn.session_key, turn.message
        )
    # After a soft-cancel, ACP agent drops the cancelled turn from its
    # conversation log — but everything BEFORE the cancel is preserved.
    # Re-inject just the cancelled turn (user prompt + partial assistant)
    # as a preamble so the LLM remembers what was interrupted, without
    # duplicating older history. Flag lives on the session (set by
    # SessionManager.stop_turn), consumed one-shot here. Use getattr
    # for prev_turn_cancelled so test doubles don't raise on access.
    _session = getattr(turn.state.sessions, "_sessions", {}).get(turn.session_key)
    if _session is not None and getattr(_session, "prev_turn_cancelled", False):
        _session.prev_turn_cancelled = False
        turn._taken_once.append(_runner._give_back_value(_session, "prev_turn_cancelled", True))
        if turn.state.context_builder and turn.state.context_builder.conversation_log:
            from personalclaw.context import (  # circular: context -> dashboard.chat -> chat_runner (can't top-level: context imports chat at module load); circular: context -> chat -> chat_runner; circular: context -> chat  # noqa: E501
                build_cancelled_turn_preamble,
            )

            preamble = build_cancelled_turn_preamble(
                turn.state.context_builder.conversation_log, turn.session_key
            )
            if preamble:
                turn.message = _runner._ahead_of_the_request(preamble, turn.message)
    logger.info(
        "Chat session=%s is_new=%s mode=%r", turn.session.key, turn.is_new, turn.session.mode
    )
    # How the chat's helpers ended that its agent is owed (`subagent_endings`): a report
    # that could not be delivered, and a helper whose ending starts no turn (one whose
    # start she declined, say). Handed to this turn, whoever started it, ahead of its
    # message.
    owed = subagent_endings.take(turn.session)
    if owed:
        turn._taken_once.append(_runner._give_back_items(turn.session, subagent_endings.OWED, owed))
        turn.message = _runner._ahead_of_the_request("\n\n".join(owed), turn.message)
    # Drain pending context injections (silent background context
    # from apps/subagents).  Expired entries are discarded.
    if turn.session._pending_context:
        now = time.time()
        ctx_parts: list[str] = []
        delivered: list[dict] = []
        for entry in turn.session._pending_context:
            max_age = entry.get("maxAge")
            if max_age is not None:
                injected_at = entry.get("injectedAt", 0)
                if injected_at + max_age < now:
                    continue  # expired — silently discard
            source = entry.get("source", "app")
            delivered.append(entry)
            ctx_parts.append(
                f'[Background context from "{source}"]\n'
                f'{entry["content"]}\n'
                f"[End of background context]\n"
            )
        turn.session._pending_context.clear()
        turn._taken_once.append(
            _runner._give_back_items(turn.session, "_pending_context", delivered)
        )
        if ctx_parts:
            turn.message = _runner._ahead_of_the_request("\n".join(ctx_parts), turn.message, "\n")
    # Use resolved provider agent name (e.g. "personalclaw"), not the session
    # name (e.g. "default"), so build_message's is_custom check
    # correctly identifies personalclaw sessions and enables skills.
    # The voice of the reply: the reply style this turn resolves to (the conversation's,
    # its agent's or the platform's, in reply_style.REPLY_STYLE_PRECEDENCE), appended to
    # every turn it applies to with the safety rules right after it, or, when no style is
    # chosen, the identity's persona on a new chat's first turn. A chosen style wins over
    # the persona. Appended here so build_message counts it in the context budget; an
    # instruction to the model, never a second call over the reply (reply_style.py).
    from personalclaw import explanations as _ex
    from personalclaw import reply_style as _rs

    _resolved = _rs.resolve_for(turn.session)
    # How things are explained (this chat's choice, else the owner's default), sent after
    # the style's section, with the safety rules once, last (reply_style.appended).
    _explain = _ex.resolve_for(turn.session).explain
    _style = _resolved.style
    _said = _rs.notice_once(turn.session, _resolved)
    if _said:  # a chosen style that is gone
        turn.session.append("notice", _said, "msg msg-notice")
        _say = {"session": turn.session.key, "role": "notice", "content": _said}
        turn.state.broadcast_ws("chat_message", _say)
    if _style == _rs.DEFAULT:
        turn.message = _maybe_inject_persona(
            turn.message, getattr(turn.session, "color_theme", ""), turn.is_new
        )
        turn.message = _rs.appended(turn.message, _rs.DEFAULT, _explain)
    else:
        turn.message = _rs.appended(turn.message, _style, _explain)
    # Project-bound chat: on the first turn, prepend the project's
    # context — workspace, loop history, context-dir — so the session operates
    # with the project's cohesive shared context. First turn only (is_new); the
    # workspace is already the session cwd (bound at create).
    _project = place.of_session(turn.session).project_id if turn.is_new else ""
    if _project:
        _proj_pre = _runner._project_context_preamble(_project)
        if _proj_pre:
            turn.message = _runner._ahead_of_the_request(_proj_pre, turn.message)
    # Goal-loop capabilities (planner/quorum): a loop's confirmed
    # skill_ids/workflow_ids load ACTIVELY into every cycle's turn, on top
    # of passive surfacing. Looked up from the GoalLoop row keyed off the
    # ``loop-<id>`` session. Best-effort: any failure leaves them empty.
    turn._force_skill_ids = []
    turn._force_workflow_ids = []
    if getattr(turn.session, "_app", "") == "loop":
        # The unified Loop engine: ALL kinds are app="loop", keyed loop-<id>
        # (or loop-<id>-<taskid> for a parallel code task-worker, whose caps are
        # its parent loop's active stage's, same as the main worker). The active
        # phase/stage's per-cycle capabilities (∪ the always-on baseline) +
        # directive come from the kind strategy (`kinds.worker_turn`, which the
        # skill tools read too) — no per-engine branch.
        try:
            from personalclaw.loop.kinds import worker_turn

            _worker_turn = worker_turn(turn.session.key)
            turn._force_skill_ids = list(_worker_turn.skill_ids)
            turn._force_workflow_ids = list(_worker_turn.workflow_ids)
            if _worker_turn.directive:
                turn.message = _runner._ahead_of_the_request(_worker_turn.directive, turn.message)
        except Exception:
            logger.debug("loop capability lookup skipped", exc_info=True)


async def assembled(turn: TurnRecord) -> Next:
    """The message assembled: a resumed session's catch-up, the context fitted to the window,
    and its notices."""
    # ── The resumed session's recorded state, checked BEFORE assembly ──
    # A resume carries an account of what the record says already happened. If that
    # record contradicts the working tree — a file it says exists is gone — the turn
    # STOPS instead of proceeding on a false premise: continuing would hand the model an
    # account it has already been shown to be wrong about, which is worse than the
    # re-run defect the account exists to fix.
    #
    # Checked here rather than only inside `build_message` because `assemble_context`
    # quarantines a raising ENGINE to the default one; a refusal that arrived as an
    # exception through that path would be logged as an engine fault. Refusing first
    # makes the stop the user-visible thing it has to be.
    if turn.resumed:
        from personalclaw.resume_account import (
            NOT_CONSULTED,
            ResumeStateInconsistent,
            verify_resume_state,
        )

        try:
            verify_resume_state(
                session_key=turn.session_key,
                tree_root=turn.session.workspace_dir or None,
                tool_messages=NOT_CONSULTED,
            )
        except ResumeStateInconsistent as _rsi:
            _stop = (
                "Resume stopped: what this session recorded doing no longer matches "
                "the working tree, so continuing would repeat or skip work on a false "
                "premise. " + " ".join(_rsi.reasons) + " Start a new session, or restore "
                "the tree, to continue."
            )
            logger.warning("resume refusal in %s: %s", turn.session.key, _stop)
            turn.session.append("error", _stop, "msg msg-err")
            turn.state.broadcast_ws(
                "chat_message",
                {"session": turn.session.key, "role": "error", "content": _stop},
            )
            # A refused turn is an ERRORED turn — same contract as the headroom
            # refusal below: the autonudge re-arm and the goal-loop done-callback
            # both read this flag, and a refusal that read as success would let a
            # loop advance on an answer it never received.
            turn.session._last_turn_errored = True
            return Next.RETURN
    # ── ONE window for this turn, asked of the runtime that will serve it ──
    # Resolved once, BEFORE assembly, and handed to both the assembler and the budget
    # check below: they used to resolve it separately and disagreed — for the unbound
    # fallback model the check saw no model at all and passed a paste that OOM-killed
    # the gateway, and for a local runtime the assembler budgeted for a fixed 4,096
    # while the runtime served 32,768. The serving provider's own gauge divides by
    # this same number, because the resolver's first answer is the provider's.
    turn._window = await _runner.resolve_window(turn.model_label, serving=turn.client)
    # What the turn may read of your memory: none for a Temporary chat's, nor for an app's
    # conversation the app was not given it for (the check every memory read asks).
    _reach = memory_reads.reach_of(turn.state, turn.session_key)
    # Assemble via the pluggable context engine (default = the monolithic
    # build_message; a custom engine that raises is quarantined to default
    # so the turn still gets context). Active-recall + structured-
    # compaction land as engine hooks on this seam.
    #
    # On a worker thread: assembling embeds the message with the embedding model (the
    # turn's memory, its skill match, active recall), and on the event loop every other
    # request the gateway serves waited for those round trips.
    turn._assembled = await asyncio.to_thread(
        _runner.assemble_context,
        cast("ContextBuilder", turn.state.context_builder),  # `message` runs this only with one
        turn.message,
        is_new_session=turn._fresh,
        session_key=turn.session_key,
        agent=turn.provider_agent or turn.session.agent or None,
        resumed=turn.resumed,
        # The folder whose memory the turn recalls: its place's source folder.
        cwd=place.of_session(turn.session).source_folder or None,
        memory_store=turn.memory_store,
        compressed_history=turn.compressed,
        # The session's own prior turns — what a fresh runtime is restored FROM
        # when compression is not needed or fails. Handed over rather than
        # re-read from the log, which may already hold the in-flight message.
        prior_transcript=turn._prior_transcript,
        mode=turn.session.mode,
        blocks_reads=not _reach.reads,
        # The push reflex logs a volunteer event per offered record; incognito
        # allows memory reads but suppresses writes, so the reflex still runs
        # there and only its logging is silenced.
        blocks_writes=turn.session.is_restricted,
        # Active recall is an interactive-chat affordance — headless
        # worker apps (goal loops, etc.) opt out so they don't pay the
        # recall budget on every autonomous cycle.
        active_recall=getattr(turn.session, "_app", "") not in ("loop", "code"),
        system_prompt_override=turn.agent_system_prompt,
        system_prompt_suffix=turn._tm_framing,
        agent_voice=turn.agent_voice,
        # Resolve the turn's agent to the binding-id form workflow
        # scope_ref uses (native profile name | acp:<cli>/<modeId>), so
        # agent-scoped SOPs surface only on that agent's turns.
        resolved_agent_id=_runner._resolve_agent_id(
            turn.session.agent or None, turn.provider_kind, turn.provider_agent
        ),
        force_skill_ids=turn._force_skill_ids,
        force_workflow_ids=turn._force_workflow_ids,
        window=turn._window,
    )
    # ── The headroom contract, decided BEFORE the model call ──
    # The turn no longer discovers the context limit by failing at it: the seam
    # measures the assembled prompt against the serving model's real window (minus
    # the reply reserve) and gets back one of three DECLARED states.
    _headroom = _runner.check_headroom(turn._assembled, window=turn._window)
    if _headroom.state is HeadroomState.CANNOT_FIT:
        _refusal = _headroom.notice()
        logger.warning("context headroom refusal in %s: %s", turn.session.key, _refusal)
        turn.session.append("error", _refusal, "msg msg-err")
        turn.state.broadcast_ws(
            "chat_message",
            {"session": turn.session.key, "role": "error", "content": _refusal},
        )
        # A refused turn is an ERRORED turn. The autonudge re-arm and the goal-loop
        # done-callback both read this flag, and a refusal that read as success
        # would let a loop advance on an answer it never received.
        turn.session._last_turn_errored = True
        return Next.RETURN
    if _headroom.state is HeadroomState.FITS_AFTER_COMPRESSION:
        # The compression was applied to the COMPONENTS, so the verdict's text is
        # the thing that fits. Sending `_assembled.message` here would send the
        # uncompressed prompt and refute the check that just passed.
        turn._assembled.message = _headroom.text
        # …and the transparency ticker below must report the size that was really
        # injected. Left stale it would announce the pre-compression figure right
        # beside a notice saying the context shrank.
        turn._assembled.injected_chars = max(0, len(_headroom.text) - len(turn.message))
    # Told at the point it happens, not summarized afterwards: the assembly's own
    # drop notices first, then whatever the contract compressed, then the
    # pre-failure pressure signal — `notice()` returns "" when there is nothing to
    # say, so a healthy turn stays silent.
    for _note in (*turn._assembled.notices, _headroom.notice()):
        if not _note:
            continue
        logger.info("context headroom (%s): %s", turn.session.key, _note)
        turn.state.broadcast_ws(
            "activity_event",
            {"session": turn.session.key, "kind": "headroom", "text": _note},
        )
    turn.full_message = _apply_incognito_prefix(turn.session, turn._assembled.message)
    # Capture the episodic citation manifest surfaced into this turn's prompt so
    # _flush_segment can stamp it onto the assistant message's meta.
    _cited = turn._assembled.metadata.get("memory_citations")
    if isinstance(_cited, list) and _cited:
        turn.session._memory_citations = _cited
    # Same for the turn's skill allocation. The assembler
    # already reports EVERY decision in `skill_decisions`; this narrows it to
    # the ones whose content reached the prompt and drops the allocator's bookkeeping
    # (tier/cap/body/reason) the chip has no use for. Order is the allocator's own, so
    # the hover list reads in the order the skills were admitted.
    _decisions = turn._assembled.metadata.get("skill_decisions")
    if isinstance(_decisions, list):
        turn.session._skills_used = _runner._skills_sent(_decisions, _headroom)
    if turn.session._skills_used:
        _runner._mark_skills_joined(
            turn.state, turn.session, turn._in_flight_text, nested=turn._prompt_depth > 0
        )
    if turn.is_new:
        # What fed it, and whether any of it was your memory (`memory_reads.fed`).
        turn._context_fed = memory_reads.fed(turn._assembled.injected_chars, _reach)
        turn.state.broadcast_ws(
            "activity_event", {"session": turn.session.key, **turn._context_fed}
        )
    return Next.NEXT


async def message(turn: TurnRecord) -> Next:
    """The message the runtime is sent: a carried-on turn's, a command's, or one assembled with
    its context."""
    if turn._carrying_on:
        turn.full_message = ""  # its runtime is handed where the turn stood, not a message
    elif turn.is_command:
        turn.full_message = turn.message
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name="slash_command",
            tool_kind="slash",
            outcome="bypass",
            metadata={"command": turn.first_word, "session": turn.session.key},
        )
        if turn._compacts_nothing:
            await compact_before_opening(
                turn.state,
                turn.session,
                turn.client,
                model=turn.model_label,
                has_turns=bool(turn._prior_transcript),
            )
            return Next.RETURN
    elif turn.state.context_builder:

        await owed_context(turn)
        _next = await assembled(turn)
        if _next is Next.RETURN:
            return Next.RETURN
    else:
        turn.full_message = turn.message
    return Next.NEXT


async def opening(turn: TurnRecord) -> None:
    """What goes out before the prompt: a new session's opening, the prompt hooks, the steer
    source, the lifecycle."""
    if (
        turn.is_new and not turn.is_command and not turn._carrying_on
    ):  # it starts with this turn's message
        await turn._fire(HOOK_EVENT_SESSION_START, turn.session_key)
        spawn_injected = await turn._fire(HOOK_EVENT_AGENT_SPAWN, turn.session_key)
    else:
        spawn_injected = []

    # A turn carried on sends no prompt: its hooks fired when it was asked.
    injected = (
        [] if turn._carrying_on else await turn._fire(HOOK_EVENT_USER_PROMPT_SUBMIT, turn.message)
    )
    all_injected = spawn_injected + injected
    if all_injected:
        # A hook's output is read, like a command's: masked where it joins the prompt.
        hook_ctx = "\n\n".join(all_injected)
        turn.full_message = _runner._ahead_of_the_request(
            f"[Hook context]\n{hook_ctx}\n[End hook context]", turn.full_message
        )

    if turn.regenerate_hint:
        turn.full_message = f"[System: {turn.regenerate_hint}]\n\n{turn.full_message}"

    # Queue-steering: wire the runtime's steer source, so a message sent into this turn
    # (steer mode) reaches it at its next boundary: the native loop's model boundaries, an ACP
    # session's tool boundaries. Keyed by the NAMESPACED `session_key` the SessionManager
    # registers under (`dashboard:<id>`); the bare `session.key` missed every lookup.
    # `set_steer_drains` records the seam's own ANSWER for THIS turn, never `hasattr` or a
    # declared intention: `add_steer` refuses without an armed drain, so nothing is buffered
    # where nothing pulls it, and an ACP dialect that does not declare
    # `supports_mid_turn_prompt` refuses, which routes the message to the visible queue. What
    # the runtime takes it says (`EVENT_STEER`), and the chat writes it below.
    _steerable = False
    if hasattr(turn.client, "set_steer_source"):
        try:
            _steerable = bool(
                turn.client.set_steer_source(
                    lambda: turn.state.sessions.drain_steers(turn.session_key)
                )
            )
        except Exception:
            logger.debug("steer source wiring skipped", exc_info=True)
    running_turn.set_steer_drains(turn.state, turn.session, turn.session_key, _steerable)
    # Who answers the questions an agent CLI asks her on this turn (`chat_questions.arm`).
    chat_questions.arm(turn.state, turn.session, turn.client, attended=not turn._unattended_turn)
    # Whether a project secret file a file tool is refused is asked of you on this turn.
    secret_file_grants.arm(turn.client, unattended=turn._unattended_turn, app_chat=turn._app_chat)

    # `PreResponse`: declared, selectable in the hook UI, fired by nothing until
    # now. Fired BEFORE the stream is created — the last moment the catalog's description
    # ("before the agent streams its reply") is still true, since after `client.stream(...)` the
    # first tokens may already be in flight. The payload carries no message text: a
    # PreResponse hook is about the boundary, and `UserPromptSubmit` already fired with the
    # prompt for hooks that want content.
    from personalclaw.triggers.lifecycle_fire import fire as _fire_lifecycle
    from personalclaw.triggers.lifecycle_fire import pre_response_payload

    await _fire_lifecycle(
        pre_response_payload(
            session_key=turn.session.key, agent=getattr(turn.session, "agent", "") or ""
        )
    )

    # ── Screen context: drain the staged frame onto THIS turn ──
    # Deliberately here rather than beside the other injectors: the routing
    # decision needs the LIVE `client` (which entry and model serve the turn, and
    # does its runtime stage an image part?), which doesn't exist yet at the
    # attachment-injection point. Skipped for slash commands —
    # `/compact` is not a question about the user's screen, and the drain would
    # burn the frame the next real turn wants. Never re-entrant: a depth>0
    # prompt-expansion re-dispatch reaches its own `run_chat`, whose drain finds
    # the slot already empty (one-shot), so the frame can attach only once.
    if not turn.is_slash and not turn._carrying_on:
        try:
            turn.full_message = await _apply_screen_frame(
                turn.session, turn.client, turn.full_message
            )
        except Exception:
            logger.warning("screen-frame delivery failed", exc_info=True)
        # The attached images decided as pixels (`_prepare_image_attachments`) are
        # staged here, the last step before the stream opens, so a turn that failed
        # earlier never leaves an image staged for the next one.
        turn.full_message = await _runner._stage_image_attachments(
            turn.session, turn.client, turn._turn_pixels, turn.full_message
        )

    # Slash commands use _vendor.dev/commands/execute for full native output — but ONLY
    # when the bound provider says it speaks that extension. Sending it blind was
    # measured: claude-code answers `-32601` and the WHOLE TURN hard-errors, so the
    # user's `/compact` produced an error card instead of an answer. `stream_slash_command`
    # owns all three outcomes (gate → substitute, `-32601`-before-output → substitute,
    # `-32601`-after-output → refuse and say why) and reports the substitution here so a
    # user is never handed a plain-prompt answer while believing a command ran.
    # Set the moment a substitution is announced. Read by the deferred-compaction
    # branch after the loop: waiting on `wait_for_compaction` is only meaningful when
    # a real `/compact` COMMAND was dispatched. A substituted turn has no compaction
    # coming, and that branch discards the streamed answer before waiting — so left
    # ungated it would trade that error card for a 120 s stall ending in
    # "Compaction timed out.", with the answer we just produced thrown away.
    turn.slash_substituted = False


async def send(turn: TurnRecord) -> None:
    """The prompt sent: a command as one, a message as the turn's stream."""

    def _slash_notice(text: str) -> None:
        turn.slash_substituted = True
        logger.info("slash fallback (%s): %s", turn.session.key, text)
        turn.state.broadcast_ws(
            "activity_event",
            {
                "session": turn.session.key,
                "kind": SLASH_FALLBACK_ACTIVITY_KIND,
                "text": text,
            },
        )

    if turn.is_slash:  # a command on a new session is never sent as a message: it has no opening
        _in_its_place = None if turn.is_command and turn.is_new else turn.full_message
        turn.event_stream = stream_slash_command(
            turn.client, turn.message, prompt=_in_its_place, notify=_slash_notice
        )
    elif turn.resume is not None:
        # Her answer to the call it waited on, recorded as any answer of hers is.
        await _runner._record_carried_on_answer(
            turn.session,
            turn.session_key,
            turn.resume,
            allowed=turn.resume_allowed,
            why=turn.resume_why,
        )
        turn.event_stream = turn.client.resume(  # type: ignore[attr-defined]
            turn.resume["point"], allowed=turn.resume_allowed, why=turn.resume_why
        )
    else:
        # This runner says which model answered (the live line and the reply's meta below),
        # so the turn may fall back down its chain if its model fails before any output: a
        # turn someone attends, and a loop's, whose live line is its activity on the loop's page.
        # Any other unattended turn keeps the failure until where its run is read says it.
        announce_failover = getattr(turn.client, "announce_failover", None)
        if callable(announce_failover) and _runner.says_its_substitute(
            turn.session, unattended=turn._unattended_turn
        ):
            announce_failover()
        # What fills this turn's message, by part, for a runtime that keeps the conversation
        # and measures it whole (`context_parts`); one that keeps its own ignores it.
        _stage_parts = getattr(turn.client, "stage_context_parts", None)
        if callable(_stage_parts) and turn._assembled is not None:
            try:
                _stage_parts(assembly_parts(headroom_components(turn._assembled)))
            except Exception:  # noqa: BLE001 — a breakdown never costs a turn
                logger.debug("context parts staging failed", exc_info=True)
        turn.event_stream = turn.client.stream(turn.full_message)
    # Its model is asked now: the turn thinks (plans, in plan mode) until a step says more.
    chat_phase.model_asked(turn.state, turn.session)

    # ── Bidirectional sync: the linked channel thread is told of the turn, where it may be ──
    # (`_the_thread_told`: its own message's turn, and the owner's own dashboard turn in her
    # own DM; every other turn stays in the dashboard).
    if not turn.is_slash:
        turn._mirror_delivery, turn._mirror_thread, turn._mirror_chan, _mirror_note = (
            await _runner._the_thread_told(
                turn.state, turn.session_key, turn._turn_row, turn.arrived_from_channel
            )
        )
        if turn._mirror_delivery:
            try:
                if _mirror_note:
                    _mirror_msg = turn.message[:500]
                    _mirror_msg, _ = redact_exfiltration_urls(_mirror_msg)
                    _mirror_msg, _ = redact_credentials(_mirror_msg)
                    await turn._mirror_delivery.deliver_text(
                        turn._mirror_chan,
                        f"From the dashboard: _{_mirror_msg}_",
                        turn._mirror_thread,
                    )
                # Start a stream for real-time tool animations
                turn._mirror_stream_ts = (
                    await turn._mirror_delivery.start_stream(
                        turn._mirror_chan, turn._mirror_thread, initial_text="Thinking…"
                    )
                    or ""
                )
            except Exception:
                logger.debug("Failed to mirror user message to the channel", exc_info=True)

    # Turn telemetry from the terminal complete event (provider-neutral —
    # both native and ACP populate event_count/tool_call_count). Rendered as
    # the live-only "Turn complete" stats line after the loop.
    turn._turn_event_count = 0
    # _turn_tool_call_count is initialized before the try (the finally's done-branch
    # reads it on turns that raise before this block — #2856); set from the event below.
    # Cost/token accounting for the same "Turn complete" line. Captured
    # at EVENT_COMPLETE; _turn_priced is False only when nothing prices the turn
    # (`routing.rates.price_event`) → render "unpriced", never $0.00.
    turn._turn_input_tokens = 0
    turn._turn_steps = 0  # the inferences the runtime says it made, when it says
    turn._turn_output_tokens = 0
    # Kept SPLIT, never pre-summed: reads are the saving, writes are what
    # it cost — one total can express neither the hit rate nor the saved USD.
    turn._turn_cache_read_tokens = 0
    turn._turn_cache_creation_tokens = 0
    # The provider entry and model the cache saving is priced against. `_record_model` is
    # resolved INSIDE the EVENT_COMPLETE branch, so it is unbound on a turn that never
    # reported usage — these carry it out to the broadcast without that hazard.
    turn._turn_model = ""
    turn._turn_provider = ""
    # How the model that answered was chosen ("from your Code & tools chain", "picked for this
    # chat"), as the runtime that served the turn records it (`provider_bridge.how_chosen`).
    turn._turn_chosen = ""
    turn._turn_cost_usd = 0.0
    turn._turn_priced = False
    # How long the turn took, for the persisted per-turn record. Most
    # providers leave `event.duration_ms` at 0 — only a backend that reports its own
    # timing fills it — so a provider-reported value WINS and the wall clock is the
    # fallback rather than the reverse. Persisting a bare `event.duration_ms` would
    # have written "0 ms" for almost every real turn.
    turn._turn_started_at = time.monotonic()
    turn._turn_reported_duration_ms = 0
    # Which ACP CLI (if any) is serving this turn — the key the per-provider
    # not-gateable registry is enumerated under. "" for the native runtime, whose
    # tools are gated in-loop before approval (a YOLO auto-approve there never
    # reaches this gate by design, so the ungated check must NOT judge it).
    turn._acp_cli = ""
    _prov_id = str(getattr(turn.client, "provider_id", "") or "")
    if _prov_id.startswith("acp:"):
        turn._acp_cli = _prov_id[4:]
    turn._turn_agent = turn_endings.serving_agent_name(turn.client)
    running_turn.end_if_stopped_or_moved(turn.session)  # nothing awaits from here to the prompt
