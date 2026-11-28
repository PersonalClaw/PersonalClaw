"""What a tool call put to a chat's gate would do, decided by one pure function.

The order that decides a call was written out in several places, and copies drift: the chat's
gate (``dashboard.chat_runner``), a channel's own turn (``chat_trust.chat_grant``), the built-in
runtime, the helpers. Nothing could say what a call would do without making it. :func:`decide`
is that order, once: it reads only what its :class:`Call` and :class:`Context` hand it, plus the
operator ceiling and the asker rule through ``approval_grants.stands_for_work`` (unaudited), and
incident mode for YOLO's one fetch (step 17), and it writes nothing, asks nothing and runs no hook.
The gate acts on its :class:`Decision`: it asks the hooks when the decision awaits them, writes the
audit row (:func:`audit_fields`), the held and refused grants' rows, and runs, asks or refuses.

The first step that answers decides. The steps are numbered as the whole order is (design §4.1 of
#4042), so the steps later tasks fill slot in where they belong; a step this change does not take
is marked *reserved*.

1. *reserved*: the built-in runtime's tool list (#4051).
2. *reserved*: observe mode (#4051).
3. The deny-list, on the call's name and on any command it would run
   (``acp.permission_authority.screen_tool_call``): refused by the screen's control and its rule,
   or ``deny_list``, or the owner's own deny pattern (``hook_deny``).
4. The task mode (``task_modes.task_mode_denies``): refused ``task_mode``, with the mode's sentence.
5. *reserved*: the host's tool grants (#4051).
6. An invalid tool name: refused ``validation``.
7. *reserved*: a tool's own refusal (#4051).
8. An unattended turn's call past its run's bounds (``run_bounds.asked_call_reach``): refused
   ``run_bounds``.
9. The operator's blocking hooks: ``pending`` awaits them (``awaits: "hooks"``), ``blocked``
   refuses ``hook`` with their reason, ``passed`` goes on.
10. and 11. A call put to a person past every grant (``run_bounds.put_to_a_person``): a delete of a
    protected folder, a host off the allowed hosts. No grant answers it but YOLO's one fetch (step
    17); it is asked.
12. The operator's auto-approve pattern (``hooks.auto_approve_tools``, at ``LEVEL_HOOK``): run
    ``hook_pattern``.
13. What the call declares (``approval_grants.declared_answer``): run ``declared_read`` or
    ``work_asks``. Not a grant, so the ceiling does not bound it; steps 10 and 11 do.
14. Trust reads, for a call whose effective risk is ``safe``, when neither Trust nor YOLO holds
    the chat: run ``trust_reads``.
15. and 16. *reserved* (narrow grants, Trust edits #4077).
17. The chat's standing grant: its loop's own (``loop_mode``), YOLO, its Trust. None in a
    conversation an app started. YOLO, in a chat of the owner's that someone watches
    (:attr:`Context.watched`), also answers a call whose only reach past the allowed hosts is a
    fetch from hosts it names (``approval_grants.yolo_fetch_hosts``), as the chat gate does.
18. *reserved*: chat grants (#4067).
19. Nobody to ask (an unattended turn): refused ``unattended_no_one_to_ask``.
20. Ask, saying why (:data:`ASKS_BECAUSE`).

Every refusal comes before every grant. A grant the asker rule holds back (someone other than the
owner asked for the work) joins :attr:`Decision.held_for` and the order goes on; one the ceiling
refuses joins :attr:`Decision.ceiling_refused` and the order goes on. The ceiling turns a would-be
run into an ask, never into a refusal.

**The one deliberate difference from the gate it replaces:** the deny-list is asked before the task
mode (steps 3 and 4), so a call both refuse is refused by the deny-list.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from personalclaw import approval_grants

logger = logging.getLogger(__name__)

#: What a decision does with the call.
RUN = "run"
ASK = "ask"
REFUSE = "refuse"

#: What a decision waits on before it is whole: the operator's blocking hooks.
AWAITS_HOOKS = "hooks"

#: The operator's blocking hooks, as the gate has asked them about the call.
HOOKS_PENDING = "pending"
HOOKS_PASSED = "passed"
HOOKS_BLOCKED = "blocked"

#: Who holds the conversation the call is made in.
HOLDER_CHAT = "chat"

#: Why a call is asked: the closed vocabulary, each with its sentence (:func:`ask_sentence`).
ASKS_NO_GRANT = "no_grant"
ASKS_PROTECTED = "put_to_a_person"
ASKS_CEILING = "ceiling"
ASKS_SOMEONE_ELSE = "someone_else"
ASKS_APP_CONVERSATION = "app_conversation"
ASKS_BECAUSE = frozenset(
    {ASKS_NO_GRANT, ASKS_PROTECTED, ASKS_CEILING, ASKS_SOMEONE_ELSE, ASKS_APP_CONVERSATION}
)

#: The audit words of the gate's own refusals (``decided_by``), beside the grant words.
BY_TASK_MODE = "task_mode"
BY_DENY_LIST = "deny_list"
BY_OWNERS_DENY = "hook_deny"
BY_VALIDATION = "validation"
BY_RUN_BOUNDS = "run_bounds"
BY_HOOK = "hook"
BY_NO_ONE_TO_ASK = "unattended_no_one_to_ask"

#: The controls the deny-list screen refuses by (``hooks.ToolHookResult.refuse``): each names
#: itself as the refusal's word, and its rule.
SCREEN_CONTROLS = frozenset(
    {"shell_denylist", "sensitive_path", "owner_only", "protected_folder", "sandbox"}
)
#: Every ``decided_by`` a refusal of :func:`decide` writes, beside the grant words
#: (``approval_grants.DECIDED_BY_WORDS``).
REFUSAL_WORDS = (
    frozenset(
        {
            BY_TASK_MODE,
            BY_DENY_LIST,
            BY_OWNERS_DENY,
            BY_VALIDATION,
            BY_RUN_BOUNDS,
            BY_HOOK,
            BY_NO_ONE_TO_ASK,
        }
    )
    | SCREEN_CONTROLS
)


@dataclass(frozen=True)
class Call:
    """One tool call, as the gate is asked about it: a permission request's fields."""

    #: The call's title: a native tool's name, or an agent CLI's human title (``Running: …``).
    tool: str
    #: The kind an agent CLI labels the call (``execute``, ``read``…), for legibility only.
    tool_kind: str = ""
    #: The call's arguments: a native call's dict, an agent CLI's JSON text.
    input: Any = None
    #: What the call's tool declares: its risk (``safe``, ``caution``, ``destructive``, or "").
    risk: str = ""
    #: The tool declares it builds the Build mode's deliverable.
    builds: bool = False
    #: The tool declares that the work it starts asks the owner itself (``subagent_run``).
    work_asks: bool = False
    #: The session the call is made in.
    session: str = ""
    #: The permission request itself, for the readers that take one (``run_bounds``,
    #: ``declared_answer``). The fields above are read from it.
    event: Any = None


