"""A chat turn's answer to a call its runtime asks permission for (#4016).

Called by `turn_events`, over the turn's ``TurnRecord`` (`turn_state`)."""

from __future__ import annotations

import json
import logging
from typing import Any

from personalclaw import (
    approval_grants,
    memory_writes,
    pre_tool_hooks,
    run_bounds,
    secret_file_grants,
)
from personalclaw.acp import permission_authority as acp_permission_authority
from personalclaw.approval_brief import call_blast_radius, compose_action, compose_why_asked
from personalclaw.approval_confirms import call_confirms
from personalclaw.audit_subject import log_title
from personalclaw.dashboard import chat_refusals
from personalclaw.dashboard import chat_runner as _runner
from personalclaw.dashboard import turn_endings
from personalclaw.dashboard.chat_utils import (
    _agent_label,
    _broadcast_auto_tool,
    _validate_tool_name,
    task_mode_denies,
)
from personalclaw.dashboard.file_changes import _file_change_base
from personalclaw.dashboard.state import reads_only, resolve_effective_risk, tool_input_to_str
from personalclaw.dashboard.step_notes import note_refusal
from personalclaw.dashboard.turn_state import Next, TurnRecord
from personalclaw.declined_calls import declined_step
from personalclaw.hooks import TOOL_AUTO_APPROVE, TOOL_DENY
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.sel import sel_log_async
from personalclaw.turn_source import named

#: The runner's own logger: a line a phase writes is the runner's, as before the split.
logger = logging.getLogger("personalclaw.dashboard.chat_runner")


def _standing_answers(
    grant: str, session_key: str, event: Any, cwd: str, *, watched: bool
) -> tuple[bool, dict[str, Any]]:
    """Whether the chat's standing *grant* answers the call *event* asks about, run in *cwd*
    (``approval_grants.stands_for_call``; *watched*: someone watches the turn), and what its
    ``auto_approved`` row adds: the hosts past your allowed hosts YOLO answered a fetch from."""
    if not grant or not approval_grants.stands_for_call(
        grant, session_key=session_key, event=event, cwd=cwd, watched=watched
    ):
        return False, {}
    hosts = approval_grants.yolo_fetch_hosts(
        grant, session_key=session_key, event=event, cwd=cwd, watched=watched
    )
    return True, ({"yolo_fetch_hosts": list(hosts)} if hosts else {})


