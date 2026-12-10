"""Who may approve a call without asking anyone, decided when the call is made.

A tool call or a spawn that needs approval is settled one of two ways. A person ANSWERS it (Allow,
Deny, or nobody in time), or a GRANT approves it without asking: the chat's Trust, YOLO, "trust
reads", an agent's "Always allow", a spawn's own ``approval_mode: "auto"``, the Allow a trigger
that starts an agent was given, the owner's Approval mode "Auto", the operator's hook settings and
patterns, the gateway's ``--approval`` flag.
This module owns the three rules every grant is held to, because each was broken somewhere:

1. **It is read when the call is made.** A grant is the owner's setting as it is NOW. The subagent
   manager copied ``agent.approval_mode`` when the gateway started, and the hook settings were
   built into one object at startup that nothing reloaded, so a change in Settings reached the next
   call only after a restart — and a revoked grant kept approving, the direction a security
   setting must never fail in. The readers here load the setting per call.
2. **The operator ceiling bounds it.** ``governance/ceiling.json``'s ``approval`` scope is the
   operator's hard bound: ``ask`` says no run on this machine approves anything without a person,
   whatever a toggle, an agent profile, a spawn argument, a workflow node or a trigger's action
   says (``guardrails.policy.ceiling_permits_approval``). Only the subagent's tool-approval grant
   consulted it; the spawn gate, the chat, the gateway's relay and the runtime's own policy did
   not. :func:`stands` is the ceiling's question, which each of them asks now (with rule 4,
   through :func:`stands_for_work`), and a refusal is audited, so a downgraded grant is never
   indistinguishable from one never asked for.
3. **What decided is written down.** A grant's name is a closed vocabulary (the constants below),
   so the audit row of every decision can say who decided it — a person, a named grant, or nobody —
   and an Inbox note a grant settled can say which one did.
4. **Her grants answer only what she asks for.** The owner's own standing grants
   (:data:`OWNERS_OWN`: a chat's Trust, Trust reads and YOLO, an agent's "Always allow", her
   Approval mode "Auto", her chat's Trust as a subagent it started holds it) are hers, for what
   she asks. A turn someone else asked for (a colleague's message in a shared thread, a
   correspondent's, a program's: ``memory_writes.asker``), and the work such a turn starts, is
   answered by none of them, on every runtime: its call is asked of her, the card naming who
   asked, and the hold is audited, naming them too. What a call's tool declares, the operator's
   hook settings and patterns, and a grant given for that one run (a loop's Mode, an
   automation's or a run's own approval mode, a trigger's Allow) answer as before.
   :func:`stands_for_work` is that question, which every grant that answers a call asks.

The other way a call is settled, a person's answer, waits one window wherever it is asked
(:func:`approval_window_secs`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from personalclaw.hooks import HooksConfig

logger = logging.getLogger(__name__)

_Relay = TypeVar("_Relay")

# ── Who decided (the `decided_by` of an audit row, and `refs.retry_by` on an Inbox note) ──────

#: A person answered: the owner, from a chat's card, the Inbox, Home, Mission Control, the phone
#: or a channel.
YOU = "you"
#: Nobody did: the approval's window closed, or the work that asked was stopped first.
NOBODY = "nobody"
#: The call's own declaration: its tool declares it only reads, and a read asks nobody. A
#: native runtime never asks about one; an ACP CLI asks the host about every call, so the host
#: approves one of these itself. Not a grant, so the operator ceiling does not bound it, just as
#: it does not make a native runtime ask about a read.
DECLARED_READ = "declared_read"
#: The call's own declaration that what it starts asks the owner itself
#: (``tool_providers.base.WORK_ASKS_META_KEY``): ``subagent_run``, whose one subagent's start, or
#: whose batch's one ask naming every task, is what asks her. A native runtime never asks about
#: such a call; an ACP CLI asks the host, so the host answers it itself. Not a grant, so the
#: operator ceiling does not bound it, as with a declared read: what the call starts is asked, or
#: started by a grant the ceiling bounds.
WORK_ASKS = "work_asks"

#: The chat's own Trust (its toggle, or "This chat" on an approval card).
TRUST = "trust"
#: YOLO: the chat pill, the Settings switch, a channel's ``!yolo``.
YOLO = "yolo"
#: "Trust reads": read-only tools only.
TRUST_READS = "trust_reads"
#: An agent's persisted "Always allow for this agent" (``AgentProfile.approval_mode = "auto"``).
AGENT_FLOOR = "agent_floor"
#: The chat that started a subagent is trusted.
PARENT_TRUST = "parent_trust"
#: The spawn's own ``approval_mode: "auto"``: an automation's action, an unattended run's stage.
APPROVAL_MODE = "approval_mode"
#: A loop's own grant to its sessions, given for that loop's run: the Mode an Unattended loop was
#: started under, or "This loop" on one of the run's approval cards
#: (``loop.posture.runs_on_its_loops_grant``).
LOOP_MODE = "loop_mode"
#: The owner allowed the trigger's action to run (the create dialog, the editor, the Triggers
#: page's switch or its Allow), and the action starts an agent: the agent starts on that yes. It
#: covers the start only; the agent's own calls ask as any agent's do
#: (`triggers.grants.allows_its_agent`).
TRIGGER = "trigger_grant"
#: The owner allowed this heartbeat task (the Triggers page's Allow, or the owner's own save of it
#: in the Files editor): it runs with the owner's agent's tools, with nobody watching
#: (``heartbeat.consent``). Each call it makes is approved on that yes once the deny-list and the
#: operator's blocking hooks let it, except a call only a person may answer
#: (``run_bounds.put_to_a_person``), which nobody is there to answer, so it is refused.
HEARTBEAT_TASK = "heartbeat_task"
#: The owner's Settings → Agent defaults → Approval mode "Auto", for an agent no chat started. The
#: mode ships asking, so this stands only once the owner has chosen it (:func:`setting_grant`).
SETTING = "setting"
#: ``hooks.auto_approve_subagent_spawn``, which starts a subagent and covers the start alone (the
#: agent's own calls are decided as any agent's are), or ``hooks.auto_approve_subagent_tools``,
#: which approves a subagent's own calls.
HOOK_SETTING = "hook_setting"
#: A pattern in ``hooks.auto_approve_tools``.
HOOK_PATTERN = "hook_pattern"
#: ``hooks.auto_approve_sources`` lists the asking source.
SOURCE = "source"
#: The gateway was started with ``--approval yolo`` or ``--approval reads``.
CLI = "cli"
#: An app's background task starting on the ``agent`` permission the owner agreed to at install
#: (`subagent.SubagentManager._spawn_grant`), and so does any agent that task starts: a subagent,
#: a batch of them (`workflows.batch_start`), the steps of a run it starts (`apps.app_work`). It
#: covers the start alone: no agent tier approves the task's calls, so each one that needs
#: approval asks.
APP = "app_grant"
#: A workflow step the owner chose "always allow" for earlier in the run.
REMEMBERED = "remembered"
#: The owner allowed this same start of a workflow step before the gateway restarted or the run
#: was paused, and the step is resuming the attempt that answer was for
#: (`workflows.models.NodeInstance.approved_request`). It covers that one start, within the step's
#: time limit; the agent's own calls ask as any agent's do.
APPROVED_BEFORE_RESUME = "approved_before_resume"
#: A subagent batch's start was allowed, once, for all its tasks (`workflows.batch_start`): by her
#: answer to its one ask, which named each task and what each may change, or, for a batch that only
#: reads, by the grant that starts its chat's subagents (an app's batch: :data:`APP`). Each task
#: starts on that, and asks nobody again. It covers the starts only; each task's own calls ask as
#: any agent's do.
BATCH_ALLOWED = "batch_allowed"
#: Her Allow of a subagent batch, for a call of one of its tasks inside what the batch's ask showed
#: (`batch_task_scope.covers`): a read that names nothing outside the task's folder, or an edit of
#: files inside it. Only her own answer to the ask (:func:`batch_allowed_by_her`), never a grant
#: that started a batch that only reads, and never an app's batch; every other call of the task
#: asks.
BATCH_TASK = "batch_task"
#: A workflow run's own gate policy for an origin nobody watches (a schedule, an event).
GATE_POLICY = "gate_policy"
#: An ACP agent's own permission mode that makes its CLI approve its own calls
#: (``bypassPermissions``, ``acceptEdits``…), forwarded for an unattended session
#: (``acp.permission_authority.sanitize_mode``).
ACP_MODE = "acp_mode"
#: A session's approval policy that tells its runtime not to ask at all (``auto``/``yolo``/
#: ``acceptEdits``), whichever of the grants above set it (``session._bounded_policy``).
SESSION_POLICY = "session_policy"
#: The triage digest running a trivial-tier proposal, or one a taught always-approve rule
#: matched, without asking (``proactive.autoexec``).
AUTO_EXECUTE = "auto_execute"
#: A subagent's result announced in the chat that started it: that turn's calls approve on their
#: own (``gateway.injection_approval_policy``).
INJECTION = "result_injection"
#: The gateway has nowhere to ask (no dashboard, no channel), so nobody can say yes: it names the
#: refusal of a call no grant covered, never an approval.
NO_SURFACE = "no_approval_surface"
#: The eval runner's own allowlist: its read-only tools, and file reads outside sensitive paths.
#: It also names the runner's refusal of every other call (`eval.runner`).
EVAL_SAFE_TOOLS = "eval_safe_tools"

#: What a call's own result says when no approval decided it (``llm.events.unasked_reason``).
NO_APPROVAL_NEEDED = "no_approval_needed"

#: Every word an audit row's ``decided_by`` may say that a person, nobody or a grant decided: the
#: closed vocabulary rule 3 asks for, which ``tests/test_decision_words_both_ways.py`` reads both
#: ways (every word ``approval_decision.decide`` returns is here, and every word here has a
#: producer). A gate's own refusals have their words beside it
#: (``approval_decision.REFUSAL_WORDS``).
DECIDED_BY_WORDS = frozenset(
    {
        YOU,
        NOBODY,
        DECLARED_READ,
        WORK_ASKS,
        TRUST,
        YOLO,
        TRUST_READS,
        AGENT_FLOOR,
        PARENT_TRUST,
        APPROVAL_MODE,
        LOOP_MODE,
        TRIGGER,
        HEARTBEAT_TASK,
        SETTING,
        HOOK_SETTING,
        HOOK_PATTERN,
        SOURCE,
        CLI,
        APP,
        REMEMBERED,
        APPROVED_BEFORE_RESUME,
        BATCH_ALLOWED,
        BATCH_TASK,
        GATE_POLICY,
        ACP_MODE,
        SESSION_POLICY,
        AUTO_EXECUTE,
        INJECTION,
        NO_SURFACE,
        EVAL_SAFE_TOOLS,
        NO_APPROVAL_NEEDED,
    }
)

#: The approval scale's levels a grant is checked at (`guardrails.registries.SCALE_APPROVAL`).
#: A blanket grant is ``auto``; a pattern the OPERATOR wrote into the hook settings is
#: ``hook_based`` ("a hook decides"), which a ``hook_based`` ceiling still permits and an ``ask``
#: one does not.
LEVEL_AUTO = "auto"
LEVEL_HOOK = "hook_based"

#: The owner's own standing grants: the switches she sets for her chats and her agents, her chat's
#: Trust or YOLO as a subagent it started holds them, and the announce turn of a subagent's report
#: in a chat she is in. Each answers only calls in work she asked for herself (rule 4).
OWNERS_OWN = frozenset({TRUST, TRUST_READS, YOLO, AGENT_FLOOR, PARENT_TRUST, SETTING, INJECTION})

#: The security log's outcome for a call one of those grants did not answer because someone else
#: asked for the work: it waits for a person, as a call a deny-list rule asks you about does.
WAITS_FOR_HER = "needs_human"


@dataclass(frozen=True)
class ToolDecision:
    """How an approval was settled: whether the call runs, what the audit row says, and who decided.

    ``outcome`` is one of ``approved``/``auto_approved``/``rejected``/``expired``/``cancelled``;
    ``decided_by`` is :data:`YOU` (a person answered), :data:`NOBODY` (the window closed, or the
    work stopped first) or a grant's name. Truthy exactly when the call may run, so a relay
    returning one is also the ``bool`` the approval callbacks have always returned. ``ended`` is
    why one nobody answered ended, in the words its surfaces say it ("nobody answered within 2
    hours"), when the relay knows; ``""`` otherwise.
    """

    approved: bool
    outcome: str
    decided_by: str
    ended: str = ""

    def __bool__(self) -> bool:
        return self.approved


def batch_allowed(parent_run: str) -> bool:
    """Whether the run a spawn belongs to (*parent_run*, a step's ``workflow:<run_id>``) is a
    subagent batch whose start was allowed (`workflows.batch_start.CONSENT_KEY`: her answer, or the
    grant that started a batch that only reads), so its task starts on that (:data:`BATCH_ALLOWED`).
    Fails closed: a record that cannot be read is no Allow."""
    return _batch_consent(parent_run) is not None


def batch_allowed_by_her(parent_run: str) -> bool:
    """Whether *parent_run*'s batch started on her own answer to its ask, the one that named each
    task and what it may change, so its tasks' calls inside that are hers too
    (:data:`BATCH_TASK`).
    Fails closed, as :func:`batch_allowed`."""
    consent = _batch_consent(parent_run)
    return consent is not None and consent.get("by") == YOU


def _batch_consent(parent_run: str) -> dict | None:
    """What allowed *parent_run*'s batch to start, or ``None`` for a run that is no allowed
    batch."""
    from personalclaw.workflows import store
    from personalclaw.workflows.batch_start import CONSENT_KEY
    from personalclaw.workflows.models import OriginKind
    from personalclaw.workflows.ownership import OWNED_PREFIX

    if not parent_run.startswith(OWNED_PREFIX):
        return None
    try:
        run = store.get(parent_run[len(OWNED_PREFIX) :])
    except Exception:  # noqa: BLE001 - an unreadable record is no Allow
        logger.debug("run of %s unreadable for its batch's Allow", parent_run, exc_info=True)
        return None
    if run is None or run.origin.kind != OriginKind.SUBAGENT_TOOL:
        return None
    consent = (run.extra or {}).get(CONSENT_KEY)
    return consent if isinstance(consent, dict) else None


def declared_answer(event: object, *, session_key: str, cwd: str) -> str:
    """Who answers a call an agent CLI asks the host about, by what its tool declares, before any
    grant or person is consulted: :data:`DECLARED_READ` for a declared read, :data:`WORK_ASKS` for
    a call whose work asks the owner itself, ``""`` for every other call (it is asked, or a grant
    approves it) and for an ask for a project secret file, which only the owner answers
    (``secret_file_grants``). The answer a native runtime gives the same call by never asking
    about it; each gate asks it only past its refusals (task mode, deny-list, hooks, tool grants,
    a tier).

    ``""`` too for a call put to a person past every grant, run in the folder *cwd* of the session
    *session_key* (``run_bounds.put_to_a_person``): what a call declares answers it no more than a
    grant does."""
    from personalclaw.run_bounds import put_to_a_person
    from personalclaw.secret_file_grants import asked_of
    from personalclaw.task_modes import declared_level

    if asked_of(event):
        return ""  # a project secret file is asked of the owner, whatever its tool declares
    read = declared_level(getattr(event, "risk_level", "") or "") == "safe"
    if not read and getattr(event, "work_asks", False) is not True:
        return ""
    if put_to_a_person(event, session_key=session_key, cwd=cwd):
        return ""
    return DECLARED_READ if read else WORK_ASKS


def decision_of(answer: object) -> ToolDecision:
    """An approval callback's answer as a :class:`ToolDecision`.

    A relay that knows how its approval ended returns one; a plain ``bool`` (a caller's own
    callback) is a person's answer and is recorded as that. Which is why a call only a person may
    answer is never handed to a callback that is not a person's relay (:func:`person_relay`).
    """
    if isinstance(answer, ToolDecision):
        return answer
    ok = bool(answer)
    return ToolDecision(ok, "approved" if ok else "rejected", YOU)


#: The attribute :func:`person_relay` marks a callback with.
_PERSON_RELAY = "personalclaw_person_relay"


def person_relay(callback: _Relay) -> _Relay:
    """*callback*, declared a person's relay: an approval callback that puts the call it is handed
    to a person (a chat's card, the Inbox, a channel, a room's approver) and answers with what they
    said, or refuses it when there is nobody to put it to. Returns *callback* itself.

    A call only a person may answer (``run_bounds.put_to_a_person``) is handed to such a callback
    alone (``llm_helpers.stream_and_collect``, ``subagent.SubagentManager``). Any other callback
    answers as a grant does, by itself, and no grant answers that call: it is refused before that
    callback is asked, as it is when there is no callback at all."""
    setattr(callback, _PERSON_RELAY, True)
    return callback


def relays_to_a_person(callback: object) -> bool:
    """Whether *callback* was declared a person's relay (:func:`person_relay`). Only that mark says
    so: ``None``, a callback without it, and a stand-in whose every attribute answers are not."""
    return callback is not None and getattr(callback, _PERSON_RELAY, False) is True


def stands(
    grant: str,
    *,
    caller: str,
    subject: str = "",
    level: str = LEVEL_AUTO,
    audit: bool = True,
) -> bool:
    """Whether *grant* may approve without asking, under the operator ceiling in force.

    The ceiling's half of the question: a call is decided by :func:`stands_for_work`, which asks
    this after rule 4. Asked alone where a grant is set rather than used (a switch, a card's
    scope, an agent's floor seeding its chat), where who asked for a turn decides nothing.

    ``caller`` and ``subject`` go on the audit row of a refusal: who was asking (a session key, a
    subagent, a source) and what (the tool, the spawn). ``audit=False`` is for a caller that asks
    the same question more than once for one decision and audits it itself.

    Never raises: the ceiling is loaded (and validated) at gateway boot, so a read here is of the
    cached, valid bound. A failure to read it anyway refuses the grant — the approval is then asked
    for, which is the direction that cannot quietly approve.
    """
    try:
        from personalclaw.guardrails.policy import ceiling_permits_approval

        permitted = ceiling_permits_approval(level)
    except Exception:  # noqa: BLE001 - see the docstring: an unreadable bound refuses
        logger.warning("could not read the operator ceiling; refusing the %s grant", grant)
        permitted = False
    if permitted:
        return True
    if audit:
        refused(grant, caller=caller, subject=subject)
    return False


def someone_else(grant: str, asked_by: Mapping[str, str] | None = None) -> dict[str, str]:
    """Who asked for the work a call *grant* would answer is for, when *grant* is one of the
    owner's own (:data:`OWNERS_OWN`) and someone other than she asked (rule 4); ``{}`` otherwise.

    *asked_by* is that work's asker as its caller read it, the source of the message that started
    its turn (``turn_source.asked_by``); by default, the work running now
    (``memory_writes.asker``), which follows a subagent, a run and a loop to the turn that started
    them. Any other grant is ``{}``: it was given for the one run it answers, or by the operator."""
    if grant not in OWNERS_OWN:
        return {}
    if asked_by is None:
        from personalclaw import memory_writes

        asked_by = memory_writes.asker()
    return dict(asked_by)


def first_for(candidates: Iterable[str], asked_by: Mapping[str, str]) -> str:
    """The first of *candidates* that may answer a call in work *asked_by* asked for: none of the
    owner's own grants when someone else asked (:func:`someone_else`), so the next one answers
    instead, or nobody (``""``)."""
    return next((grant for grant in candidates if not someone_else(grant, asked_by)), "")


def stands_for_work(
    grant: str,
    *,
    caller: str,
    subject: str = "",
    level: str = LEVEL_AUTO,
    asked_by: Mapping[str, str] | None = None,
    audit: bool = True,
) -> bool:
    """Whether *grant* may approve a call without asking anyone, for the work it is made in: the
    question every grant that answers a call asks, on every runtime and in every channel.

    One of the owner's own grants answers nothing in work someone else asked for
    (:func:`someone_else`, read for *asked_by*): the call is asked of her instead, and the hold is
    audited naming who asked (:func:`held_for_her`). Every grant is then bounded by the operator
    ceiling (:func:`stands`). ``audit=False`` is for a caller that asks more than once for one
    decision and audits it where it lands."""
    someone = someone_else(grant, asked_by)
    if someone:
        if audit:
            held_for_her(grant, caller=caller, subject=subject, asked_by=someone)
        return False
    return stands(grant, caller=caller, subject=subject, level=level, audit=audit)


def stands_for_call(
    grant: str,
    *,
    session_key: str,
    event: object,
    cwd: str,
    level: str = LEVEL_AUTO,
    asked_by: Mapping[str, str] | None = None,
    watched: bool = False,
) -> bool:
    """Whether *grant* may approve one call, the one *event* asks about in the session
    *session_key*, run in the folder *cwd*, without asking anyone: :func:`stands_for_work`, for
    that call.

    No grant answers a call that reaches a host off the allowed hosts, nor one that deletes the
    owner's home folder, the filesystem root or *cwd* (``run_bounds.put_to_a_person``): that one
    is put to a person. The one exception is YOLO's, in a chat of hers she is watching (*watched*:
    only the dashboard's chat runner says so): a call whose only reach past the list is a fetch
    from hosts it names (:func:`yolo_fetch_hosts`), which is then audited with those hosts. A
    refused grant falls through to what comes next: the call asks, or on an unattended turn is
    declined because nobody can answer it. What a chat's runner asks of an operator's hook pattern
    and of its Trust, YOLO and Trust reads, and what a channel running a conversation itself asks
    of the same grants (``chat_trust.chat_grant``).
    """
    from personalclaw.run_bounds import put_to_a_person
    from personalclaw.security import redact_credentials, redact_exfiltration_urls

    fetched: tuple[str, ...] = ()
    if put_to_a_person(event, session_key=session_key, cwd=cwd):
        fetched = yolo_fetch_hosts(
            grant, session_key=session_key, event=event, cwd=cwd, watched=watched
        )
        if not fetched:
            return False
    title, _ = redact_exfiltration_urls(str(getattr(event, "title", "") or ""))
    title, _ = redact_credentials(title)
    subject = f"tool={title[:80]}"
    stood = stands_for_work(
        grant, caller=session_key, subject=subject, level=level, asked_by=asked_by
    )
    if stood and fetched:
        answered_a_fetch(fetched, caller=session_key, subject=subject, event=event)
    return stood


def yolo_fetch_hosts(
    grant: str, *, session_key: str, event: object, cwd: str, watched: bool
) -> tuple[str, ...]:
    """The hosts off the allowed hosts YOLO answers *event*'s call for: ``()`` unless *grant* is
    YOLO, the chat is one of hers on the dashboard she is watching (*watched*, and its key names
    her own chat: no room, workflow step, scheduled job's chat, loop, helper, trigger, channel or
    command), no incident is on, and all the call does past the list is fetch from hosts it names,
    none on Denied (``run_bounds.fetched_from``). Trust, Trust reads and every other grant answer
    none of them; whose work it is and the operator ceiling are asked after, as of every grant."""
    if grant != YOLO or not watched or not _her_watched_chat(session_key):
        return ()
    from personalclaw.guardrails.incident import incident_active
    from personalclaw.run_bounds import fetched_from

    try:
        if incident_active():
            return ()
    except Exception:  # noqa: BLE001 - an unreadable incident state answers nothing new
        logger.warning("could not read incident mode; YOLO answers no fetch", exc_info=True)
        return ()
    return fetched_from(event, session_key=session_key, cwd=cwd)


def _her_watched_chat(session_key: str) -> bool:
    """Whether *session_key* is a chat of hers in the dashboard's own form (``dashboard:`` and a
    chat's name), which someone watches: never another kind's work run as a dashboard chat."""
    from personalclaw import session_keys as keys
    from personalclaw.guardrails.policy import is_unattended_session

    if keys.judged_kind(session_key) is not keys.DASHBOARD or session_key == keys.DASHBOARD_UI:
        return False
    inner = keys.kind_of(session_key[len(keys.DASHBOARD.prefix) :])
    return inner in (None, keys.CHAT) and not is_unattended_session(session_key)


#: A URL as a command spells it: a scheme, then everything to a blank or a quote.
_URL_WORD = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"<>]+")


def fetched_urls(event: object) -> list[str]:
    """Each URL the command *event* asks to run names, as its audit row shows it: credentials and
    data-carrying queries redacted (``security.redact_credentials``,
    ``security.redact_exfiltration_urls``), at most 8, of 300 characters each."""
    from personalclaw.security import redact_credentials, redact_exfiltration_urls
    from personalclaw.task_modes import shell_call_command

    command = shell_call_command(
        str(getattr(event, "title", "") or ""),
        str(getattr(event, "tool_kind", "") or ""),
        getattr(event, "tool_input", ""),
        getattr(event, "risk_level", "") or "",
    )
    found: list[str] = []
    for url in _URL_WORD.findall(command or ""):
        clean = redact_credentials(redact_exfiltration_urls(url)[0])[0][:300]
        if clean not in found:
            found.append(clean)
    return found[:8]


def answered_a_fetch(
    hosts: Iterable[str], *, caller: str, subject: str, event: object = None
) -> None:
    """Audit a call YOLO answered past the allowed hosts, naming each host it fetches from and
    each URL its command names (:func:`fetched_urls`), where the owner reads in the morning what
    ran (best-effort, like every audit write here)."""
    try:
        from personalclaw.sel import sel

        named = sorted(set(hosts))
        sel().log_api_access(
            caller=caller or "approval",
            operation="approval.yolo_fetch",
            outcome="auto_approved",
            source="guardrails",
            resources=(f"grant={YOLO},hosts={' '.join(named)},{subject}")[:200],
            metadata={"hosts": named, "urls": fetched_urls(event)},
        )
    except Exception:  # noqa: BLE001 - an audit write never decides an approval
        logger.warning("SEL audit failed for a fetch YOLO answered", exc_info=True)


def held_for_her(grant: str, *, caller: str, subject: str, asked_by: Mapping[str, str]) -> None:
    """Audit a grant of hers that answered nothing because someone else asked for the work: the
    call goes to her, and the row names who asked (best-effort, like every audit write here)."""
    try:
        from personalclaw.sel import sel
        from personalclaw.turn_source import named

        sel().log_api_access(
            caller=caller or "approval",
            operation="approval.grant_held",
            outcome=WAITS_FOR_HER,
            source="guardrails",
            resources=f"grant={grant},held_for=asked_by_someone_else"
            + (f",{subject[:120]}" if subject else ""),
            metadata={"asked_by": named(asked_by)},
        )
    except Exception:  # noqa: BLE001 - an audit write never decides an approval
        logger.warning("SEL audit failed for a held %s grant", grant, exc_info=True)


def asked_for_line(asked_by: Mapping[str, str]) -> str:
    """What every surface that asks her about a call someone else asked for says of it, beside
    the call: who asked, and that her standing grants answer only what she asks for. ``""`` for a
    call in her own work. Its card offers her answer for that call alone, since none of those
    grants would answer the next one either."""
    if not asked_by:
        return ""
    from personalclaw.turn_source import named

    return (
        f"{named(asked_by)} asked for this, not you. Your Trust, Trust reads, YOLO and an agent's "
        "Always allow answer only what you ask for, so this call waits for your answer."
    )


def refusal_sentence() -> str:
    """What a person is told when they ask for a standing grant the ceiling refuses.

    Says where the bound lives and what changes it: the file, then a restart, since the ceiling is
    read once at boot and a running gateway never widens (`guardrails.ceiling`).
    """
    try:
        from personalclaw.guardrails.ceiling import active_ceiling, ceiling_path

        ceiling = active_ceiling()
        control = ceiling.control("approval")
        where = ceiling.source or str(ceiling_path())
        bound = f'"approval": "{getattr(control, "value", "ask")}" in {where}'
    except Exception:  # noqa: BLE001 - the sentence must not fail the refusal it explains
        bound = "governance/ceiling.json"
    return (
        f"The operator ceiling ({bound}) says tool calls on this machine ask for a person, so "
        "this can't approve them on its own. Answer each call as it asks, or change that file "
        "and restart PersonalClaw."
    )


#: Why a call is asked: the closed vocabulary (``approval_decision.decide``'s ``asks_because``,
#: and the gate's, :func:`asks_because_of`), each with its sentence (:func:`ask_sentence`).
ASKS_NO_GRANT = "no_grant"
ASKS_PROTECTED = "put_to_a_person"
ASKS_CEILING = "ceiling"
ASKS_SOMEONE_ELSE = "someone_else"
ASKS_APP_CONVERSATION = "app_conversation"
ASKS_BECAUSE = frozenset(
    {ASKS_NO_GRANT, ASKS_PROTECTED, ASKS_CEILING, ASKS_SOMEONE_ELSE, ASKS_APP_CONVERSATION}
)


def asks_because(
    to_a_person: bool, held: list[str], refused: list[str], app_conversation: str
) -> str:
    """Why a call that nothing answered is asked (:data:`ASKS_BECAUSE`): it is put to a person
    past every grant it tried (*to_a_person*: none reached it, not even YOLO's one fetch), one of
    the owner's grants was *held* for her in work someone else asked for, the operator ceiling
    *refused* a grant, or the conversation is an app's."""
    if to_a_person:
        return ASKS_PROTECTED
    if held:
        return ASKS_SOMEONE_ELSE
    if refused:
        return ASKS_CEILING
    if app_conversation:
        return ASKS_APP_CONVERSATION
    return ASKS_NO_GRANT


def asks_because_of(
    event: object,
    *,
    session_key: str,
    cwd: str,
    tried: Sequence[tuple[str, str]],
    asked_by: Mapping[str, str] | None = None,
    app_conversation: str = "",
    watched: bool = False,
) -> str:
    """Why a gate that asks *event* asks it, in ``approval_decision.decide``'s words.

    *tried* is each grant the gate tried on its way to the ask, with its level: an operator's
    pattern, Trust reads, the chat's standing grant. Each is read as ``decide`` reads it: no grant
    answers a call put to a person but YOLO's one fetch in a chat someone watches (*watched*, as
    the gate tried it: :func:`yolo_fetch_hosts`), one of the owner's grants answers nothing in
    work someone else asked for (*asked_by*), and the operator ceiling may refuse it. So a call
    put to a person is asked for that only when no grant it tried reached it; when YOLO's fetch
    did, the word is why YOLO did not stand. Pure: it audits nothing."""
    from personalclaw.run_bounds import put_to_a_person

    if put_to_a_person(event, session_key=session_key, cwd=cwd):
        tried = [
            (grant, level)
            for grant, level in tried
            if yolo_fetch_hosts(
                grant, session_key=session_key, event=event, cwd=cwd, watched=watched
            )
        ]
        if not tried:
            return ASKS_PROTECTED
    held = [grant for grant, _ in tried if someone_else(grant, asked_by)]
    refused = [
        grant
        for grant, level in tried
        if grant not in held and not stands(grant, caller=session_key, level=level, audit=False)
    ]
    return asks_because(False, held, refused, app_conversation)


def ask_sentence(word: str, *, app: str = "", asked_by: Mapping[str, str] | None = None) -> str:
    """Why a call is asked, as the card says it: *word* is one of :data:`ASKS_BECAUSE`, and any
    other says nothing (``""``)."""
    if word == ASKS_SOMEONE_ELSE:
        return asked_for_line(asked_by or {})
    if word == ASKS_CEILING:
        return refusal_sentence()
    if word == ASKS_APP_CONVERSATION:
        return (
            f"This conversation belongs to {app or 'an app'}, so your switches do not approve "
            "its calls."
        )
    if word == ASKS_PROTECTED:
        return "No setting answers this call: it reaches past what any grant may approve."
    if word == ASKS_NO_GRANT:
        return "Nothing set for this chat answers this call."
    return ""  # a word outside the vocabulary says nothing; its caller reads it as no_grant


def refused(grant: str, *, caller: str, subject: str = "") -> None:
    """Audit a grant the operator ceiling refused (best-effort, like every audit write here)."""
    try:
        from personalclaw.sel import sel

        sel().log_api_access(
            caller=caller or "approval",
            operation="approval.grant_refused",
            outcome="blocked",
            source="guardrails",
            resources=f"grant={grant},refused_by=governance_ceiling"
            + (f",{subject[:120]}" if subject else ""),
        )
    except Exception:  # noqa: BLE001 - an audit write never decides an approval
        logger.warning("SEL audit failed for a refused %s grant", grant, exc_info=True)


# ── The settings, as they are now ───────────────────────────────────────────────────────────


def approval_mode_now() -> str:
    """``agent.approval_mode`` as it reads now. An unreadable config reads as asking (``""``).

    What a chat's own floor reads (``chat_runner._apply_approval_floor``: "trust_reads" lets a
    chat run a read-only shell command unasked) and what a surface describes. It is never read as
    the grant of an agent no chat started: that is :func:`setting_grant`, and only it.
    """
    try:
        from personalclaw.config.loader import AppConfig

        return str(AppConfig.load().agent.approval_mode or "")
    except Exception:  # noqa: BLE001 - fail toward asking
        logger.debug("could not read agent.approval_mode; asking", exc_info=True)
        return ""


def setting_grant() -> str:
    """:data:`SETTING` when the owner's Approval mode is "auto" now, else ``""`` (the agent asks).

    THE ONE PLACE the global setting is read as a grant for an agent no chat started: a trigger's
    Invoke Agent agent whose step does not set its own approval, a subagent started outside a
    chat. Every other unattended run gets its approval from the consent given for that run alone
    (the step's own ``approval_mode``, the Allow its trigger was given, the Mode its loop was
    started under, a workflow run's own unattended grant), never from here. The mode ships asking
    (``config.loader.AgentConfig``), so this stands only for an owner who chose "auto", with the
    consent its loosening asks (``config.editable``). Not checked against the operator ceiling:
    each caller asks :func:`stands`, as it does of every grant.
    """
    return SETTING if approval_mode_now() == "auto" else ""


def setting_sentence() -> str:
    """What the owner's Approval mode does now for an agent no chat started, in plain words: the
    Doctor's row and ``personalclaw doctor`` say this, and Settings → Agent defaults says the same.
    """
    mode = approval_mode_now()
    label = _MODE_LABELS.get(mode, _MODE_LABELS["interactive"])
    if setting_grant():
        if stands(SETTING, caller="doctor", audit=False):
            return (
                "Approval mode is Auto: an agent no chat started (a trigger's Invoke Agent agent, "
                "a subagent started outside a chat) approves every tool call it makes, file "
                "changes and shell commands included, without asking you."
            )
        return (
            "Approval mode is Auto, but the operator ceiling says every call asks: an agent no "
            "chat started asks you in your Inbox before each call that needs approval."
        )
    return (
        f"Approval mode is {label}: an agent no chat started (a trigger's Invoke Agent agent, a "
        "subagent started outside a chat) asks you in your Inbox before each call that needs "
        "approval, unless its automation or loop was allowed to run on its own."
    )


#: Each value as Settings → Agent defaults → Approval mode names it.
_MODE_LABELS = {"interactive": "Ask each time", "trust_reads": "Trust reads", "auto": "Auto"}


def approval_window_secs() -> float:
    """How long an ASKED approval waits for a person: ``agent.approval_timeout_minutes``, now.

    ONE window for every approval that waits — a chat's, a subagent's, a workflow gate's, an MCP
    server's question (which its own call ceiling cuts shorter). Read per approval, so a change in
    Settings applies to the next one asked. An unreadable config falls back to the default window
    rather than failing the approval.
    """
    from personalclaw.config.loader import APPROVAL_TIMEOUT_MINUTES_DEFAULT, AppConfig

    try:
        minutes = int(AppConfig.load().agent.approval_timeout_minutes)
    except Exception:  # noqa: BLE001 - see the docstring
        minutes = APPROVAL_TIMEOUT_MINUTES_DEFAULT
    return float(max(1, minutes) * 60)


def yolo_ask_wait_secs(session_key: str) -> float | None:
    """How long an ask *session_key*'s turn puts to its owner waits while YOLO is on, read now:
    ``agent.yolo_ask_wait_minutes``, never longer than the approval window (applied here, as it is
    read, so lowering the window later shortens it too). ``None`` while YOLO is off, and for any
    chat that is not one of hers on the dashboard (:func:`_her_watched_chat`): those wait the
    window. Read at every poll of the wait, so a switch mid-wait applies to the rest of it.

    Not a security control: an ask that lapses is declined and audited ``expired``, and its call
    never runs, whichever wait applied. Never raises; an unreadable setting is no YOLO wait."""
    from personalclaw import trust_mode
    from personalclaw.config.loader import YOLO_ASK_WAIT_MINUTES_DEFAULT, AppConfig

    try:
        if not trust_mode.is_yolo_active() or not _her_watched_chat(session_key):
            return None
        minutes = int(AppConfig.load().agent.yolo_ask_wait_minutes)
    except Exception:  # noqa: BLE001 - see the docstring
        logger.debug("could not read YOLO's ask wait; the window applies", exc_info=True)
        return None
    minutes = max(1, minutes or YOLO_ASK_WAIT_MINUTES_DEFAULT)
    return min(float(minutes * 60), approval_window_secs())


def hooks_now() -> "HooksConfig":
    """The hook settings (``config.hooks``) as they read now.

    ``AppConfig.load`` already resolves an unreadable file to its most restrictive values, so what
    can still fail here is a hook value that does not parse, and that raises: every approval that
    reads it then asks, rather than falling back to settings nobody wrote.
    """
    from personalclaw.config.loader import AppConfig
    from personalclaw.hooks import HooksConfig

    return HooksConfig.from_dict(AppConfig.load().hooks or {})