@dataclass(frozen=True)
class Context:
    """What the call is decided against: the conversation's posture as it reads now."""

    holder: str = HOLDER_CHAT
    #: Nobody watches the turn: a loop's, a schedule's.
    unattended: bool = False
    #: The app whose conversation this is, ``""`` for the owner's own. The owner's switches approve
    #: none of its calls.
    app_conversation: str = ""
    #: The chat's task mode (``agent``, ``ask``, ``plan``, ``build``).
    task_mode: str = "agent"
    #: The folder the call runs in, and the run's other roots (its workspace's given folders).
    cwd: str = ""
    roots: tuple[str, ...] = ()
    #: The operator's hook settings as they read now (``approval_grants.hooks_now``); ``None``
    #: when there is no hook manager, which approves no pattern.
    hooks_config: Any = None
    #: The operator's blocking hooks, as the gate asked them (``HOOKS_*``), and their reason.
    hooks: str = HOOKS_PENDING
    hook_reason: str = ""
    #: The chat's switches.
    trust: bool = False
    trust_reads: bool = False
    yolo: bool = False
    #: The chat is a loop's session its loop armed to run on its own grant.
    loop_mode: bool = False
    #: Someone watches the turn: the dashboard's chat runner says so of a turn that is not
    #: unattended (``approval_grants.stands_for_call``'s *watched*). Only YOLO's one fetch past the
    #: allowed hosts reads it (step 17).
    watched: bool = False
    #: Who asked for the turn's work, ``None`` to read the work running now
    #: (``memory_writes.asker``), as ``approval_grants.stands_for_work`` does.
    asked_by: Mapping[str, str] | None = None