async def screened(turn: TurnRecord, event: Any) -> Next:
    """The gates before anyone is asked: the task mode, the deny list, the bounds, the hooks
    before a call."""
    # What the tool DECLARES is the gate's evidence: a native permission request
    # carries its tool's `risk_level` and `builds`, and an ACP CLI's frame carries
    # neither, so only its read-only shell commands pass a restricted mode.
    # tool_kind is deliberately passed EMPTY even though the frame now carries the
    # adapter's kind: a CLI that labels a mutation "read" must not turn its
    # own denial into an allow. The kind is used for legibility (card/SEL/residue)
    # — never to widen this gate.
    _tm_deny = task_mode_denies(
        turn.session,
        getattr(event, "risk_level", "") or "",
        event.title,
        "",
        event.tool_input,
        builds=bool(getattr(event, "builds", False)),
    )
    if _tm_deny:
        await turn._refuse_call(event, why=_tm_deny)
        note_refusal(turn.session, event, _tm_deny, refused_by="task_mode")
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="denied",
            request_id=event.request_id,
            tool_input=event.tool_input,
            metadata={
                "reason": f"task_mode:{turn._task_mode}",
                "decided_by": "task_mode",
                **turn._offered,
            },
        )
        return Next.CONTINUE
    # The deny-list, on the REAL command as well as the display title
    # (`screen_tool_call`, the one screen every approval path asks): an ACP
    # permission frame's title is a truncated human string ("unknown" when the
    # adapter sends none), so the patterns read on the title alone silently
    # miss `git push --force` while the card still offers it. Refused before
    # anything could approve or ask about it. An operator's auto-approve pattern is
    # decided on the command a shell call runs, never on that title. The verdict and
    # its reason go to the transcript and to the model as the call's result.
    # The folder the call's command runs in, the chat's working folder: a delete of it,
    # of the home folder or of the filesystem root is put to a person past every grant.
    turn._call_folder = str(_file_change_base(turn.session))
    # The grants tried on the way to an ask, for the card's word on why it asks (`_stands`).
    turn._tried = []
    turn.tool_result = acp_permission_authority.screen_tool_call(
        turn.state.context_builder.hooks if turn.state.context_builder else None,
        event.title,
        event.tool_input,
        cwd=turn._call_folder,
        tool_kind=event.tool_kind,
        declared=getattr(event, "risk_level", "") or "",
    )
    if turn.tool_result.action == TOOL_DENY:
        _cmd = turn.tool_result.on_command
        _deny_reason = turn.tool_result.reason or ("security policy" if _cmd else "policy hook")
        await turn._refuse_call(event, why=_deny_reason, **({} if _cmd else {"kind": "hook"}))
        # A control of the shell's own (its denylist, a credential path) is a
        # `refused` row naming the control and its rule.
        _control = turn.tool_result.audit()
        # The gate's word as `approval_decision.decide` says it: the control, or the deny list.
        note_refusal(
            turn.session, event, _deny_reason, refused_by=_control.get("control") or "deny_list"
        )
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="refused" if _control else "denied",
            request_id=event.request_id,
            tool_input=event.tool_input,
            error="denylist_command" if _cmd else "hook_deny",
            metadata={
                **turn._offered,
                **({"reason": _deny_reason} if _cmd else {}),
                "decided_by": _control.get("control", "deny_list" if _cmd else "hook_deny"),
                **_control,
            },
        )
        return Next.CONTINUE
    # An unattended turn is refused a call past its run's bounds (`run_bounds`).
    if turn._unattended_turn and await chat_refusals.refuse_past_bounds(
        turn.state,
        turn.session,
        turn.session_key,
        event,
        turn._refuse_call,
        agent=_agent_label(turn.session),
    ):
        return Next.CONTINUE
    try:
        _validate_tool_name(event.title, event.tool_kind)
    except ValueError as e:
        await turn._refuse_call(event, why=f"invalid tool name: {e}")
        note_refusal(
            turn.session, event, f"its tool name is invalid ({e})", refused_by="unknown_tool"
        )
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="denied",
            request_id=event.request_id,
            tool_input=event.tool_input,
            error=f"validation_failed: {e}",
            metadata={"decided_by": "validation", **turn._offered},
        )
        return Next.CONTINUE
    # The operator's blocking hooks (`pre_tool_hooks`), once, before anything can
    # approve the call or ask about it: an operator's pattern, what the call declares,
    # Trust reads, Trust, YOLO or a person. Every path asks them at this step, the
    # built-in runtime included, and a call it asks about met them there. A hook that
    # blocks the call, or that fails to run, refuses it here.
    _hooks_said = await pre_tool_hooks.on_request(
        event,
        agent=turn.session.agent or None,
        store=turn.state._hook_store,
        on_results=turn._show_hook_results,
        cwd=_runner.hook_folder_of(turn.session),
    )
    if _hooks_said.refused:
        await turn._refuse_call(event, why=_hooks_said.refusal, kind="hook")
        note_refusal(turn.session, event, _hooks_said.note, refused_by="hook")
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            request_id=event.request_id,
            tool_input=event.tool_input,
            **_hooks_said.audit_row(**turn._offered),
        )
        return Next.CONTINUE
    return Next.NEXT


def _stands(
    turn: TurnRecord, event: Any, grant: str, level: str = approval_grants.LEVEL_AUTO
) -> bool:
    """Whether *grant* answers this call without asking (``approval_grants.stands_for_call``),
    kept as tried: a call it does not answer says why it asks from what was tried
    (``approval_grants.asks_because_of``)."""
    turn._tried.append((grant, level))
    return approval_grants.stands_for_call(
        grant, session_key=turn.session_key, event=event, cwd=turn._call_folder, level=level
    )