@dataclass(frozen=True)
class Decision:
    """What the call does, and who decided it."""

    verdict: str
    #: The audit row's ``decided_by``: a grant word, a refusal's word, ``""`` for an ask (a person
    #: decides it).
    decided_by: str = ""
    #: A refusal's control and rule, for the audit row and the call's result.
    refused_by: str = ""
    refused_rule: str = ""
    #: What the model is told of a refusal, in the refusing step's own words.
    reason: str = ""
    #: Why an ask is asked (:data:`ASKS_BECAUSE`).
    asks_because: str = ""
    #: What the decision waits on (:data:`AWAITS_HOOKS`), ``""`` when it is whole.
    awaits: str = ""
    #: The grants the operator ceiling refused, and those the asker rule held for the owner, on the
    #: way.
    ceiling_refused: tuple[str, ...] = field(default=())
    held_for: tuple[str, ...] = field(default=())
    #: The step's own verdict object, for the gate's audit (the deny-list screen's).
    screen: Any = None


def replace_context(ctx: Context, **changes: Any) -> Context:
    """*ctx* with *changes*: the gate's second ask, once the hooks have said."""
    from dataclasses import replace

    return replace(ctx, **changes)


def _refuse(
    by: str, reason: str, *, refused_by: str = "", rule: str = "", screen: Any = None
) -> Decision:
    """A refusal audited *by* (its ``decided_by``), named *refused_by* to the call's result
    (:data:`~personalclaw.llm.events.REFUSED_BY_WORDS`, or the screen's control)."""
    return Decision(
        REFUSE,
        decided_by=by,
        refused_by=refused_by or by,
        refused_rule=rule,
        reason=reason,
        screen=screen,
    )


def decide(call: Call, ctx: Context) -> Decision:
    """What *call* does under *ctx*: run, ask or refuse, and who decided. Pure: it writes no audit
    row and runs no hook. A decision that raises is an ask, logged."""
    try:
        return _decide(call, ctx)
    except Exception:  # noqa: BLE001 - a decision that cannot be made asks a person
        logger.warning("deciding %r failed; it asks", call.tool[:80], exc_info=True)
        return Decision(ASK, asks_because=ASKS_NO_GRANT)


def _decide(call: Call, ctx: Context) -> Decision:
    hooks, screened = _screen(call, ctx)
    refused = _refusal(call, ctx, screened)
    if refused is not None:
        return refused
    return _answer(call, ctx, hooks, screened)


def _screen(call: Call, ctx: Context) -> tuple[Any, Any]:
    """The operator's hook settings as a manager (``None`` with none), and the deny-list screen's
    verdict on *call*: on its name, and on any command it would run. Its auto-approve is the
    operator's pattern (step 12)."""
    from personalclaw.acp.permission_authority import screen_tool_call
    from personalclaw.hooks import HookManager

    hooks = HookManager(ctx.hooks_config) if ctx.hooks_config is not None else None
    screened = screen_tool_call(
        hooks, call.tool, call.input, cwd=ctx.cwd, tool_kind=call.tool_kind, declared=call.risk
    )
    return hooks, screened