async def unasked(turn: TurnRecord, event: Any) -> Next:
    """A call let through with nobody asked: a grant that covers it, a mode that does not ask."""
    # An operator's auto-approve pattern is a grant at the `hook_based` level: a
    # `hook_based` ceiling lets it stand, an `ask` one sends the call on to ask.
    if (
        turn.state.context_builder
        and turn.tool_result.action == TOOL_AUTO_APPROVE
        and _stands(turn, event, approval_grants.HOOK_PATTERN, approval_grants.LEVEL_HOOK)
    ):
        await turn._let_through(event)
        _tool_title = _broadcast_auto_tool(turn.state, turn.session, event)
        turn.state.broadcast_ws(
            "activity_event",
            {
                "session": turn.session.key,
                "kind": "permission",
                "text": f"Auto-approved: {_tool_title}",
            },
        )
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=_tool_title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            tool_input=event.tool_input,
            metadata={
                **turn._offered,
                "reason": approval_grants.HOOK_PATTERN,
                "decided_by": approval_grants.HOOK_PATTERN,
            },
        )
        _runner._settle_granted(
            turn.state,
            turn.session,
            tool=event.title,
            tool_input=event.tool_input,
            grant=approval_grants.HOOK_PATTERN,
        )
        return Next.CONTINUE
    # YOLO is your switch, for your chats: an app's conversation approves nothing on
    # its own, which the posture above already put in `session._trust`.
    yolo_active = not turn._app_chat and turn.state.is_yolo_active()
    # Effective risk of THIS call (per-invocation): the tool's declared
    # risk downgraded to safe when it's a read-only invocation. The
    # single source of truth (task_modes.resolve_effective_risk) — also
    # surfaced to the user on the approval card below.
    turn.effective_risk = resolve_effective_risk(
        getattr(event, "risk_level", "") or "",
        event.title,
        event.tool_kind,
        event.tool_input,
    )
    # A call whose tool declares it only reads, or that what it starts asks the owner
    # itself, asks nobody, as a native call to it never does: an ACP CLI asks the host
    # about every call, so the host answers this one itself
    # (`approval_grants.declared_answer`, whoever's conversation it is). The
    # DECLARATION decides, never the effective risk: a read-only shell command is
    # Trust reads' to approve below, as it is in a native chat.
    #
    # Trust reads approves an EFFECTIVE-SAFE call — which, with declared reads
    # answered here, is a read-only shell command. A tool that declares nothing
    # (an ACP CLI's own, an untrusted MCP server's) is CAUTION, so it prompts like
    # every other change.
    _unasked_by = approval_grants.declared_answer(
        event, session_key=turn.session_key, cwd=turn._call_folder
    )
    if (
        not _unasked_by
        and turn.session._trust_reads
        and not turn.session._trust
        and not yolo_active
        and turn.effective_risk == "safe"
        and _stands(turn, event, approval_grants.TRUST_READS)
    ):
        _unasked_by = approval_grants.TRUST_READS
    if _unasked_by:
        await turn._let_through(event)
        _tool_title = _broadcast_auto_tool(turn.state, turn.session, event)
        turn.session.append(
            "tool",
            f"{_tool_title}",
            "msg msg-tool",
            meta=(
                {
                    "tool_call_id": event.tool_call_id,
                    "purpose": redact_credentials(
                        redact_exfiltration_urls((event.tool_purpose or "")[:200])[0]
                    )[0],
                }
                if event.tool_call_id
                else None
            ),
        )
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            tool_input=event.tool_input,
            metadata={
                **turn._offered,
                "reason": _unasked_by,
                "risk": turn.effective_risk,
                "decided_by": _unasked_by,
            },
        )
        _runner._settle_granted(
            turn.state,
            turn.session,
            tool=event.title,
            tool_input=event.tool_input,
            grant=_unasked_by,
        )
        return Next.CONTINUE
    # The chat's posture (its loop's own grant, YOLO, its Trust) auto-approves, if the
    # call is in work you asked for (`approval_grants`, rule 4) and the operator ceiling
    # lets that grant stand. In a turn someone else asked for it is asked below.
    _standing = turn.state.standing_grant(turn.session)
    if _standing:
        # Kept as tried, for the card's word on why it asks (`_stands`).
        turn._tried.append((_standing, approval_grants.LEVEL_AUTO))
    _answered, _fetched = _standing_answers(
        _standing, turn.session_key, event, turn._call_folder, watched=not turn._unattended_turn
    )
    if _answered:
        await turn._let_through(event)
        _tool_title = _broadcast_auto_tool(turn.state, turn.session, event)
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=_tool_title,
            tool_kind=event.tool_kind,
            outcome="auto_approved",
            request_id=event.request_id,
            tool_input=event.tool_input,
            # Record the effective risk of a blanket auto-approval so a
            # security auditor can see a DESTRUCTIVE tool ran under trust/
            # YOLO without a human prompt — the highest-value audit signal
            # under the "risk is an indicator, floor covers everything" model.
            metadata={
                **turn._offered,
                "reason": _standing,
                "risk": turn.effective_risk,
                "decided_by": _standing,
                **_fetched,
            },
        )
        _runner._settle_granted(
            turn.state,
            turn.session,
            tool=event.title,
            tool_input=event.tool_input,
            grant=_standing,
        )
        return Next.CONTINUE
    return Next.NEXT


async def refused(turn: TurnRecord, event: Any) -> Next:
    """A call refused with nobody asked."""
    if turn.refused_as:
        if turn.refused_as == "rejected":  # her Deny refused it too
            turn._declined = declined_step(event.title, event.tool_input)
            turn.session._last_turn_declined.append(turn._declined)
        await turn._refuse_call(event, turn.refused_as)
        turn._answer = turn_endings.refusal_answered(turn.client, event.request_id)
        turn._title, _ = redact_exfiltration_urls(event.title)
        turn._title, _ = redact_credentials(turn._title)
        turn._purpose = redact_credentials(
            redact_exfiltration_urls((event.tool_purpose or "")[:200])[0]
        )[0]
        # Merged into the call's card by its id: the answer sent goes on the audit row.
        turn.session.append(
            "tool",
            f"{turn._title} ({_runner._UNRUN_STEP_WORDS[turn.refused_as]})",
            "msg msg-tool",
            meta=(
                {"tool_call_id": event.tool_call_id, "purpose": turn._purpose}
                if event.tool_call_id
                else None
            ),
        )
        # Mark the permission as resolved so the card says how it ended
        turn.perm_meta = {
            "request_id": str(event.request_id),
            "tool_call_id": event.tool_call_id or "",
            "resolved": turn.refused_as,
        }
        turn.session.append("permission", turn._title, json.dumps(turn.perm_meta))
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            # Each word spelled out, not `refused_as`, so the outcome census
            # (`tests/test_audit_outcome_families.py`) can read what this row writes.
            outcome=(
                "expired"
                if turn.refused_as == "expired"
                else ("cancelled" if turn.refused_as == "cancelled" else "rejected")
            ),
            request_id=event.request_id,
            tool_input=event.tool_input,
            metadata={
                **turn._offered,
                "reason": "batch_rejection",
                "decided_by": (
                    approval_grants.NOBODY
                    if turn.refused_as in ("expired", "cancelled")
                    else approval_grants.YOU
                ),
                **({"answered": turn._answer["answered"]} if turn._answer else {}),
            },
        )
        logger.warning("AUTO-REJECTED tool=%r (batch rejection)", log_title(event.title))
        return Next.CONTINUE
    return Next.NEXT