def _refusal(call: Call, ctx: Context, screened: Any) -> Decision | None:
    """Steps 3 to 9: the refusals that need no grant, and the hooks. ``None`` when none
    answers."""
    from personalclaw.hooks import TOOL_DENY
    from personalclaw.task_modes import task_mode_denies
    from personalclaw.validation import validate_tool_name

    # 3. The deny-list.
    if screened.action == TOOL_DENY:
        control = screened.audit()
        by = control.get("control") or (BY_DENY_LIST if screened.on_command else BY_OWNERS_DENY)
        reason = screened.reason or ("security policy" if screened.on_command else "policy hook")
        return _refuse(
            by,
            reason,
            refused_by=control.get("control") or BY_DENY_LIST,
            rule=control.get("rule", ""),
            screen=screened,
        )
    # 4. The task mode. Its tool kind is deliberately empty: a CLI that labels a change "read"
    # does not turn its own refusal into an allow.
    mode_says = task_mode_denies(
        ctx.task_mode, call.risk, call.tool, "", call.input, builds=call.builds
    )
    if mode_says:
        return _refuse(BY_TASK_MODE, mode_says)
    # 6. An invalid tool name.
    try:
        validate_tool_name(call.tool, call.tool_kind)
    except ValueError as exc:
        return _refuse(BY_VALIDATION, f"invalid tool name: {exc}", refused_by="unknown_tool")
    # 8. An unattended turn's call past its run's bounds.
    past = _past_bounds(call, ctx) if ctx.unattended else ""
    if past:
        return _refuse(BY_RUN_BOUNDS, past)
    # 9. The operator's blocking hooks.
    if ctx.hooks == HOOKS_PENDING:
        return Decision(ASK, awaits=AWAITS_HOOKS)
    if ctx.hooks == HOOKS_BLOCKED:
        return _refuse(BY_HOOK, ctx.hook_reason)
    return None


def _answer(call: Call, ctx: Context, hooks: Any, screened: Any) -> Decision:
    """Steps 10 to 20: the calls no grant answers, the grants, nobody to ask, and the ask."""
    from personalclaw.hooks import TOOL_AUTO_APPROVE
    from personalclaw.run_bounds import put_to_a_person
    from personalclaw.task_modes import resolve_effective_risk

    # 10. and 11. A call no grant answers, whoever would.
    to_a_person = put_to_a_person(call.event, session_key=call.session, cwd=ctx.cwd)
    held: list[str] = []
    refused: list[str] = []

    def fetch_answered(grant: str) -> bool:
        # The one exception to 10 and 11, the chat gate's own (`stands_for_call`): YOLO, in a
        # chat of the owner's someone watches, answers a call whose only reach past the allowed
        # hosts is a fetch from hosts it names.
        return bool(
            approval_grants.yolo_fetch_hosts(
                grant, session_key=call.session, event=call.event, cwd=ctx.cwd, watched=ctx.watched
            )
        )

    def stands(grant: str, level: str = approval_grants.LEVEL_AUTO) -> bool:
        if to_a_person and not fetch_answered(grant):
            return False
        if approval_grants.someone_else(grant, ctx.asked_by):
            held.append(grant)
            return False
        if not approval_grants.stands(grant, caller=call.session, level=level, audit=False):
            refused.append(grant)
            return False
        return True

    def ran(by: str) -> Decision:
        return Decision(RUN, decided_by=by, ceiling_refused=tuple(refused), held_for=tuple(held))

    # 12. The operator's auto-approve pattern.
    if (
        hooks is not None
        and screened.action == TOOL_AUTO_APPROVE
        and stands(approval_grants.HOOK_PATTERN, approval_grants.LEVEL_HOOK)
    ):
        return ran(approval_grants.HOOK_PATTERN)
    # 13. What the call declares: not a grant, but no answer to a call put to a person.
    declared = (
        ""
        if to_a_person
        else approval_grants.declared_answer(call.event, session_key=call.session, cwd=ctx.cwd)
    )
    if declared:
        return ran(declared)
    # 14. Trust reads, for a read.
    yolo = ctx.yolo and not ctx.app_conversation
    effective = resolve_effective_risk(call.risk, call.tool, call.tool_kind, call.input)
    reads = ctx.trust_reads and not ctx.trust and not yolo and effective == "safe"
    if reads and stands(approval_grants.TRUST_READS):
        return ran(approval_grants.TRUST_READS)
    # 17. The chat's standing grant.
    standing = _standing(ctx)
    if standing and stands(standing):
        return ran(standing)
    # 19. Nobody to ask.
    if ctx.unattended:
        return Decision(
            REFUSE,
            decided_by=BY_NO_ONE_TO_ASK,
            refused_by="no_one_to_ask",
            reason="an unattended run has nobody to approve it, so it was auto-denied",
            ceiling_refused=tuple(refused),
            held_for=tuple(held),
        )
    # 20. Ask.
    return Decision(
        ASK,
        asks_because=_asks(to_a_person, held, refused, ctx),
        ceiling_refused=tuple(refused),
        held_for=tuple(held),
    )