async def ask(turn: TurnRecord, event: Any) -> Next:
    """The person asked, and her answer awaited."""
    # UNATTENDED FAIL-FAST, the last gate before the wedge, and
    # deliberately LAST: see `chat_refusals.refuse_unattended`.
    if turn._unattended_turn:
        await chat_refusals.refuse_unattended(
            turn.state,
            turn.session,
            turn.session_key,
            event,
            turn._refuse_call,
            agent=_agent_label(turn.session),
            said="an unattended run has nobody to approve it, so it was auto-denied",
            reason="unattended_fail_fast",
            decided_by="unattended_no_one_to_ask",
            refused_by="no_one_to_ask",
            risk=turn.effective_risk,
            why=turn_endings.UNATTENDED,
            kind="user",
        )
        return Next.CONTINUE
    # Interactive approval — send to frontend, wait for decision
    turn.perm_meta = {
        "request_id": str(event.request_id),
        "tool_call_id": event.tool_call_id or "",
    }
    if event.tool_input:
        # The native loop hands us a parsed dict; ACP agents hand us a
        # JSON string. The redact guards and the approval-card contract
        # (state rehydration + frontend) both require a string, so
        # coerce before scanning.
        input_text = tool_input_to_str(event.tool_input)
        # Security: scan for exfiltration URLs and credentials
        sanitized, _ = redact_exfiltration_urls(input_text)
        sanitized, _ = redact_credentials(sanitized)
        turn.perm_meta["tool_input"] = sanitized
    # Whether this call is established as a read, for the card's blast-radius
    # derivation (#2821): its tool declares it only reads, or it runs a command
    # screened read-only. Every other call is the change it may be, so this is a
    # yes or a no, never a third "unknown" (`task_modes.reads_only`).
    read_only = reads_only(
        event.title,
        event.tool_kind,
        event.tool_input,
        getattr(event, "risk_level", "") or "",
    )
    # Persisted spelling is "1"/"" — the string a session transcript's `cls` column
    # carries and rehydrating history reads. The live wire below carries a boolean.
    turn.perm_meta["is_read_only"] = "1" if read_only else ""
    # What the call can touch (the card's chips), from the reading that gives its risk.
    turn.perm_meta["blast_radius"] = blast_radius = call_blast_radius(event)
    # Effective risk of this call (computed above) — a user-facing
    # INDICATOR on the card so the human can weigh the decision. On this
    # surface it does not gate execution (an explicit trust/YOLO still
    # auto-approves everything), but since #506 it DOES gate how far the
    # answer may reach: the card withholds the standing-grant scopes on a
    # destructive call until the user widens them deliberately.
    turn.perm_meta["risk"] = turn.effective_risk
    turn.perm_meta["reach"] = _reach_note = run_bounds.event_note(
        event, turn.session_key, cwd=turn._call_folder
    )
    # The second confirmation an Approve asks before the call runs, worked out once
    # here from what the call's tool declares (`approval_confirms`): the runtime
    # resolved the declaration, PersonalClaw's own tools classified, and an agent
    # CLI's own tools declare nothing.
    _confirms = call_confirms(
        getattr(event, "risk_level", "") or "",
        event.title,
        event.tool_kind,
        event.tool_input,
        cwd=turn._call_folder,
        consequences=getattr(event, "consequences", None),
        tells_owner=bool(getattr(event, "tells_owner", False)),
        named_files=tuple(getattr(event, "named_files", ()) or ()),
    )
    turn.perm_meta["confirms"] = list(_confirms)
    turn.perm_meta.update(secret_file_grants.card_meta(event))
    # Who asked for this turn, when it was not you: the card names them, offers your
    # answer for this call alone, and every row of the ask says who it was
    # (`approval_grants`, rule 4).
    _someone = memory_writes.asker()
    _asked_for = approval_grants.asked_for_line(_someone)
    turn._asked_by = {"asked_by": named(_someone)} if _someone else {}
    if _asked_for:
        turn.perm_meta["asked_for"] = _asked_for
    # The call in words, with its facts and the change it makes, and why it is asked: composed
    # once here, from the raw call, for every surface (`approval_brief.compose_action`).
    turn.perm_meta["action"] = compose_action(
        event.title,
        event.tool_kind,
        event.tool_input,
        declared=getattr(event, "risk_level", "") or "",
        cwd=turn._call_folder,
        named_files=tuple(getattr(event, "named_files", ()) or ()),
        declared_change=getattr(event, "file_change", None),
    )
    turn.perm_meta["why_asked"] = compose_why_asked(
        approval_grants.asks_because_of(
            event,
            session_key=turn.session_key,
            cwd=turn._call_folder,
            tried=turn._tried,
            asked_by=_someone,
            app_conversation=turn._app_chat,
            watched=not turn._unattended_turn,
        ),
        app=turn._app_chat,
        asked_by=_someone,
    )
    # Whether "Always for this agent" can actually persist, and onto WHICH
    # agent — the fact the card needs BEFORE the user picks that scope (#541).
    # Without it the card promised "in this chat and future ones"
    # unconditionally, including for a reserved system agent or an ACP-bound
    # chat where the grant expires with the session.
    #
    # Resolved HERE rather than once per session, and from a fresh config: the
    # promise is about the file, and the agent could have been created or
    # removed since the session opened. `api_chat_session_approve` re-resolves
    # it at decision time through the same owner and reports what actually
    # happened, so this value is honest COPY and that one is the authority.
    try:
        from personalclaw.agents.defaults import persistable_grant_target

        turn.perm_meta["grant_agent"] = persistable_grant_target(
            turn.session.agent or "", _runner.AppConfig.load()
        )
    except Exception:  # noqa: BLE001 — an unreadable config means "cannot promise"
        turn.perm_meta["grant_agent"] = ""
    # What a Deny does when it does more than decline the call, said before it.
    _deny_effect = turn_endings.deny_effect(turn.client, event.request_id, turn._turn_agent)
    if _deny_effect:
        turn.perm_meta["deny_effect"] = _deny_effect
    turn.session.append(
        "permission",
        event.title,
        json.dumps(turn.perm_meta),
    )
    # Her answer, waited for on every surface (`_await_her_answer`).
    turn.outcome, turn.timed_out, turn.yolo_wait = await _runner._await_her_answer(
        turn.state,
        turn.session,
        turn.client,
        event,
        turn.perm_meta,
        effective_risk=turn.effective_risk,
        read_only=read_only,
        blast_radius=blast_radius,
        reach=_reach_note,
        deny_effect=_deny_effect,
        asked_for=_asked_for,
        confirms=_confirms,
        asked_for_by=turn.asked_for_by,
    )
    if turn.outcome == "approved_trust_reads":
        turn.session._trust_reads = True
        turn.session._trust_from_floor = ""  # yours now, not a floor's to withdraw
        turn.outcome = "approved"
    return Next.NEXT


async def answered(turn: TurnRecord, event: Any) -> Next:
    """Her answer, carried out."""
    if turn.outcome == "approved":
        await turn._let_through(event)
        _approved_title, _ = redact_exfiltration_urls(event.title)
        _approved_title, _ = redact_credentials(_approved_title)
        turn.session.append(
            "tool",
            f"{_approved_title}",
            "msg msg-tool",
            meta=(
                {
                    "tool_call_id": event.tool_call_id,
                    "purpose": redact_credentials(
                        redact_exfiltration_urls((event.tool_purpose or "")[:200])[0]
                    )[0],
                }
                if event.tool_call_id
                else None
            ),
        )
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            outcome="approved",
            request_id=event.request_id,
            tool_input=event.tool_input,
            metadata={
                **turn._offered,
                "reason": "interactive",
                "risk": turn.effective_risk,
                "decided_by": approval_grants.YOU,
                **turn._asked_by,
            },
        )
    else:
        # `cancelled` is the turn being stopped while it waited (see
        # `DashboardState.cancel_approval`), and `expired` is its window closing with
        # nobody there. Neither is a person's Deny, so neither is written up as one:
        # not in the transcript row, the chat's record of the step, not in the audit
        # row, whose Denied filter would otherwise return it, and not on the channel's
        # progress line.
        ended_as = (
            "cancelled"
            if turn.outcome == "cancelled"
            else ("expired" if turn.timed_out else "rejected")
        )
        # An ask that lapsed on YOLO's shorter wait tells the agent so, in PersonalClaw's own
        # words, naming nothing of the call: carry on without it, or say what it needs.
        lapsed = turn_endings.yolo_lapse_words(turn.yolo_wait) if ended_as == "expired" else ""
        if lapsed:
            await turn._refuse_call(event, ended_as, why=lapsed, kind="user")
        else:
            await turn._refuse_call(event, ended_as)
        how = (
            turn_endings.yolo_lapse_step(turn.yolo_wait)
            if lapsed
            else _runner._UNRUN_STEP_WORDS[ended_as]
        )
        # The agent's own option the refusal answered with, on the step and the audit.
        turn._answer = turn_endings.refusal_answered(turn.client, event.request_id)
        turn.session.append(
            "tool",
            f"{event.title} ({how})",
            "msg msg-tool",
            meta={"detail": turn._answer["detail"]} if turn._answer else None,
        )
        if ended_as == "rejected":
            turn._deny_note = turn_endings.stopped_after_deny_notice(
                turn._turn_agent, _runner._redact_text(event.title)
            )
            turn._you_denied = True
            turn._declined = declined_step(event.title, event.tool_input)
            turn.session._last_turn_declined.append(turn._declined)
        await sel_log_async(
            _runner.sel().log_tool_invocation,
            session_key=turn.session_key,
            agent=_agent_label(turn.session),
            source="dashboard",
            tool_name=event.title,
            tool_kind=event.tool_kind,
            # Spelled out, not `ended_as`, for the outcome census (as above).
            outcome=(
                "expired"
                if ended_as == "expired"
                else ("cancelled" if ended_as == "cancelled" else "rejected")
            ),
            request_id=event.request_id,
            tool_input=event.tool_input,
            metadata={
                **turn._offered,
                "reason": "interactive",
                "risk": turn.effective_risk,
                "decided_by": (
                    approval_grants.NOBODY
                    if ended_as in ("expired", "cancelled")
                    else approval_grants.YOU
                ),
                **({"answered": turn._answer["answered"]} if turn._answer else {}),
                **turn._asked_by,
            },
        )
        # Refuse the requests already waiting behind this one the same way, and continue
        # the loop instead of breaking, so they are marked too.
        turn.session._batch_rejected = ended_as
        logger.warning(
            "PERM REJECTED tool=%r outcome=%r — auto-rejecting remaining batch",
            log_title(event.title),
            ended_as,
        )
        return Next.CONTINUE
    return Next.NEXT