def _asks(to_a_person: bool, held: list[str], refused: list[str], ctx: Context) -> str:
    """Why a call that nothing answered is asked (:data:`ASKS_BECAUSE`)."""
    if to_a_person:
        return ASKS_PROTECTED
    if held:
        return ASKS_SOMEONE_ELSE
    if refused:
        return ASKS_CEILING
    if ctx.app_conversation:
        return ASKS_APP_CONVERSATION
    return ASKS_NO_GRANT


def _standing(ctx: Context) -> str:
    """The chat's standing grant, as ``approval_state.standing_grant`` reads it."""
    if ctx.app_conversation:
        return ""
    if ctx.loop_mode:
        return approval_grants.LOOP_MODE
    if ctx.yolo:
        return approval_grants.YOLO
    return approval_grants.TRUST if ctx.trust else ""


def _past_bounds(call: Call, ctx: Context) -> str:
    """Why an unattended turn's call reaches past its run's bounds, ``""`` when it does not
    (``chat_refusals.refuse_past_bounds``'s question)."""
    from personalclaw import run_bounds

    reach, within, scratch = run_bounds.asked_call_reach(
        call.risk,
        call.tool,
        call.tool_kind,
        call.input,
        session_key=call.session,
        workspace=ctx.cwd,
        extra_roots=list(ctx.roots),
        unattended=True,
        named=run_bounds.named_files(call.event),
    )
    return run_bounds.refusal(reach, within, scratch=scratch) if reach else ""


def ask_sentence(word: str, *, app: str = "", asked_by: Mapping[str, str] | None = None) -> str:
    """Why a call is asked, as the card says it: *word* is one of :data:`ASKS_BECAUSE`."""
    if word == ASKS_SOMEONE_ELSE:
        return approval_grants.asked_for_line(asked_by or {})
    if word == ASKS_CEILING:
        return approval_grants.refusal_sentence()
    if word == ASKS_APP_CONVERSATION:
        return (
            f"This conversation belongs to {app or 'an app'}, so your switches do not approve "
            "its calls."
        )
    if word == ASKS_PROTECTED:
        return "No setting answers this call: it reaches past what any grant may approve."
    return "Nothing set for this chat answers this call."


def audit_fields(decision: Decision) -> dict[str, str]:
    """The decision's words on the call's audit row: who decided, and a refusal's control and
    rule."""
    fields = {"decided_by": decision.decided_by} if decision.decided_by else {}
    if decision.verdict == REFUSE and decision.refused_rule:
        fields["control"] = decision.refused_by
        fields["rule"] = decision.refused_rule
    return fields