async def on_permission(turn: TurnRecord, event: Any) -> Next:
    """A call the runtime asks permission for, answered."""
    # This call DID reach the host gate — it is not part of the ungated
    # residue no matter which way the gate decides below.
    if event.tool_call_id:
        turn._gated_tool_calls.add(event.tool_call_id)
        turn._ungated_candidates.pop(event.tool_call_id, None)
    # The answers the agent offered, on every decision row below (`offered`).
    turn._offered = turn_endings.offered(event.options)
    # Permission breaks tool grouping
    turn.in_tool_group = False
    # Flush accumulated text as a finalized segment before the
    # permission flow so the frontend renders them in order.
    if turn.assistant_text:
        _runner._flush_segment(turn.state, turn.session, turn.assistant_text)
        turn.assistant_text = ""
    # Task-mode gate (orthogonal to the approval gate below). Runs FIRST:
    # task mode decides WHICH tools may run; approval decides whether they
    # auto-approve. The native runtime enforces the SAME gate before
    # approval (so Trust/YOLO can't bypass it); this path is the universal
    # enforcement for ACP runtimes, which gate via their own protocol +
    # only reach here when they request approval. plan/ask/build all flow
    # through the shared gate (plan now allows read-only inspection).
    turn._task_mode = getattr(turn.session, "_task_mode", "agent")
    _next = await screened(turn, event)
    if _next is Next.CONTINUE:
        return Next.CONTINUE
    _next = await unasked(turn, event)
    if _next is Next.CONTINUE:
        return Next.CONTINUE
    # A request sent together with a refused one is refused the way it was: a Deny,
    # or no answer in time, or the turn being stopped. The batch ends where the loop
    # above clears it; a stopped turn's lasts until the turn ends.
    turn.refused_as = getattr(turn.session, "_batch_rejected", "")
    _next = await refused(turn, event)
    if _next is Next.CONTINUE:
        return Next.CONTINUE
    _next = await ask(turn, event)
    if _next is Next.CONTINUE:
        return Next.CONTINUE
    _next = await answered(turn, event)
    if _next is Next.CONTINUE:
        return Next.CONTINUE
    return Next.NEXT
