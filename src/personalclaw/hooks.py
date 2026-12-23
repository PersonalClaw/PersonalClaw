"""Config-driven hook system for PersonalClaw's message pipeline.

Hooks intercept messages and tool calls based on rules in config.json.
Supports declarative rules and executable script hooks with timeout/sandboxing.
"""

import asyncio
import fnmatch
import json
import logging
import os
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from personalclaw import filled_secrets, lasting_work, record_files
from personalclaw.atomic_write import atomic_write
from personalclaw.audit_subject import log_title
from personalclaw.filled_secrets import masked, masked_answer
from personalclaw.safety_flags import strict_bool
from personalclaw.security import is_denied, is_sensitive_bash_command, is_sensitive_path
from personalclaw.shell_denylist import denied_command
from personalclaw.shell_syntax import duplicates_a_descriptor, joins_commands, one_command
from personalclaw.task_modes import SHELL_TOOL_NAMES

logger = logging.getLogger(__name__)


# ── Hook Results ──

# Message hook action constants
HOOK_PASSTHROUGH = "passthrough"
HOOK_REPLY = "reply"
HOOK_MODIFY = "modify"
HOOK_INJECT_CONTEXT = "inject_context"

# Tool hook action constants
TOOL_ALLOW = "allow"
TOOL_AUTO_APPROVE = "auto_approve"
TOOL_DENY = "deny"

# Script hook events — agent loop lifecycle
HOOK_EVENT_AGENT_SPAWN = "AgentSpawn"
HOOK_EVENT_USER_PROMPT_SUBMIT = "UserPromptSubmit"
HOOK_EVENT_PRE_TOOL_USE = "PreToolUse"
HOOK_EVENT_POST_TOOL_USE = "PostToolUse"
HOOK_EVENT_STOP = "Stop"
HOOK_EVENT_PRE_RESPONSE = "PreResponse"
HOOK_EVENT_POST_RESPONSE = "PostResponse"
HOOK_EVENT_SESSION_START = "SessionStart"
HOOK_EVENT_SESSION_END = "SessionEnd"
HOOK_EVENT_MEMORY_WRITE = "MemoryWrite"
HOOK_EVENT_ERROR = "Error"
HOOK_EVENT_CONTEXT_COMPACT = "ContextCompact"
HOOK_EVENT_SUBAGENT_SPAWN = "SubagentSpawn"
HOOK_EVENT_TASK_COMPLETE = "TaskComplete"
HOOK_EVENT_APPROVAL_REQUEST = "ApprovalRequest"

HOOK_EVENTS = (
    HOOK_EVENT_AGENT_SPAWN,
    HOOK_EVENT_SESSION_START,
    HOOK_EVENT_USER_PROMPT_SUBMIT,
    HOOK_EVENT_PRE_TOOL_USE,
    HOOK_EVENT_POST_TOOL_USE,
    HOOK_EVENT_PRE_RESPONSE,
    HOOK_EVENT_POST_RESPONSE,
    HOOK_EVENT_MEMORY_WRITE,
    HOOK_EVENT_CONTEXT_COMPACT,
    HOOK_EVENT_SUBAGENT_SPAWN,
    HOOK_EVENT_TASK_COMPLETE,
    HOOK_EVENT_APPROVAL_REQUEST,
    HOOK_EVENT_ERROR,
    HOOK_EVENT_SESSION_END,
    HOOK_EVENT_STOP,
)


# ── Lifecycle event catalog ──
# The authoritative description of each lifecycle event and the ``$variables`` an
# action templated on it can interpolate. This lives next to ``_fire`` (which
# assembles the event payload below) so the catalog and the payload it documents
# can never drift. ``GET /api/triggers/variables`` serves this to both UIs — they
# do NOT mirror it. Each var is a ``$NAME`` placeholder substituted by
# ``action_providers.template.render_template`` (``$EVENT``/``$CONTEXT`` plus any
# payload key). ``blocking`` marks events whose action can short-circuit the loop.

# Every event carries these (the shared base every fire assembles + the matcher's
# context string).
_LIFECYCLE_BASE_VARS = ("$EVENT", "$CONTEXT", "$cwd")

LIFECYCLE_EVENT_CATALOG: tuple[dict, ...] = (
    {
        "event": HOOK_EVENT_AGENT_SPAWN,
        "label": "Agent spawn",
        "desc": "A new agent session is created.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_SESSION_START,
        "label": "Session start",
        "desc": "A chat/agent session begins.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_USER_PROMPT_SUBMIT,
        "label": "User prompt submit",
        "desc": "The user submits a turn — before the agent runs.",
        "vars": (*_LIFECYCLE_BASE_VARS, "$prompt"),
    },
    {
        "event": HOOK_EVENT_PRE_TOOL_USE,
        "label": "Pre tool use",
        "desc": "Before a tool runs — can block it.",
        "vars": (*_LIFECYCLE_BASE_VARS, "$tool_name", "$tool_input"),
        "blocking": True,
    },
    {
        "event": HOOK_EVENT_POST_TOOL_USE,
        "label": "Post tool use",
        "desc": "After a tool runs.",
        "vars": (*_LIFECYCLE_BASE_VARS, "$tool_name", "$tool_input", "$tool_response"),
    },
    {
        "event": HOOK_EVENT_PRE_RESPONSE,
        "label": "Pre response",
        "desc": "Before the agent streams its reply.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_POST_RESPONSE,
        "label": "Post response",
        "desc": "After the agent finishes its reply.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_MEMORY_WRITE,
        "label": "Memory write",
        "desc": "The agent writes a memory/lesson.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_CONTEXT_COMPACT,
        "label": "Context compact",
        "desc": "The conversation context is summarized.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_SUBAGENT_SPAWN,
        "label": "Subagent spawn",
        "desc": "A subagent is spawned.",
        "vars": (*_LIFECYCLE_BASE_VARS, "$subagent_id", "$parent_session_key", "$agent_role"),
    },
    {
        "event": HOOK_EVENT_TASK_COMPLETE,
        "label": "Task complete",
        "desc": "A task finishes.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_APPROVAL_REQUEST,
        "label": "Approval request",
        "desc": "A tool needs approval.",
        "vars": (*_LIFECYCLE_BASE_VARS, "$tool_name"),
    },
    {
        "event": HOOK_EVENT_ERROR,
        "label": "Error",
        "desc": "An error occurs in the loop.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_SESSION_END,
        "label": "Session end",
        "desc": "A session ends.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
    {
        "event": HOOK_EVENT_STOP,
        "label": "Stop",
        "desc": "The agent loop stops.",
        "vars": _LIFECYCLE_BASE_VARS,
    },
)

#: Lifecycle events whose hook can short-circuit the loop (exit 2 → the tool is rejected).
#: Derived from the catalog's ``blocking`` flag so the fact is declared exactly once, and read by
#: :func:`hook_enforcement` and the trigger read model rather than re-listed per surface.
BLOCKING_EVENTS: frozenset[str] = frozenset(
    str(e["event"]) for e in LIFECYCLE_EVENT_CATALOG if e.get("blocking")
)

#: The events whose context holds only names: a session's key, an agent's, ids, counts, the tool an
#: approval is about. A hook hands them to its action as they are, so the action can use them as
#: names. Every other event's context is words someone wrote (the prompt a turn answers, the
#: agent's reply, an error's message, a task's title), and what a hook hands on of it goes through
#: the injection screen first and arrives fenced (:func:`hand_on`), so a new event is words until
#: it is listed here. ``PreToolUse`` and ``PostToolUse`` carry their call in the payload instead.
NAMES_ONLY_EVENTS: frozenset[str] = frozenset(
    {
        HOOK_EVENT_AGENT_SPAWN,
        HOOK_EVENT_SESSION_START,
        HOOK_EVENT_PRE_TOOL_USE,
        HOOK_EVENT_POST_TOOL_USE,
        HOOK_EVENT_PRE_RESPONSE,
        HOOK_EVENT_POST_RESPONSE,
        HOOK_EVENT_MEMORY_WRITE,
        HOOK_EVENT_CONTEXT_COMPACT,
        HOOK_EVENT_SUBAGENT_SPAWN,
        HOOK_EVENT_APPROVAL_REQUEST,
        HOOK_EVENT_SESSION_END,
    }
)

#: The three enforcement states of a lifecycle hook. Spelled as data because they are a wire
#: contract two UIs render, and because "armed vs unarmed" needs a third value for the events
#: where arming is meaningless — otherwise a `Stop` hook reads as a disarmed safety control.
ENFORCEMENT_ENFORCING = "enforcing"
ENFORCEMENT_NOT_ENFORCING = "not_enforcing"
ENFORCEMENT_ADVISORY = "advisory"
ENFORCEMENT_STATES: frozenset[str] = frozenset(
    {ENFORCEMENT_ENFORCING, ENFORCEMENT_NOT_ENFORCING, ENFORCEMENT_ADVISORY}
)


def hook_enforcement(event: str, *, enabled: bool, bound: bool) -> str:
    """Whether a lifecycle hook on ``event`` can actually block, given its binding.

    🔴 **The measured hole this exists to close.** The same ``PreToolUse`` hook blocks or
    does not block depending on who references it, and nothing said which state a user's hook was
    in. Driven twice against the same six lifecycle hooks:

    * **Unbound** (no agent profile references the hook id) — the hook fired three times on the
      informational path and the write **still landed**. ``run_count`` climbed to 3, which reads
      as "my policy hook is working".
    * **Bound** (hook ids on the session agent's ``triggers``) — the tool line read
      ``(hook blocked: …)`` and the file was never created.

    Two firing paths, one hook kind:

    * :meth:`ScriptHookStore.fire_for_ids` — agent-scoped, reached for a tool call from the one
      step every path that runs a call asks (``pre_tool_hooks``), whose refusal on an exit 2 is
      what rejects a tool, and it fires **only** hook ids the session agent references.
      ``hook_ids`` empty → fires nothing.
    * :func:`fire_tool_hooks` → :meth:`ScriptHookStore.fire` — global, informational. Reached
      from the ACP ``EVENT_TOOL_CALL`` seam, ``subagent`` and ``llm_helpers``, where the tool is
      already running. Its results are discarded, so exit 2 there changes nothing.

    So a blocking hook enforces only while it is enabled AND bound. ``advisory`` is returned for
    the events that have no blocking seam at all, so an unbound ``Stop`` hook is not mislabelled
    as a disarmed control. Never returns ``enforcing`` on a maybe: an unresolvable binding is
    reported ``not_enforcing``, because a control that only *looks* armed is worse than none.

    **This is the hook's CAPABILITY, not a record of a fire.** A hook can be
    ``enforcing`` — bound, enabled, blocking event — and still be *reached* through the
    informational seam for a given tool call, because an ACP ``EVENT_TOOL_CALL`` frame arrives
    already auto-approved. What that individual fire did is
    ``advisory`` vs ``blocked`` on the hook's ``last_status``; the two fields
    answer different questions and both are needed to read the row.
    """
    if event not in BLOCKING_EVENTS:
        return ENFORCEMENT_ADVISORY
    return ENFORCEMENT_ENFORCING if (enabled and bound) else ENFORCEMENT_NOT_ENFORCING


@dataclass
class HookResult:
    """Result of running message hooks."""

    action: str  # HOOK_PASSTHROUGH, HOOK_REPLY, HOOK_MODIFY, HOOK_INJECT_CONTEXT
    text: str = ""

    @staticmethod
    def passthrough() -> "HookResult":
        return HookResult(action=HOOK_PASSTHROUGH)

    @staticmethod
    def reply(text: str) -> "HookResult":
        return HookResult(action=HOOK_REPLY, text=text)

    @staticmethod
    def modify(text: str) -> "HookResult":
        return HookResult(action=HOOK_MODIFY, text=text)

    @staticmethod
    def inject_context(text: str) -> "HookResult":
        return HookResult(action=HOOK_INJECT_CONTEXT, text=text)


@dataclass
class ToolHookResult:
    action: str  # TOOL_ALLOW, TOOL_AUTO_APPROVE, TOOL_DENY
    reason: str = ""
    #: For a denial one of the shell's own controls made (``shell_denylist``, ``sensitive_path``):
    #: the control, and the rule it applied, which the call's one audit row names (:meth:`audit`).
    control: str = ""
    rule: str = ""
    #: Whether the verdict was made on the command the call would run rather than on its title
    #: (``acp.permission_authority.screen_tool_call``).
    on_command: bool = False

    def audit(self) -> dict[str, str]:
        """What a control's denial adds to the call's audit row: the control and its rule, masked
        as any text a person reads is. Empty for any other verdict."""
        from personalclaw.security import redact_for_display

        if not self.control:
            return {}
        return {"control": self.control, "rule": redact_for_display(self.rule)[:300]}

    @staticmethod
    def allow() -> "ToolHookResult":
        return ToolHookResult(action=TOOL_ALLOW)

    @staticmethod
    def auto_approve() -> "ToolHookResult":
        return ToolHookResult(action=TOOL_AUTO_APPROVE)

    @staticmethod
    def deny(reason: str) -> "ToolHookResult":
        return ToolHookResult(action=TOOL_DENY, reason=reason)

    @staticmethod
    def refuse(reason: str, *, control: str, rule: str) -> "ToolHookResult":
        """A denial by one of the shell's own controls, with one WARNING line naming it."""
        refused = ToolHookResult(action=TOOL_DENY, reason=reason, control=control, rule=rule)
        logger.warning("refused by %s before it ran: %s", control, refused.audit()["rule"])
        return refused


# ── Config Types ──


@dataclass
class ContextRule:
    """Inject context when any trigger keyword matches."""

    triggers: list[str] = field(default_factory=list)
    context: str = ""


@dataclass
class AutoReplyHook:
    """Auto-reply without LLM for pattern matches."""

    pattern: str = ""
    reply: str = ""
    exact: bool = False


@dataclass
class TransformHook:
    """Transform message before sending to LLM."""

    pattern: str = ""
    prefix: str = ""
    suffix: str = ""


@dataclass
class HooksConfig:
    """Loaded from config.json ``hooks`` section."""

    auto_approve_tools: list[str] = field(default_factory=list)
    auto_approve_sources: list[str] = field(default_factory=list)
    auto_approve_subagent_spawn: bool = False
    auto_approve_subagent_tools: bool = False
    auto_deny_tools: list[str] = field(default_factory=list)
    auto_replies: list[AutoReplyHook] = field(default_factory=list)
    transforms: list[TransformHook] = field(default_factory=list)
    context_rules: list[ContextRule] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "HooksConfig":
        """Parse hooks config from a dict (config.json ``hooks`` section)."""
        auto_replies = [
            AutoReplyHook(
                pattern=h.get("pattern", ""),
                reply=h.get("reply", ""),
                exact=h.get("exact", False),
            )
            for h in data.get("auto_replies", [])
        ]
        transforms = [
            TransformHook(
                pattern=h.get("pattern", ""),
                prefix=h.get("prefix", ""),
                suffix=h.get("suffix", ""),
            )
            for h in data.get("transforms", [])
        ]
        context_rules = [
            ContextRule(
                triggers=r.get("triggers", []),
                context=r.get("context", ""),
            )
            for r in data.get("context_rules", [])
        ]
        return cls(
            auto_approve_tools=data.get("auto_approve_tools", []),
            auto_approve_sources=data.get("auto_approve_sources", []),
            auto_approve_subagent_spawn=strict_bool(
                data.get("auto_approve_subagent_spawn"),
                field="hooks.auto_approve_subagent_spawn",
            ),
            auto_approve_subagent_tools=strict_bool(
                data.get("auto_approve_subagent_tools"),
                field="hooks.auto_approve_subagent_tools",
            ),
            auto_deny_tools=data.get("auto_deny_tools", []),
            auto_replies=auto_replies,
            transforms=transforms,
            context_rules=context_rules,
        )


# ── HookManager ──


class HookManager:
    """Process messages and tool calls through config-driven rules.

    Built with a fixed ``config``, it keeps that one (a test's, a room's). Built with a ``source``
    (:func:`live_hook_manager`, which the gateway uses), it reads the hook settings as they are at
    each decision, so an auto-approve pattern the owner removed stops approving and a deny they
    added applies to the next call. It was built once at startup and its ``reload`` had no caller,
    so neither did, until a restart (`approval_grants`, rule 1).
    """

    def __init__(
        self,
        config: HooksConfig | None = None,
        *,
        source: Callable[[], HooksConfig] | None = None,
    ):
        self._fixed = config or HooksConfig()
        self._source = source
        self._last_read = self._fixed

    @property
    def _config(self) -> HooksConfig:
        if self._source is None:
            return self._fixed
        try:
            self._last_read = self._source()
        except Exception:  # noqa: BLE001 - see below
            # A hook value that does not parse. The denies the settings last held still deny;
            # nothing they granted is granted, so every call a grant would have approved asks.
            logger.warning("hook settings did not parse; auto-approving nothing", exc_info=True)
            return replace(
                self._last_read,
                auto_approve_tools=[],
                auto_approve_sources=[],
                auto_approve_subagent_spawn=False,
                auto_approve_subagent_tools=False,
            )
        return self._last_read

    @property
    def auto_approve_subagent_spawn(self) -> bool:
        return self._config.auto_approve_subagent_spawn

    @property
    def auto_approve_subagent_tools(self) -> bool:
        return self._config.auto_approve_subagent_tools

    # ── Message hooks ──

    def on_message(self, text: str) -> HookResult:
        """Run message hooks. Returns first match or passthrough."""
        lower = text.lower()

        # Auto-replies (first match wins)
        for ar_hook in self._config.auto_replies:
            if ar_hook.exact:
                if lower == ar_hook.pattern.lower():
                    return HookResult.reply(ar_hook.reply)
            else:
                if ar_hook.pattern.lower() in lower:
                    return HookResult.reply(ar_hook.reply)

        # Transforms (first match wins)
        for tf_hook in self._config.transforms:
            if tf_hook.pattern.lower() in lower:
                modified = text
                if tf_hook.prefix:
                    modified = f"{tf_hook.prefix}\n{modified}"
                if tf_hook.suffix:
                    modified = f"{modified}\n{tf_hook.suffix}"
                return HookResult.modify(modified)

        # Context injection (all matching rules)
        injected: list[str] = []
        for rule in self._config.context_rules:
            if any(t.lower() in lower for t in rule.triggers):
                injected.append(rule.context)
        if injected:
            return HookResult.inject_context("\n\n".join(injected))

        return HookResult.passthrough()

    # ── Tool hooks ──

    def on_tool_call(
        self,
        tool_name: str,
        *,
        cwd: str | os.PathLike[str] | None = None,
        command: str | None = None,
    ) -> ToolHookResult:
        """Check if a tool should be auto-approved, denied, or handled normally.

        *cwd* is the folder the call runs in, when the caller knows it (an agent CLI's session
        folder): a relative path in a shell command is read from there, and from the home's
        workspace when it is not given.

        *command* is the shell command the call runs, when the caller read it from the call
        (``acp.permission_authority.screen_tool_call``): an auto-approve pattern is then decided
        on that command, never on *tool_name*, which for an agent CLI is a shortened human title.
        ``""`` says the call is a shell call whose command never arrived. Without it, a
        ``Running: `` title is the command it names (:func:`_pattern_verdict`).
        """
        # Strip display prefixes (e.g. "Running: ls *" → "ls *") so config
        # patterns like "ls" or "rm *" match without the prefix.
        normalized = _normalize_tool_name(tool_name)

        # Sensitive path protection (always enforced, before all other checks)
        if tool_name.startswith("Reading "):
            # fs_read / ReadFile — check the path
            if is_sensitive_path(normalized):
                return ToolHookResult.refuse(
                    f"Blocked: access to sensitive path: {normalized}",
                    control="sensitive_path",
                    rule=normalized,
                )
        elif tool_name.startswith("Running: "):
            # execute_bash — check for reads of sensitive paths
            reason = is_sensitive_bash_command(normalized, cwd=cwd)
            if reason:
                return ToolHookResult.refuse(reason, control="sensitive_path", rule=reason)
            # The shell denylist, the check the native bash tool and every other command path
            # ask (`shell_denylist.denied_command`): a command an agent CLI asks the host to run is
            # refused here, before any auto-approve pattern or card can offer it.
            if (denied := denied_command(normalized)) is not None:
                return ToolHookResult.refuse(
                    denied.refusal(),
                    control="shell_denylist",
                    rule=denied.pattern or denied.why(),
                )
            # A system-scheduler write is offered the substrate instead. The
            # ACP path gets the same gate as the native bash tool: a control on one of two dispatch
            # seams is a control the other silently skips, which is how the `web_watch` screen gap
            # opened. Reads pass — see `triggers/handoff.py` for the read/write split.
            from personalclaw.triggers.handoff import detect as _scheduler_handoff

            offer = _scheduler_handoff(normalized)
            if offer is not None:
                return ToolHookResult.deny(offer.observation)
        # PersonalClaw's own stores (the knowledge library's database and documents): read and
        # changed only through their own tools, so a read or a command that names one is refused
        # with the tool to use (`file_scope.store_named_in`), before anyone is asked to approve it.
        if tool_name.startswith(("Reading ", "Running: ")):
            from personalclaw.file_scope import store_named_in

            reason = store_named_in(normalized, cwd=cwd)
            if reason:
                return ToolHookResult.deny(reason)

        # What runs as the owner, and what they allowed (always enforced): a call that names one of
        # those paths — PersonalClaw's own in its home, git's own settings and hook scripts, the
        # owner's shell startup files — as an edit, a write, or a shell command that is not a pure
        # read, does not run, whoever would approve it (`owner_only`). Before every approval path:
        # a card, an auto-approve pattern and an unattended default alike. Reads stay the read
        # rules' business.
        if not tool_name.startswith("Reading "):
            from personalclaw.owner_only import hint, named_in, refusal
            from personalclaw.task_modes import is_read_only_bash

            named = named_in(normalized, cwd=cwd)
            if named is not None and not (
                tool_name.startswith("Running: ") and is_read_only_bash(normalized)
            ):
                return ToolHookResult.refuse(
                    f"{refusal(named)} {hint(named.kind)}", control="owner_only", rule=named.word
                )

        # Built-in security deny list (always enforced). A shell call's command is judged as the
        # command it is, so the push rule refuses a push and not a command that only names one.
        # A title that is the very command the call runs (bare, in backticks, or after
        # `Running: `) is not judged again as a name: the command's own check decides it. A title
        # that differs from its command is still judged as a name.
        if command and _title_is_command(tool_name, command):
            # Both forms, as a `Running: ` title is judged: an owner's pattern may name either.
            deny = self._config.auto_deny_tools
            reason = is_denied(command, deny, shell=True) or is_denied(
                f"{_COMMAND_TITLE}{command}", deny, shell=True
            )
        else:
            shell = tool_name.startswith("Running: ")
            reason = is_denied(normalized, self._config.auto_deny_tools, shell=shell) or is_denied(
                tool_name, self._config.auto_deny_tools, shell=shell
            )
        if reason:
            return ToolHookResult.deny(reason)

        # An operator's auto-approve pattern approves the one command it names, read as the shell
        # reads it (`_pattern_verdict`). The second half of `ls && rm -rf ~`, a background
        # `ls & curl …`, `ls > ~/.profile` and `ls $(…)` are each something the operator never
        # named, and a call whose command is known is judged on that command, not on its title.
        for pattern in self._config.auto_approve_tools:
            verdict = _pattern_verdict(pattern, tool_name, command)
            if verdict == _APPROVES:
                return ToolHookResult.auto_approve()
            if verdict == _MORE_THAN_IT_NAMES:
                logger.info(
                    "not auto-approving on pattern %r: more than the one command it names: %s",
                    pattern,
                    log_title(normalized if command is None else command),
                )

        return ToolHookResult.allow()


def live_hook_manager() -> HookManager:
    """The hook manager the gateway runs on: it reads ``config.hooks`` at every decision."""
    from personalclaw.approval_grants import hooks_now

    return HookManager(source=hooks_now)


# Display prefixes that the ACP agent adds to tool titles
_TOOL_TITLE_PREFIXES = ("Running: ", "Reading ")


def _normalize_tool_name(tool_name: str) -> str:
    """Strip display prefixes so hook patterns match the actual tool/command name."""
    for prefix in _TOOL_TITLE_PREFIXES:
        if tool_name.startswith(prefix):
            return tool_name[len(prefix) :]
    return tool_name


#: What one auto-approve pattern says about one call (:func:`_pattern_verdict`).
_APPROVES = "approves"
_MORE_THAN_IT_NAMES = "more than it names"
_NOT_NAMED = "not named"
#: The display title an agent CLI's shell call carries: the rest of it is the command.
_COMMAND_TITLE = "Running: "


def _title_is_command(title: str, command: str) -> bool:
    """Whether a call's *title* is the *command* it runs and nothing else: the command bare, in
    backticks, or after ``Running: ``, with runs of whitespace read as one space."""
    runs = " ".join(command.split())
    shown = " ".join(title.split())
    if shown.startswith(_COMMAND_TITLE):
        shown = shown[len(_COMMAND_TITLE) :].strip()
    if len(shown) >= 2 and shown.startswith("`") and shown.endswith("`"):
        shown = shown[1:-1].strip()
    return bool(runs) and shown == runs


def _bare_pattern(pattern: str) -> str:
    """*pattern* without the display prefix a title carries (``Running: ls*`` → ``ls*``)."""
    bare = pattern.strip()
    for prefix in _TOOL_TITLE_PREFIXES:
        if bare.startswith(prefix):
            return bare[len(prefix) :].strip()
    return bare


def _pattern_verdict(pattern: str, title: str, command: str | None) -> str:
    """What an operator's auto-approve *pattern* says about a call titled *title*: it approves
    the call, it names a command the call runs more than (``_MORE_THAN_IT_NAMES``), or it does not
    name the call.

    *command* is the shell command the call runs (:meth:`HookManager.on_tool_call`): ``""`` for a
    shell call whose command never arrived, ``None`` for a call that runs none, or whose caller
    read none. With ``None`` the title is all there is: a ``Running: `` title is the command it
    names, and any other title is a name.

    * A call that runs no command is matched on its title, a name: nothing in it is read as a
      shell line.
    * A pattern that names no command (``*``, ``Running: *``, ``Reading *``) approves every call it
      matches, and one that itself names more than one command (it joins two, or runs one inside
      another: :func:`~personalclaw.shell_syntax.joins_commands`) is matched as it is written:
      both as before, and matched against the command as well as the title.
    * A pattern that matches a shell call's title when that title is the shell tool's own name
      (``bash``, ``Terminal``) names the tool, and approves every command of it, as before.
    * Every other pattern names one command, and approves a shell call only by naming the command
      it runs: it matches that command, and the command, read as the shell reads it
      (:func:`~personalclaw.shell_syntax.one_command`), is one command with no redirect but a
      descriptor copied onto another (``2>&1``), unless the pattern itself redirects. A second
      command joined by any operator the shell runs, the background ``&`` included, a
      substitution, and a redirect into a file are each more than it names. The title decides
      only when it is the command: a permission frame's title is a shortened human string, and
      what it leaves off is part of what would run.
    """
    normalized = _normalize_tool_name(title)
    if command is None and title.startswith(_COMMAND_TITLE):
        command = normalized
    named = (title, normalized)
    if command is None:
        return _APPROVES if any(_tool_matches(pattern, t) for t in named) else _NOT_NAMED
    runs = (f"{_COMMAND_TITLE}{command}", command) if command else ()
    bare = _bare_pattern(pattern)
    if bare in ("*", "") or joins_commands(bare):
        return _APPROVES if any(_tool_matches(pattern, t) for t in named + runs) else _NOT_NAMED
    if title.strip().lower() in SHELL_TOOL_NAMES and _tool_matches(pattern, title):
        return _APPROVES
    if not any(_tool_matches(pattern, t) for t in runs):
        return _NOT_NAMED
    line = one_command(command)
    if line is None:
        return _MORE_THAN_IT_NAMES
    if not _redirects(bare) and not all(duplicates_a_descriptor(r, t) for r, t in line.redirects):
        return _MORE_THAN_IT_NAMES
    return _APPROVES


def _redirects(pattern: str) -> bool:
    """Whether *pattern*, one command, itself redirects something other than a descriptor onto
    another: then the commands it approves may too."""
    named = one_command(pattern)
    return named is not None and not all(duplicates_a_descriptor(r, t) for r, t in named.redirects)


def _tool_matches(pattern: str, tool_name: str) -> bool:
    """Match a tool pattern against a tool name.

    Supports: exact, ``prefix*``, ``*suffix``, ``*contains*``, ``*`` (all).
    Case-insensitive.
    """
    if pattern == "*":
        return True
    return fnmatch.fnmatch(tool_name.lower(), pattern.lower())


def validate_file_path(raw: str, *, sensitive: Callable[[str], bool] | None = None) -> str | None:
    """Validate and canonicalize a file path for dashboard file I/O.

    Enforces: is_sensitive_path(), realpath canonicalization.
    Returns the canonical path or None if rejected. ``sensitive`` is the check itself, made once by
    a caller that asks about many paths (a :class:`~personalclaw.security.SensitivePaths` for a
    walk, as :class:`~personalclaw.file_roots.Admission` makes); it defaults to
    :func:`~personalclaw.security.is_sensitive_path`, which is the same answer.

    A validator ANSWERS; it does not raise (issue 352). `os.path.realpath` on a path holding a
    NUL byte raises `ValueError: embedded null character`, and this function had no guard — so
    `?path=/tmp/a%00b` left an unhandled exception to become a raw 500 out of every endpoint
    that funnels here (`file-read`, `file-write`, `file-move`, `create-dir`, uploads, prompts).
    Measured: `validate_file_path("/tmp/a\\x00b")` raised rather than returning None.

    The `except` is the whole guard, deliberately. A NUL is the instance that was reported; "the
    OS refused to canonicalize this" is the class, so any future member gets the same refusal
    rather than a new 500. Both `ValueError` and `OSError` are caught because `realpath` can raise
    either depending on the input and platform.

    An explicit `"\\x00" in raw` check sat here first and was removed: mutation testing showed it
    could not change the answer, because the `except` already returns None for exactly those
    inputs. The NUL check that IS load-bearing lives in `security.is_sensitive_path`, which
    catches-and-continues rather than returning, and so needs to refuse on its own.
    """
    import os

    if not raw:
        return None
    try:
        path = os.path.realpath(os.path.expanduser(raw))
    except (ValueError, OSError):
        logger.debug("validate_file_path: uncanonicalizable path rejected", exc_info=True)
        return None
    if (sensitive or is_sensitive_path)(path):
        return None
    return path


def safe_read_file(path: str) -> str:
    """Read a file after enforcing ``is_sensitive_path``.

    Raises ``PermissionError`` if the path is sensitive.

    A NUL byte makes `Path.resolve()` raise `ValueError` (issue 352) — the same defect as in
    `validate_file_path`, reached through a different call shape. Refused as `PermissionError`
    so the answer is this function's OWN documented refusal: every caller already handles that,
    and none of them expected a `ValueError` from a path argument.
    """
    from pathlib import Path

    try:
        resolved = str(Path(path).expanduser().resolve())
    except (ValueError, OSError) as exc:
        raise PermissionError(f"Blocked: unusable path: {exc}") from exc
    if is_sensitive_path(resolved):
        raise PermissionError(f"Blocked: access to sensitive path: {resolved}")
    return Path(resolved).read_text(encoding="utf-8")


MAX_FILE_BYTES = 50 * 1024 * 1024  # 50 MB safety cap


class FileTooLargeError(Exception):
    """Raised when a file exceeds MAX_FILE_BYTES."""


def safe_read_file_bytes(raw: str, *, opened: Callable[[int], None] | None = None) -> bytes | None:
    """Read file bytes through centralized is_sensitive_path() enforcement.

    Returns file content as bytes, or None if path is rejected or unreadable. *opened*, when
    given, is asked of the open file's descriptor before a byte is read, and what it raises is
    raised: a refusal of the file for what it is on disk, which its path can't tell
    (``file_scope.refuse_audit_file``: a hard link to the security log's files).
    """
    path = validate_file_path(raw)
    if path is None:
        return None
    from pathlib import Path

    p = Path(path)
    try:
        with p.open("rb") as fh:
            if opened is not None:
                opened(fh.fileno())
            data = fh.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise FileTooLargeError(f"File exceeds {MAX_FILE_BYTES // (1024 * 1024)} MB safety cap")
        return data
    except OSError:
        return None


# ── Script Hooks ──


@dataclass
class ScriptHook:
    """Executable hook that runs on a trigger event via a registered ActionProvider.

    Each hook record names its provider (``bash``, ``webhook``, …) and stores
    provider-specific config (e.g. ``{"command": "..."}`` for bash,
    ``{"url": "...", "method": "POST"}`` for webhook). The provider's
    ``execute()`` method handles the actual side-effect.

    Bash provider follows the ACP agent hook semantics:
    - exit 0: success (stdout → context for AgentSpawn/UserPromptSubmit, fenced, :func:`take_in`)
    - exit 2: block tool (PreToolUse only, stderr → LLM)
    - other: warning (stderr shown to user)

    ``capabilities`` is the grant a store trigger carries (`triggers.grants`): what the owner
    allowed its action to run, frozen when they said yes. A hook fires unattended on the agent's own
    events — every prompt, every tool call — so one whose action it is not allowed to run is refused
    like a trigger's (:func:`run_script_hook`).
    """

    id: str = ""
    name: str = ""
    event: str = HOOK_EVENT_USER_PROMPT_SUBMIT
    matcher: str = ""  # tool matcher for PreToolUse/PostToolUse (empty = all tools)
    provider: str = "bash"
    provider_config: dict = field(default_factory=dict)
    timeout: int = 30  # seconds
    enabled: bool = True
    capabilities: dict = field(default_factory=dict)
    last_run: float = 0.0
    # "ok" | "error" | "timeout" | "launched" | "queued" | "skipped_incident" | "held_for_rung" |
    # "blocked" (the exit-2 block was HONORED, or guardrails refused the action) | "advisory" (the
    # script asked to block and the seam could not honor it) | "blocked_injection" (the
    # injection screen refused the text it was handed, so it did not run) | "withheld" (it ran,
    # and the screen refused what it printed) | "declined" (a fire its rung held, which you declined
    # to run when it asked). Every literal must have a key in
    # `triggers.history.HOOK_STATUS_TO_OUTCOME`, which reports an unmapped one as a failure.
    last_status: str = ""
    run_count: int = 0
    #: How long its last run took, in milliseconds (0 before it has run).
    last_duration_ms: int = 0

    @property
    def workflow(self) -> dict:
        """The hook's action in the shape a store trigger holds its own (``workflow.inline``), which
        is the shape the grant reads (`triggers.grants`), so one rule answers for both."""
        return {"inline": {"provider": self.provider, "config": self.provider_config}}

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ScriptHook":
        capabilities = data.get("capabilities")
        return cls(
            id=data.get("id", str(uuid.uuid4())[:8]),
            name=data.get("name", ""),
            event=data.get("event", HOOK_EVENT_USER_PROMPT_SUBMIT),
            matcher=data.get("matcher", ""),
            provider=data.get("provider", "bash"),
            provider_config=dict(data.get("provider_config") or {}),
            timeout=data.get("timeout", 30),
            # On unless switched off; a switch that reads as neither yes nor no leaves the hook off,
            # since it runs a script (a raw "false" was truthy wherever the hook was checked).
            enabled=strict_bool(
                data.get("enabled"), field="script hook enabled", default=False, absent=True
            ),
            capabilities=dict(capabilities) if isinstance(capabilities, dict) else {},
            last_run=data.get("last_run", 0.0),
            last_status=data.get("last_status", ""),
            run_count=data.get("run_count", 0),
            last_duration_ms=data.get("last_duration_ms", 0),
        )


#: A hook's fields that belong to one home, not to what the hook IS: whether it runs there, the
#: owner's yes to what it runs there (``capabilities``, `triggers.grants`), and what happened when
#: it ran. The hook counterpart of ``triggers.store.RUNTIME_FIELDS``, for the same two rules: a hook
#: from another home arrives without them (:func:`hook_arrived_from_another_home`), and two homes
#: never compare them (:func:`hook_what_it_is`). Every `ScriptHook` field is here or part of what
#: the hook is, and a test fails on one that is neither.
HOOK_RUNTIME_FIELDS: tuple[str, ...] = (
    "enabled",
    "capabilities",
    "last_run",
    "last_status",
    "run_count",
    "last_duration_ms",
)


def hook_what_it_is(row: dict) -> dict:
    """A ``hooks.json`` row as a person made it: without :data:`HOOK_RUNTIME_FIELDS`, and without
    the provider-config keys that loosen whether its agent asks (`automation_posture`), which like
    a grant are the owner's yes in one home. What two homes compare, and all that a hook from
    another home brings with it."""
    from personalclaw.automation_posture import loosened_keys

    kept = {name: value for name, value in row.items() if name not in HOOK_RUNTIME_FIELDS}
    config = kept.get("provider_config")
    if isinstance(config, dict):
        dropped = loosened_keys(config)
        if dropped:
            kept["provider_config"] = {k: v for k, v in config.items() if k not in dropped}
    return kept


def hook_arrived_from_another_home(row: dict) -> dict:
    """A hook from another home, as it is brought into this one: what it is
    (:func:`hook_what_it_is`), switched off. A hook runs on the agent's own events — every prompt,
    every tool call — so one from elsewhere runs here only once someone here switches it on, which
    asks first for what it runs (``dashboard.handlers.trigger_consent.switch_on_grant``). The rule
    every way one arrives applies — the ``hooks`` inventory entry's ``arrives``: a device sync, a
    snapshot or archive merge (``durability.reconcile.bring_in``), and a sync conflict resolved
    with the other machine's version or a drafted merge of a hook this home no longer has (one it
    has takes the version in as an edit, :func:`hook_edit_arrived_from_another_home`)."""
    arrived = hook_what_it_is(row)
    arrived["enabled"] = False
    return arrived


def hook_edit_arrived_from_another_home(here: dict, edited: dict) -> dict:
    """*edited* — a hook this home has (*here*) with the edit another home made to it taken in — as
    this home writes it: a device sync's rule for a hook only the other home changed since the two
    last agreed on it (the ``hooks`` inventory entry's ``edit_arrives``).

    *edited* holds what the hook is as the other home made it (:func:`hook_what_it_is`), and this
    home's switch, runs and grant (:data:`HOOK_RUNTIME_FIELDS`). The grant keeps only what the
    edited action still runs as it ran here (``triggers.grants.narrow``), as the editor's save keeps
    it, so a changed command waits for the owner's yes here: a yes is given where the owner is shown
    what runs."""
    from personalclaw.triggers import grants

    before, after = ScriptHook.from_dict(here), ScriptHook.from_dict(edited)
    grants.narrow(after, before)
    out = dict(edited)
    if after.capabilities != before.capabilities:
        out["capabilities"] = after.capabilities
    return out


@dataclass
class ScriptHookResult:
    """Result of executing a script hook."""

    hook_id: str
    hook_name: str
    event: str
    stdout: str = ""
    stderr: str = ""
    exit_code: int = -1
    error: str = ""
    duration_ms: int = 0
    #: The seconds it was given, when it gave no answer within them (0 when it answered).
    timed_out_after: int = 0

    @property
    def blocked(self) -> bool:
        """PreToolUse exit code 2 = block tool."""
        return self.exit_code == 2

    @property
    def succeeded(self) -> bool:
        return self.exit_code == 0


#: The kind a lifecycle hook's text is fenced as, beside the trigger it is (``lifecycle:<id>``): the
#: Triggers page's name for a hook, and the key of its event's prose in
#: ``triggers.screen.UNTRUSTED_PAYLOAD_KEYS``.
LIFECYCLE_KIND = "lifecycle"


@dataclass(frozen=True)
class HandedOn:
    """What a hook's fire hands its action (:func:`hand_on`): its event's context and payload with
    their words fenced, or ``refused``, the injection screen's groups, and nothing else."""

    context: str = ""
    payload: dict = field(default_factory=dict)
    refused: tuple[str, ...] = ()


def hand_on(hook: ScriptHook, context: str, hook_event: dict) -> HandedOn:
    """What *hook* hands its action of what its event carried: the one door every hook kind's
    context passes through on its way out of the gateway (``tests/test_hook_context_census.py``).

    The action may be a script, a request to another service or another agent's task, so the
    words the event carried are text from outside by the time they reach it. They go through the
    door every text from outside takes into a prompt (``outside_text.admit``): read by the
    injection screen, then fenced as data with the hook as their source. That is the context, when
    its event's is words (:data:`NAMES_ONLY_EVENTS`), and the event's own prose, a prompt or a
    tool's result (``outside_text.admit_payload`` under :data:`LIFECYCLE_KIND`), the walk a stored
    trigger's fire hands its payload through. Text that is fenced whole, as where it arrived, keeps
    that fence, and text that only quotes a marker is fenced like any other. A screen that refuses
    the words hands on nothing. Names, and the call a tool event carries, go on as they are: a
    policy hook judges a call as it was made.
    """
    from personalclaw.outside_text import admit, admit_payload

    trigger_id = f"{LIFECYCLE_TRIGGER_PREFIX}{hook.id}"
    handed = admit_payload(hook_event, kind=LIFECYCLE_KIND, trigger_id=trigger_id)
    refused = set(handed.refused)
    if hook.event not in NAMES_ONLY_EVENTS:
        # Labelled as the event's prose is, so the two read as one source.
        words = admit(
            context,
            source=f"trigger:{trigger_id}",
            source_type=LIFECYCLE_KIND,
            source_id=trigger_id,
            transformation_path="fire:context",
            fenced_where_it_arrived=True,
        )
        refused.update(words.refused)
        context = words.text
    if refused:
        return HandedOn(refused=tuple(sorted(refused)))
    return HandedOn(context=context, payload=handed.payload)


@dataclass(frozen=True)
class TakenIn:
    """What the gateway takes back of a hook's action (:func:`take_in`): what it printed, fenced,
    and its block's reason, with ``refused``, the injection screen's groups for what it kept as
    nothing."""

    stdout: str = ""
    stderr: str = ""
    refused: tuple[str, ...] = ()


def take_in(hook: ScriptHook, stdout: str, stderr: str, *, blocked: bool) -> TakenIn:
    """What the gateway takes back of what *hook*'s action printed: the one door a hook's output
    comes back through, on its way into the agent's next turn.

    What it printed (*stdout*) is the context a hook adds to a turn, so it goes through the door
    every text from outside takes into a prompt (``outside_text.admit``): read by the injection
    screen and fenced as data with the hook as its source, whatever it holds. A program's output is
    text from outside, and a fence it printed is only text inside the new one. Refused, it is kept
    as nothing. A block's reason (*stderr* when *blocked*) goes on unfenced, inside the refusal's
    own sentence and on the refused call's card, cut at 200 characters, so it is kept only when the
    screen matches nothing in it. Any other *stderr* is a warning for the log and the hook's Test,
    which no model reads, and stays as it is.
    """
    from personalclaw.outside_text import admit

    trigger_id = f"{LIFECYCLE_TRIGGER_PREFIX}{hook.id}"
    refused: set[str] = set()
    printed = admit(
        stdout,
        source=f"trigger:{trigger_id}",
        source_type=LIFECYCLE_KIND,
        source_id=trigger_id,
        transformation_path="hook:stdout",
    )
    refused.update(printed.refused)
    stdout = printed.text
    if blocked and stderr.strip():
        reason = admit(
            stderr,
            source=f"trigger:{trigger_id}",
            source_type=LIFECYCLE_KIND,
            source_id=trigger_id,
            transformation_path="hook:block-reason",
        )
        if not reason.clean:
            refused.update(reason.refused or reason.flagged)
            stderr = ""
    return TakenIn(stdout=stdout, stderr=stderr, refused=tuple(sorted(refused)))


def _hook_config(hook: "ScriptHook", provider: object) -> tuple[dict, tuple[str, ...], str]:
    """``(config, filled, refusal)``: the config *hook*'s action is handed, the values filled into
    it (``triggers.secrets.resolve_for``, its own held settings first), and the sentence that
    refuses the run when a secret it uses does not resolve (``""`` otherwise)."""
    from personalclaw.triggers import cannot_run
    from personalclaw.triggers import secrets as trigger_secrets

    try:
        config, filled = trigger_secrets.resolve_for(
            provider, hook.provider_config, trigger_id=held_owner_id(hook.id)
        )
    except trigger_secrets.UnresolvedSecret as exc:
        return hook.provider_config, (), cannot_run.missing_secret(exc)
    return config, filled, ""


def _dispatch_key(hook: "ScriptHook", hook_event: dict) -> str:
    """The session *hook*'s action is judged under.

    `parent_session_key` rides the event payload when a subagent fired the hook; it lets the
    run's SafetyProfile layer its extra deny globs.

    🔴 A top-level fire omitted it → "" → classified ATTENDED → INTERACTIVE, so the whole profile
    layer was skipped. By the same reasoning the incident kill switch already applies — a hook's
    ACTION is an automated side-effect even when its triggering event happened in an interactive
    turn — a hook fire with no parent session is an unattended dispatch, and resolves as one.
    """
    from personalclaw.guardrails.policy import unattended_dispatch_key

    return str(hook_event.get("parent_session_key", "")) or unattended_dispatch_key(
        f"hook:{hook.id}"
    )


def hook_folder(cwd: str = "") -> tuple[str, str]:
    """``(folder, refusal)``: the folder a lifecycle hook runs in and is told it runs in (its
    payload's ``cwd``), or the sentence that refuses the run.

    *cwd* is the working folder of the chat or helper the hook fires for, which its fire site reads
    from that chat or helper and never from the event. It runs there, as the file system resolves
    it: a folder that chat already works in, so a hook reaches no folder its chat's own tools do
    not. Fired for no chat (a Test, a workflow, an event), it runs in the workspace a chat with no
    folder of its own works in (``config.loader.default_workspace_dir``).

    🔴 Never the gateway's own folder. Every hook was told ``cwd: os.getcwd()`` and ran there,
    wherever the gateway was started from, so a formatter or a ``git status`` acted on a folder
    nobody was working in, and its safety checks judged that folder. A folder that is not one (a
    relative path, one that is gone, a sensitive one), or no usable workspace, refuses the run
    instead: running it anywhere else acts on the wrong files.
    """
    from personalclaw.config.loader import default_workspace_dir
    from personalclaw.security import is_sensitive_path

    named = str(cwd or "").strip()
    if not named:
        if folder := default_workspace_dir():
            return folder, ""
        return "", "it was fired for no chat, and no usable workspace is set to run it in"
    resolved = os.path.realpath(named) if os.path.isabs(named) else ""
    if resolved and os.path.isdir(resolved) and not is_sensitive_path(resolved):
        return resolved, ""
    return "", f"the folder its chat works in ({named}) is not a folder it can run in"


def _hook_payload(hook: "ScriptHook", hook_event: dict | None, folder: str, *, test: bool) -> dict:
    """The event *hook* is handed: *hook_event* (its event alone, for a Test from the Triggers
    page), told *folder* as its ``cwd``, and tagged ``test`` for a rehearsal so a provider can tell
    it from the real thing. A copy: the caller's dict is not ours to change."""
    payload = dict(hook_event) if hook_event is not None else {"hook_event_name": hook.event}
    payload["cwd"] = folder
    if test:
        payload["test"] = True
    return payload


def held_owner_id(hook_id: str) -> str:
    """The id a lifecycle trigger's held settings are kept under (``triggers.held_secrets``):
    apart from every stored trigger's, so the two kinds never share a key."""
    return f"{LIFECYCLE_TRIGGER_PREFIX}{hook_id}"


def _withhold(
    hook: ScriptHook, route: Any, handed: HandedOn, *, label: str, can_wait: bool
) -> None:
    """Say that *hook*'s action did not run on its own: its rung (*route*) holds it.

    🔴 An action that asks first (`one_tap`) filed "<hook> is waiting for you", which registered no
    question, so nothing on it ran the action. Now, on an event that can wait (*can_wait*), the
    hold is the hook's question, as a stored trigger's held fire is (`parks.hold_fire`): one Inbox
    row, keyed by the hook's trigger id, whose Approve runs its action once for the event it held,
    as your run (`trigger_runs.api_trigger_answer`, then :meth:`ScriptHookStore.answer_held`), and
    whose Deny records that you declined. A later event before you answer keeps the one question,
    and Approve runs the newest.

    A check made before a tool call (a gating fire) cannot wait: the call was let through or
    blocked as it was made, and a check run later would judge nothing. Its hold is explained, not
    asked, and so is a Test's. An action that only drafts files its proposal.
    """
    from personalclaw.guardrails.rungs import ROUTE_ASK, announce_withheld
    from personalclaw.triggers import parks

    name = hook.name or hook.provider
    refs = {"hook": hook.id, "provider": hook.provider}
    if route.route == ROUTE_ASK and can_wait:
        parks.hold_fire(
            _HeldHook(id=f"{LIFECYCLE_TRIGGER_PREFIX}{hook.id}", name=name),
            handed.payload,
            provider=hook.provider,
            reason=route.reason,
            label=label,
            context=handed.context,
            refs={"action_type": route.key, "rung": route.rung, **refs},
            hook=True,
        )
        return
    if route.route == ROUTE_ASK:
        title = f"{name} did not run"
        body = (
            f"The {hook.provider!r} action on the {hook.event} event asks first, and a check made "
            f"before a tool call cannot wait for an answer, so it did not run: {route.reason}."
        )
    else:
        title = f"{name} is waiting for you"
        body = (
            f"The {hook.provider!r} action on the {hook.event} event did not run: {route.reason}."
        )
    announce_withheld(
        route,
        title=title,
        body=body,
        refs=refs,
        dedup_key=f"autonomy_hold:{route.key}:hook:{hook.id}",
    )


@dataclass(frozen=True)
class _HeldHook:
    """A lifecycle trigger as a held fire's question names it (`parks.hold_fire`): by its trigger
    id (``lifecycle:<id>``), which no stored trigger's id is, and its name."""

    id: str
    name: str


def _finished(
    hook: ScriptHook,
    result: Any,
    taken: TakenIn,
    route: Any,
    *,
    enforced: bool,
    record: Callable[[str, int], None],
) -> ScriptHookResult:
    """What *hook*'s fire answers once its action has returned *result* and what it printed was
    *taken* back through the door (`take_in`, which :func:`run_script_hook` calls itself): the
    status *record* writes for it, its audit row at the rung *route* gave it, and its exit code.
    *enforced* says whether the fire gates a tool call, which decides what a block request
    records."""
    from personalclaw.guardrails.rungs import record_execution

    withheld = ""
    if taken.refused:
        groups = ", ".join(taken.refused)
        logger.warning(
            "hook %s: the injection screen refused what it printed (%s); none of it was kept",
            hook.id,
            groups,
        )
        withheld = (
            f"“{hook.name or hook.provider}” printed text the injection screen refused "
            f"({groups}); none of it was kept."
        )

    if result.blocked:
        # 🔴 REPORTED ≠ ENFORCED. `ActionResult.blocked` is a REQUEST ("PreToolUse exit_code 2
        # is a block signal"), not evidence that anything was stopped, and only the gating seam
        # turns it into a refusal. Writing `blocked` for any exit 2 is what let an informational
        # fire report `blocked` beside `enforcement: enforcing` while the out-of-workspace write it
        # claimed to stop landed on disk — measured on codex and again on claude-code, where the
        # hook fired 3× and the file still held its content. Worse than inert: it reported success.
        #
        # `advisory` is deliberately the same word as `ENFORCEMENT_ADVISORY`: one vocabulary, two
        # levels. `enforcement` says whether this hook CAN block; this says whether the last fire
        # DID. Both are needed — a bound, enforcing hook still reaches this branch when an ACP
        # `EVENT_TOOL_CALL` frame arrives already auto-approved.
        _status = "blocked" if enforced else "advisory"
    elif result.success:
        # Honest "started ≠ succeeded": a fire-and-forget action (run-prompt/
        # run-workflow/invoke-agent) only LAUNCHED a background turn — record
        # "launched" so the lifecycle-trigger badge doesn't overstate it as a
        # verified success, matching the schedule path's run-record status.
        # `queued` is carried through for the same reason and is weaker still: under
        # `on_overlap: queue` nothing started at all, so folding it into "ok"
        # would report work that has not begun as work that finished.
        _status = result.outcome if result.outcome in ("launched", "queued") else "ok"
        if _status == "ok" and withheld:
            # It did its work, and what it printed, the context it adds to a turn, was refused:
            # "ok" would say its output reached the agent.
            _status = "withheld"
    elif result.error and "Timed out" in result.error:
        _status = "timeout"
    else:
        _status = "error"
    record(_status, result.duration_ms)

    # The run's audit row at the rung it took, and at `auto_with_undo` its undo. Only for an
    # action that succeeded — a failed action has nothing to take back.
    if result.success:
        record_execution(
            route,
            result,
            label=hook.name or hook.provider,
            refs={"hook": hook.id, "provider": hook.provider},
        )

    # A provider that populated the envelope on a failed result surfaces its
    # WHAT/WHY/FIX text as the error (else the plain provider error string).
    error_text = result.agent_error.render() if result.agent_error is not None else result.error
    # An action that failed before it exited of its own (its command could not start, was refused
    # its sandbox or timed out, its provider failed) gave no answer, so it has no exit code: -1, as
    # every fire above that did not run, never the 0 its result defaults to, which reads as a hook
    # that exited cleanly and let the call go on (`pre_tool_hooks`).
    exited = result.success or result.blocked or (result.exit_code or 0) > 0
    return ScriptHookResult(
        hook_id=hook.id,
        hook_name=hook.name,
        event=hook.event,
        stdout=taken.stdout,
        stderr=taken.stderr,
        exit_code=result.exit_code if exited and result.exit_code is not None else -1,
        error=" ".join(text for text in (error_text, withheld) if text),
        duration_ms=result.duration_ms,
        timed_out_after=_given(hook) if _status == "timeout" else 0,
    )


def _given(hook: ScriptHook) -> int:
    """The seconds *hook*'s action is given to answer: its provider's own ``timeout`` setting when
    it has one (a command's, as ``bash`` reads it), else the hook's."""
    try:
        return int(hook.provider_config.get("timeout", 0) or 0) or int(hook.timeout)
    except (TypeError, ValueError):
        return int(hook.timeout or 0)


def _the_same_run(hook: ScriptHook) -> str:
    """What makes two hooks one run in a fire: what runs, on what, for how long, under which yes
    (`triggers.grants`). Never its id or name, which only tell copies apart."""
    return json.dumps(
        [
            hook.provider,
            hook.provider_config,
            hook.event,
            hook.matcher,
            hook.timeout,
            hook.capabilities,
        ],
        sort_keys=True,
        default=str,
    )


#: Which hooks may run side by side in one fire, by their provider: on a tool call (the gating
#: seam, :data:`BLOCKING_EVENTS`) the ones named here, and on every other event none yet. Every
#: other provider keeps its configured order, one after another, as before: an action whose effects
#: another hook's could interleave with (a store written without a lock, a message delivered, a run
#: launched), and every provider an app contributes, which nobody here has read.
#:
#: On a tool call run order changes neither what a hook is handed nor which block wins (the verdict
#: reads the results in configured order), so the owner's own policy commands may run at once; what
#: one leaves for another is the owner's to lock or merge (the hooks guide says so). A provider is
#: added here only by a security review that read it for ordering effects, never a store writer or
#: a delivery.
SIDE_BY_SIDE_ON_A_TOOL_CALL: frozenset[str] = frozenset({"bash", "run-script"})
SIDE_BY_SIDE_ON_OTHER_EVENTS: frozenset[str] = frozenset()


def _keeps_its_order(hook: ScriptHook, event: str) -> bool:
    """Whether *hook* runs in its configured order, one after another with the others that do, in a
    fire of *event*, rather than side by side (:data:`SIDE_BY_SIDE_ON_A_TOOL_CALL`)."""
    free = SIDE_BY_SIDE_ON_A_TOOL_CALL if event in BLOCKING_EVENTS else SIDE_BY_SIDE_ON_OTHER_EVENTS
    return hook.provider not in free


def _as_copy(result: ScriptHookResult, copy: ScriptHook) -> ScriptHookResult:
    """The one run's *result*, as *copy*'s: under its own id and name."""
    return replace(result, hook_id=copy.id, hook_name=copy.name, event=copy.event)


async def _side_by_side(
    hooks: list[ScriptHook],
    run: Callable[[ScriptHook], Awaitable[ScriptHookResult]],
    *,
    in_order: Callable[[ScriptHook], bool],
) -> list[ScriptHookResult]:
    """*run* for each of *hooks*, one run per group of copies (:func:`_the_same_run`): those
    *in_order* says keep their order one after another, in *hooks*' order, beside the rest, which
    run at once. Each hook's result comes back in *hooks*' order, whichever finished first. A copy
    takes the run's status and duration as its own; a run that raised is a result that did not run
    (exit -1), and the next in order still runs. A stop starts no run and ends every command under
    way; a ``run-script`` hook's script runs on a worker thread, which runs to its own timeout."""
    groups: dict[str, list[ScriptHook]] = {}
    for hook in hooks:
        groups.setdefault(_the_same_run(hook), []).append(hook)
    leads = [copies[0] for copies in groups.values()]
    free = [lead for lead in leads if not in_order(lead)]
    ordered = [lead for lead in leads if in_order(lead)]

    async def one_after_another() -> list[ScriptHookResult | BaseException]:
        answered: list[ScriptHookResult | BaseException] = []
        for lead in ordered:
            try:
                answered.append(await run(lead))
            except Exception as exc:  # noqa: BLE001 - it did not run; the next in order still runs
                answered.append(exc)
        return answered

    at_once, in_turn = await asyncio.gather(
        asyncio.gather(*(run(hook) for hook in free), return_exceptions=True),
        one_after_another(),
    )
    by_lead: dict[str, ScriptHookResult] = {}
    for lead, answer in zip([*free, *ordered], [*at_once, *in_turn]):
        if isinstance(answer, BaseException):
            logger.warning("hook %s raised while it ran", lead.id, exc_info=answer)
            answer = ScriptHookResult(
                hook_id=lead.id, hook_name=lead.name, event=lead.event, error="it did not run"
            )
        by_lead[lead.id] = answer
    results = []
    for copies in groups.values():
        lead = copies[0]
        for copy in copies[1:]:
            copy.last_run, copy.last_status = lead.last_run, lead.last_status
            copy.run_count += 1
            copy.last_duration_ms = lead.last_duration_ms
    for hook in hooks:
        lead = groups[_the_same_run(hook)][0]
        answer = by_lead[lead.id]
        results.append(answer if hook is lead else _as_copy(answer, hook))
    return results


async def run_script_hook(
    hook: ScriptHook,
    context: str = "",
    hook_event: dict | None = None,
    *,
    enforced: bool = False,
    test: bool = False,
    cwd: str = "",
    answered: Any = None,
) -> ScriptHookResult:
    """Dispatch hook execution through its registered ActionProvider, in the folder *cwd* names
    (:func:`hook_folder`).

    ``answered`` is a held fire you approved (a `triggers.parks.TriggerPark`, from the question
    :func:`_withhold` asked): its action runs once, now, for the event it held, with that event as
    this door left it then (the park's payload and context, screened and fenced, so not again),
    in the folder it was told then. Past the rung that held it, since your yes is what the rung
    asked for; every other gate holds.

    ``enforced`` declares that THIS fire's result is consumed as a gate — the caller reads the
    exit-2 signal and rejects the tool. It decides which status an exit 2 records: ``blocked``
    when the block was honored, ``advisory`` when it was only reported.

    **The default is False on purpose.** Every caller that does not gate — the informational
    :func:`fire_tool_hooks` seam, the "Run now" button in the trigger UI, any future site — gets
    the honest status without knowing this parameter exists. Claiming enforcement has to be
    opt-in, for the same reason :func:`hook_enforcement` never returns ``enforcing`` on a maybe.

    ``test`` marks a REHEARSAL (the panel's Test button), mirroring the event-trigger fire
    seam (#609): every gate — incident, denylist, rung routing — is preserved and NOT
    bypassed, and the action genuinely executes, but (a) the payload is tagged ``test`` so a
    provider can tell a rehearsal from the real thing, and (b) nothing is written into the
    hook's ``run_count`` / ``last_run`` / ``last_status`` — that is the trigger's REAL fire
    history, and "Ran 2×  · ok" where both runs were Test clicks is the UI's only claim about
    a trigger that has never actually fired.
    """
    from personalclaw.action_providers import get_action_provider
    from personalclaw.action_providers.base import ActionContext
    from personalclaw.action_providers.registry import _ensure_default_providers_registered

    _ensure_default_providers_registered()
    if answered is not None:
        held_event = dict(getattr(answered, "payload", None) or {})
        folder, no_folder = hook_folder(str(held_event.get("cwd", "") or ""))
        hook_event = {**held_event, "cwd": folder}
    else:
        folder, no_folder = hook_folder(cwd)
        hook_event = _hook_payload(hook, hook_event, folder, test=test)

    def _record(status: str, duration_ms: int = 0) -> None:
        # Every terminal branch records through here so the rehearsal rule cannot
        # drift per branch: a test NEVER writes the hook's real fire history.
        # The conditional closes the vocabulary at this single choke point — the
        # status rail infers exactly this tuple (plus the "error" fallback) and
        # checks each member against HOOK_STATUS_TO_OUTCOME, so a branch inventing
        # a status is a caught red and an unmapped one degrades to "error" rather
        # than shipping unmapped.
        if test:
            return
        hook.last_run = time.time()
        hook.last_status = (
            status
            if status
            in (
                "ok",
                "error",
                "timeout",
                "launched",
                "queued",
                "blocked",
                "advisory",
                "held_for_rung",
                "skipped_incident",
                "blocked_injection",
                "withheld",
                "declined",
            )
            else "error"
        )
        hook.run_count += 1
        # The run's duration beside the time it ran, always the pair of one run: 0 for one that
        # was not timed (refused, held, skipped), so no older run's time shows beside a newer one.
        hook.last_duration_ms = int(duration_ms or 0)

    def _refused(why: str, status: str) -> ScriptHookResult:
        # A fire refused before its action ran, said in *why*. On the gating seam the refusal BLOCKS
        # the tool rather than letting it through: a policy hook that did not run cannot say the
        # call is safe, so a refusal never quietly switches a safeguard off.
        _record(status)
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            stderr=why if enforced else "",
            exit_code=2 if enforced else -1,
            error=why,
        )

    provider = get_action_provider(hook.provider)
    if provider is None:
        _record("error")
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error=f"Unknown action provider {hook.provider!r}",
        )

    # 🔴 THE GRANT (`triggers.grants`), as every trigger's dispatch checks it. A hook runs its action
    # on the agent's own events with nobody pressing anything, so one whose action the owner has not
    # allowed — a hook made before hooks carried a grant, or a hooks.json edited by hand — does not
    # run it. Measured on `main`: an ungranted `bash` hook ran its command on the next prompt. On
    # the gating seam its refusal blocks the tool, and the owner lifts it with one Allow.
    from personalclaw.triggers import grants

    ungranted = grants.missing(hook)
    if ungranted:
        return _refused(grants.refusal(hook, ungranted), "blocked")
    if no_folder:
        return _refused(f"“{hook.name or hook.provider}” did not run: {no_folder}.", "error")

    # 🔴 THE INJECTION SCREEN AND THE FENCE, as a stored trigger's fire runs them on its payload.
    # What the event carried leaves the gateway here, so its words are screened and fenced on the
    # way out (`hand_on`). A refusal is a `blocked_injection` fire, said in a sentence that names
    # the pattern class and never the text, as the trigger fire's row does.
    handed = (
        HandedOn(context=str(getattr(answered, "context", "") or ""), payload=hook_event)
        if answered is not None
        else hand_on(hook, context, hook_event)
    )
    if handed.refused:
        groups = ", ".join(handed.refused)
        logger.warning(
            "hook %s not run: the injection screen refused the text it was handed (%s)",
            hook.id,
            groups,
        )
        return _refused(
            f"“{hook.name or hook.provider}” was handed text the injection screen refused "
            f"({groups}), so it did not run.",
            "blocked_injection",
        )

    # The hook is the trigger that ran this action, as a stored trigger's dispatch says it is
    # (#3716): an agent it starts lists its approvals under the hook, and a call nobody answered
    # leaves a note that opens it. Addressed the way the Triggers page lists it, so it cannot be
    # mistaken for a stored trigger's id.
    ctx = ActionContext(
        event=hook.event,
        context=handed.context,
        payload=handed.payload,
        trigger_id=f"{LIFECYCLE_TRIGGER_PREFIX}{hook.id}",
        cwd=folder,
    )
    # Incident kill switch: a script hook's ACTION is an automated
    # side-effect (bash/webhook/spawn), so it is suspended during an incident even
    # if its triggering event occurred in an interactive turn — the chat STREAM
    # keeps flowing (a separate path); only the automated action pauses.
    from personalclaw.guardrails.incident import incident_active

    if incident_active():
        _record("skipped_incident")
        if not test:
            # Dropped for good, so the incident counts it, by the hook as the Triggers page names
            # it: a hook keeps no row of each run, only its last.
            from personalclaw.guardrails.incident import note_suppressed
            from personalclaw.workref import work_ref

            note_suppressed("hooks_dropped", work_ref("trigger", ctx.trigger_id))
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error="skipped: incident mode active",
        )
    # `{{secret:NAME}}` filled here, as an automation's fire fills it: a hook handed the provider
    # the placeholder itself. What the hook keeps in the credential store is filled under its own
    # key (`triggers.held_secrets`); a secret that does not resolve refuses the run, naming it, and
    # what the action answers is masked of every value filled in.
    config, filled, missing = _hook_config(hook, provider)
    if missing:
        return _refused(missing, "error")
    # Denylist gate: a hook's action config is checked
    # BEFORE dispatch, so an app-contributed provider inherits the denylist. A
    # blocked action returns a blocked result rather than executing.
    from personalclaw.guardrails.denylist import enforce_action

    _session_key = _dispatch_key(hook, hook_event)
    _deny = enforce_action(  # quoted as written: a secret by its reference
        hook.provider, config, ctx, session_key=_session_key, written=hook.provider_config
    )
    if _deny.blocked:
        _record("blocked")
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            # The rule's code and its sentence, as a trigger's fire records the same refusal.
            error=_deny.refusal(),
        )
    # Rung routing, composed with the denylist gate above and
    # sitting ON TOP of it: a rung never relaxes a block, an incident, or a budget pause.
    # The route comes from the provider NAME alone — the name→type mapping lives on the
    # declaration (`ActionTypeSpec.providers`), so an app-contributed provider is routed by
    # these same lines with no branch of its own here.
    from personalclaw.guardrails.rungs import route_provider_action as _route_action

    route = _route_action(hook.provider, session_key=_session_key)
    if not route.executes and answered is None:
        _withhold(
            hook,
            route,
            handed,
            label=str(getattr(provider, "display_name", "") or hook.provider),
            can_wait=not enforced and not test,
        )
        _record("held_for_rung")
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error=f"held for your approval: {route.reason}",
        )
    from personalclaw.net.policy import egress_held_to

    try:
        # What the action reaches is held to the egress tier of the identity the denylist and the
        # rung judged it under, whichever turn's event fired it; what it was filled with is held
        # for the writers and the model-call guard to mask (`filled_secrets.handed`, as a fire
        # holds it).
        with egress_held_to(_session_key), filled_secrets.handed(filled):
            result = masked_answer(
                await provider.execute(config, ctx, timeout=hook.timeout), filled
            )
    except Exception as exc:  # noqa: BLE001 - a misbehaving provider must not crash the seam
        # A provider that RAISES (rather than returning a
        # failed result) is wrapped in the shared WHAT/WHY/FIX envelope here, so
        # app-contributed providers inherit it without knowing it exists.
        from personalclaw.action_providers import provider_failure

        logger.warning("Action provider %r raised for hook %s", hook.provider, hook.id)
        _record("error")
        agent_error = provider_failure(hook.provider, exc)
        return ScriptHookResult(
            hook_id=hook.id,
            hook_name=hook.name,
            event=hook.event,
            error=masked(agent_error.render(), filled),
        )

    # What the action printed comes back here, on its way into the agent's next turn, so it is
    # screened and fenced as what went out was (`take_in`); what the screen refuses is kept as
    # nothing, and the result says so in its own sentence.
    taken = take_in(hook, result.stdout or "", result.stderr or "", blocked=bool(result.blocked))
    return _finished(hook, result, taken, route, enforced=enforced, record=_record)


# ── Script Hook Store (persistence) ──

_HOOKS_FILE = "hooks.json"


#: How a lifecycle hook is named as a trigger: the Triggers page lists one as ``lifecycle:<id>``,
#: and an action a hook runs carries that id (``ActionContext.trigger_id``).
LIFECYCLE_TRIGGER_PREFIX = "lifecycle:"


#: Where ``hooks.json`` keeps its hooks.
_HOOKS = record_files.Shape(key="hooks")


def _hook_form(record: dict) -> dict:
    """A stored hook as :class:`ScriptHookStore` holds and writes it."""
    return ScriptHook.from_dict(record).to_dict()


#: Why a hook bound to an agent cannot run while ``hooks.json`` cannot be read and the store doesn't
#: hold it (:meth:`ScriptHookStore.fire_for_ids` with ``every_bound``).
HOOKS_FILE_UNREAD = "hooks.json could not be read, so a hook bound to its agent cannot run"


class HooksFileUnread(Exception):
    """A hook bound to an agent is not held because ``hooks.json`` cannot be read."""


def unreadable_file(config_dir: Path | None = None) -> record_files.Unreadable | None:
    """Why ``hooks.json`` cannot be read now, or None when it can (or is not there): what the
    Triggers page says in place of a list of lifecycle triggers that would read as none. While it
    cannot be read, none of them is loaded and none is written (:class:`ScriptHookStore`)."""
    from personalclaw.config.loader import config_dir as _cfg_dir

    try:
        record_files.records((config_dir or _cfg_dir()) / _HOOKS_FILE, _HOOKS)
    except record_files.Unreadable as found:
        return found
    return None


def _hold(hook: "ScriptHook", before: "ScriptHook | None") -> None:
    """Keep what *hook*'s action holds as a credential in the credential store, as a stored
    trigger's is (``triggers.held_secrets``): the record keeps a reference. *before* is the hook as
    stored before this write, so a setting it leaves keeps its key."""
    from personalclaw.triggers import held_secrets

    hook.provider_config = held_secrets.hold_config(
        held_owner_id(hook.id),
        hook.provider,
        hook.provider_config,
        before.provider_config if before is not None else None,
    )


class ScriptHookStore:
    """Persist script hooks to ~/.personalclaw/hooks.json.

    Holds them in memory between writes, and the file has other writers: a sync or a restore's
    merge bringing another machine's hooks in, switched off, and a store opened elsewhere. So every
    write keeps what they wrote since this store read or wrote the file, and every read takes it in
    first (``record_files.written`` / ``taken_in``): the store fires on each tool call and writes
    after, so the list it read before would otherwise have put the file back within seconds.
    """

    def __init__(self, config_dir: Path | None = None):
        from personalclaw.config.loader import config_dir as _cfg_dir

        self._dir = config_dir or _cfg_dir()
        self._path = self._dir / _HOOKS_FILE
        self._hooks: dict[str, ScriptHook] = {}
        self._kept = record_files.Kept(normalize=_hook_form)
        self._load()

    def _load(self) -> None:
        """Read ``hooks.json``. Never raises: an entry that is not a lifecycle trigger is skipped
        and logged, so one bad write cannot stop the rest loading.

        Measured on `main`: the chat's ``hook_register`` wrote its registrations into this file,
        and ``hook_id="hooks"`` replaced the list with an object — every later start raised
        ``AttributeError`` here, the store never loaded, and no lifecycle trigger ran. Callbacks
        have their own file now (`webhook_callbacks`), and nothing but hooks is written to this
        one: by this store, and by a sync or a restore's merge bringing hooks in.

        A file that cannot be read loads no hook, and is never written over: every write refuses
        until it can be read (``record_files.loaded``), and :func:`unreadable_file` says why.
        """
        for entry in record_files.loaded(self._path, _HOOKS, self._kept):
            try:
                hook = ScriptHook.from_dict(entry)
            except (AttributeError, TypeError, ValueError):
                logger.warning("hooks.json: skipping an entry that is not a lifecycle trigger")
                continue
            self._hooks[hook.id] = hook

    def _held(self) -> list[dict]:
        return [h.to_dict() for h in self._hooks.values()]

    def _take_in(self) -> None:
        """Take in what another writer put in ``hooks.json`` since this store last read or wrote
        it — a hook a sync or a restore's merge brought, one another store changed or removed —
        unless this store changed the same hook since."""
        held = {hook_id: hook.to_dict() for hook_id, hook in self._hooks.items()}
        for hook_id, record in record_files.taken_in(self._path, _HOOKS, self._kept, held).items():
            if record is None:
                self._hooks.pop(hook_id, None)
                continue
            try:
                self._hooks[hook_id] = ScriptHook.from_dict(record)
            except (AttributeError, TypeError, ValueError):
                logger.warning("hooks.json: skipping an entry that is not a lifecycle trigger")

    def _commit(self, hooks: dict[str, ScriptHook]) -> None:
        """Write *hooks* as the lifecycle triggers, and hold them once they are written. A write
        refused because ``hooks.json`` cannot be read (``record_files.Unreadable``) leaves the store
        holding what it held: a trigger whose save was refused is neither listed nor run."""
        self._save_snapshot([h.to_dict() for h in hooks.values()])
        self._hooks = hooks

    def list_all(self) -> list[ScriptHook]:
        self._take_in()
        return list(self._hooks.values())

    def unreadable(self) -> record_files.Unreadable | None:
        """Why this store's ``hooks.json`` cannot be read now, or None (:func:`unreadable_file`)."""
        return unreadable_file(self._dir)

    def asks_before_calls(self) -> bool:
        """Whether a hook this store holds could be asked about a tool call: an enabled
        ``PreToolUse`` hook, or any at all while ``hooks.json`` cannot be read, since what it holds
        then is not known (``pre_tool_hooks``)."""
        self._take_in()
        if self.unreadable() is not None:
            return True
        return any(
            hook.enabled and hook.event == HOOK_EVENT_PRE_TOOL_USE for hook in self._hooks.values()
        )

    def get(self, hook_id: str) -> ScriptHook | None:
        self._take_in()
        return self._hooks.get(hook_id)

    def create(self, data: dict) -> ScriptHook:
        """Save a new lifecycle trigger. Refused, before anything is written, for the work of an
        Incognito or Temporary chat: it is kept after the chat and runs later as work of its own
        (`lasting_work`)."""
        lasting_work.refuse(lasting_work.AUTOMATION, lasting_work.CREATE)
        self._take_in()
        hook = ScriptHook.from_dict(data)
        if not hook.id:
            hook.id = str(uuid.uuid4())[:8]
        _hold(hook, None)
        self._commit({**self._hooks, hook.id: hook})
        return hook

    def update(self, hook_id: str, data: dict) -> ScriptHook | None:
        """Change a lifecycle trigger. Refused, before anything is written, for the work of an
        Incognito or Temporary chat, as :meth:`create` is."""
        lasting_work.refuse(lasting_work.AUTOMATION, lasting_work.CHANGE)
        self._take_in()
        held = self._hooks.get(hook_id)
        if not held:
            return None
        if "event" in data and data["event"] not in HOOK_EVENTS:
            raise ValueError(f"invalid event: {data['event']}")
        if "timeout" in data:
            t = data["timeout"]
            if not isinstance(t, int) or not (1 <= t <= 300):
                raise ValueError("timeout must be an integer between 1 and 300")
        if "provider_config" in data and not isinstance(data["provider_config"], dict):
            raise ValueError("provider_config must be an object")
        hook = ScriptHook.from_dict(held.to_dict())
        # `capabilities` is written by the grant path alone (`triggers.grants`): the handler builds
        # this patch from the fields a save may change, and the grant is not one of them.
        for k in (
            "name",
            "event",
            "matcher",
            "provider",
            "provider_config",
            "timeout",
            "enabled",
            "capabilities",
        ):
            if k in data:
                setattr(hook, k, data[k])
        _hold(hook, held)
        self._commit({**self._hooks, hook_id: hook})
        return hook

    def delete(self, hook_id: str) -> bool:
        self._take_in()
        if hook_id in self._hooks:
            self._commit({k: h for k, h in self._hooks.items() if k != hook_id})
            from personalclaw.triggers import held_secrets

            held_secrets.purge(held_owner_id(hook_id))
            return True
        return False

    def toggle(self, hook_id: str) -> ScriptHook | None:
        self._take_in()
        held = self._hooks.get(hook_id)
        if not held:
            return None
        hook = replace(ScriptHook.from_dict(held.to_dict()), enabled=not held.enabled)
        self._commit({**self._hooks, hook_id: hook})
        return hook

    async def fire(
        self,
        event: str,
        context: str = "",
        tool_name: str = "",
        tool_input: dict | None = None,
        tool_response: dict | None = None,
        subagent_id: str = "",
        parent_session_key: str = "",
        agent_role: str = "",
        cwd: str = "",
    ) -> list[ScriptHookResult]:
        """Fire all enabled hooks matching the given event. Returns results.

        ``cwd`` is the working folder of the chat or helper the event is for, where each hook runs
        and what its payload says (:func:`hook_folder`); "" for none: the workspace.

        For PreToolUse/PostToolUse, matcher filters by tool name.
        For AgentSpawn/UserPromptSubmit/Stop, all hooks for that event fire.

        ``subagent_id``/``parent_session_key``/``agent_role`` attribute a
        fire to the subagent that triggered it; they ride the event payload and
        are absent for top-level fires.

        **This path never enforces.** Its results are returned but no caller gates on
        them — :func:`fire_tool_hooks`, ``subagent`` and ``llm_helpers`` reach it when the tool is
        already running — so an exit 2 here records ``advisory``, not ``blocked``.
        Use :meth:`fire_for_ids` for the gating seam.
        """
        return await self._fire(
            event,
            context=context,
            tool_name=tool_name,
            tool_input=tool_input,
            tool_response=tool_response,
            hook_ids=None,
            subagent_id=subagent_id,
            parent_session_key=parent_session_key,
            agent_role=agent_role,
            cwd=cwd,
        )

    async def fire_for_ids(
        self,
        event: str,
        hook_ids: "set[str] | list[str] | None",
        context: str = "",
        tool_name: str = "",
        tool_input: dict | None = None,
        tool_response: dict | None = None,
        depth: int = 0,
        subagent_id: str = "",
        parent_session_key: str = "",
        agent_role: str = "",
        cwd: str = "",
        every_bound: bool = False,
    ) -> list[ScriptHookResult]:
        """Fire only the hooks in ``hook_ids`` that match ``event`` (agent-scoped), each in ``cwd``,
        the working folder of the chat or helper it fires for (:func:`hook_folder`).

        ``every_bound`` says each id is bound to the agent and is to be asked: one this store
        doesn't hold while ``hooks.json`` cannot be read raises :class:`HooksFileUnread`, and fires
        nothing. A bound hook deleted from a readable file fires nothing, as an id not held always
        has, and one the store read before the file was damaged still fires.

        The agent-scoped firing primitive: an agent references a subset of the
        hook library and only those hooks fire for it — global hooks are NOT run.
        ``hook_ids=None`` is treated as "no scoped hooks" → fires nothing (use
        :meth:`fire` for the global set). An empty collection likewise fires nothing.
        Matcher/enabled/event filtering is identical to :meth:`fire`.

        ``depth`` is the recursion depth of the originating agent (0 = the user's
        top-level agent); it is injected into the event payload as
        ``__hook_depth`` so the ``invoke-agent`` action can bound spawn recursion.

        ``subagent_id``/``parent_session_key``/``agent_role`` attribute the
        fire to a subagent; additive optional payload fields, absent at top level.

        **This is the gating seam, and that is why it passes ``enforced=True``.** Its one
        caller for a tool call, the step every path asks (``pre_tool_hooks``), turns an exit-2
        result into the call's refusal, so a block recorded from here really happened; the chat
        runner fires the turn's other lifecycle events through it, none of which can block. A
        future caller that ignores the results would make the status a lie again;
        ``test_hook_advisory_status`` pins the ones that exist.
        """
        if not hook_ids:
            return []
        allow = set(hook_ids)
        if every_bound:
            self._take_in()
            if not allow <= set(self._hooks) and self.unreadable() is not None:
                raise HooksFileUnread(HOOKS_FILE_UNREAD)
        return await self._fire(
            event,
            context=context,
            tool_name=tool_name,
            tool_input=tool_input,
            tool_response=tool_response,
            hook_ids=allow,
            depth=depth,
            enforced=True,
            subagent_id=subagent_id,
            parent_session_key=parent_session_key,
            agent_role=agent_role,
            cwd=cwd,
        )

    async def _fire(
        self,
        event: str,
        *,
        context: str = "",
        tool_name: str = "",
        tool_input: dict | None = None,
        tool_response: dict | None = None,
        hook_ids: "set[str] | None" = None,
        depth: int = 0,
        enforced: bool = False,
        subagent_id: str = "",
        parent_session_key: str = "",
        agent_role: str = "",
        cwd: str = "",
    ) -> list[ScriptHookResult]:
        """Shared firing core. ``hook_ids`` (when not None) restricts firing to
        that allow-set of hook ids; None fires every enabled matching hook. Each runs in ``cwd``
        (:func:`run_script_hook` resolves it, and writes it into the payload).

        ``enforced`` rides down to :func:`run_script_hook` so an exit 2 is recorded as a real
        ``blocked`` only on the gating seam. It is ANDed with
        :data:`BLOCKING_EVENTS` here: ``PreToolUse`` is the one event with a block seam at all, so
        a ``Stop`` hook that exits 2 records ``advisory`` no matter who fired it — there was
        nothing for it to block."""
        # Build base hook event (its `cwd` is the folder each hook runs in, written as it runs)
        hook_event: dict = {"hook_event_name": event}
        # Recursion depth for invoke-agent's spawn bound. Reserved key.
        hook_event["__hook_depth"] = depth
        # Subagent attribution: present only when a subagent fires, so a
        # top-level chat fire's payload omits them. Hook scripts read these to
        # attribute a tool call to the subagent that made it.
        if subagent_id:
            hook_event["subagent_id"] = subagent_id
        if parent_session_key:
            hook_event["parent_session_key"] = parent_session_key
        if agent_role:
            hook_event["agent_role"] = agent_role
        if event == HOOK_EVENT_USER_PROMPT_SUBMIT and context:
            hook_event["prompt"] = context
        if tool_name:
            hook_event["tool_name"] = tool_name
        if tool_input is not None:
            hook_event["tool_input"] = tool_input
        if tool_response is not None:
            hook_event["tool_response"] = tool_response

        self._take_in()
        matching = []
        for hook in list(self._hooks.values()):
            if not hook.enabled or hook.event != event:
                continue
            if hook_ids is not None and hook.id not in hook_ids:
                continue  # agent-scoped: only fire referenced hooks
            # Matcher filtering: for tool hooks, match tool name; for others, match context
            if hook.matcher:
                if event in (HOOK_EVENT_PRE_TOOL_USE, HOOK_EVENT_POST_TOOL_USE):
                    if not _tool_matches(hook.matcher, tool_name):
                        continue
                elif context and not fnmatch.fnmatch(context.lower(), hook.matcher.lower()):
                    continue
            matching.append(hook)
        # Side by side, each under its own timeout: a fire takes its slowest hook, not their sum,
        # but for the providers that keep their order (`_keeps_its_order`), and every reader gets
        # the results in the hooks' configured order (`_side_by_side`).
        results = await _side_by_side(
            matching,
            lambda hook: run_script_hook(
                hook,
                context,
                hook_event,
                enforced=enforced and event in BLOCKING_EVENTS,
                cwd=cwd,
            ),
            in_order=lambda hook: _keeps_its_order(hook, event),
        )
        for hook, result in zip(matching, results):
            logger.info(
                "Hook %s (%s): %s in %dms (exit=%d)",
                hook.name,
                event,
                hook.last_status,
                result.duration_ms,
                result.exit_code,
            )
        if not results:
            # Nothing ran, so nothing of a hook changed: no write.
            return results
        hooks_snapshot = [h.to_dict() for h in self._hooks.values()]
        try:
            await asyncio.to_thread(self._save_snapshot, hooks_snapshot)
        except record_files.Unreadable:
            # The hooks ran; only their last status is not recorded, because hooks.json cannot be
            # read now and is never written over (the read said why, once). Never the fire's
            # outcome: a gating hook's verdict stands whether or not its status lands.
            logger.debug("hooks.json cannot be read; the hooks' status is not recorded")
        return results

    async def answer_held(
        self, hook_id: str, park: Any, *, approved: bool
    ) -> ScriptHookResult | None:
        """Your answer to the question a held fire of *hook_id* asked (:func:`_withhold`), its park
        already claimed (`triggers.parks.claim`): Approve runs the hook's action once, now, for the
        event it held (``run_script_hook(answered=park)``); Deny runs nothing and records that you
        declined. The hook's status is written as a fire's is. None when the hook is gone."""
        self._take_in()
        hook = self._hooks.get(hook_id)
        if hook is None:
            return None
        if approved:
            result = await run_script_hook(hook, answered=park)
        else:
            hook.last_status = "declined"
            result = ScriptHookResult(
                hook_id=hook.id,
                hook_name=hook.name,
                event=hook.event,
                error="You declined to run this held fire.",
            )
        snapshot = [h.to_dict() for h in self._hooks.values()]
        try:
            await asyncio.to_thread(self._save_snapshot, snapshot)
        except record_files.Unreadable:
            logger.debug("hooks.json cannot be read; the answered hook's status is not recorded")
        return result

    def _save_snapshot(self, hooks_data: list[dict]) -> None:
        """Thread-safe save using pre-captured hook snapshot, under the file's lock and with
        what another writer put there since kept (``record_files.written``)."""
        record_files.written(self._path, _HOOKS, self._kept, hooks_data, self._write)

    def _write(self, records: list[dict]) -> None:
        atomic_write(self._path, json.dumps({"hooks": records}, indent=2))


def move_held_settings(path: Path) -> bool:
    """Move what an earlier release left in *path* (``hooks.json``) into the credential store:
    each lifecycle trigger's held settings, as a save would keep them (:func:`_hold`). ``True``
    when the file changed. Called at boot after the apps load; one trigger that cannot be moved is
    left as it was, and the next boot tries again."""
    store = ScriptHookStore(path.parent)
    hooks = dict(store._hooks)
    changed = False
    for hook_id, hook in list(hooks.items()):
        moved = ScriptHook.from_dict(hook.to_dict())
        try:
            _hold(moved, hook)
        except Exception:  # noqa: BLE001 - one lifecycle trigger must not hold the others
            logger.warning("could not move a lifecycle trigger's held settings", exc_info=True)
            continue
        if moved.provider_config != hook.provider_config:
            hooks[hook_id] = moved
            changed = True
    if changed:
        store._commit(hooks)
    return changed


# -- Global script hook store accessor --
# Set by dashboard server.py / handlers.py when the store is initialized.
# Allows any module (llm_helpers, subagent) to fire script hooks
# without needing a reference to DashboardState.

_global_script_hook_store: ScriptHookStore | None = None


def set_global_hook_store(store: ScriptHookStore) -> None:
    """Register the global script hook store."""
    global _global_script_hook_store
    _global_script_hook_store = store


def get_global_hook_store() -> ScriptHookStore | None:
    """Get the global script hook store, or None if not initialized."""
    return _global_script_hook_store


async def fire_tool_hooks(
    hook_store: ScriptHookStore | None,
    event_title: str,
    event_tool_input: str | None = None,
    *,
    subagent_id: str = "",
    parent_session_key: str = "",
    agent_role: str = "",
    cwd: str = "",
) -> None:
    """Fire PreToolUse hooks for an EVENT_TOOL_CALL event, in ``cwd``, the working folder of the
    chat or helper making the call (:func:`hook_folder`).

    PostToolUse is NOT fired here because EVENT_TOOL_CALL is a notification
    that the tool is starting - the tool hasn't completed yet. PostToolUse
    should be fired on EVENT_TOOL_RESULT when available.

    Note: For EVENT_TOOL_CALL, hooks are informational only. The tool is
    already running (auto-approved by ACP agent), so hook results cannot
    block execution. Hook scripts can log, audit, or trigger side effects.

    A hook that exits 2 here therefore records ``last_status`` ``advisory``, never
    ``blocked`` — measured on codex and claude-code alike, this seam reported a block while the
    write it "blocked" landed on disk. :meth:`ScriptHookStore.fire` owns that decision, so
    this function stays a thin adapter.

    ``subagent_id``/``parent_session_key``/``agent_role`` attribute the
    fire to the subagent that ran the tool; omitted for top-level tool calls.
    """
    if hook_store is None:
        return
    tool_name = event_title or ""
    if tool_name.startswith("Running: "):
        tool_name = tool_name[9:]
    tool_input = None
    if event_tool_input:
        try:
            tool_input = json.loads(event_tool_input)
        except Exception:
            pass
    try:
        await hook_store.fire(
            HOOK_EVENT_PRE_TOOL_USE,
            tool_name=tool_name,
            tool_input=tool_input,
            subagent_id=subagent_id,
            parent_session_key=parent_session_key,
            agent_role=agent_role,
            cwd=cwd,
        )
    except Exception:
        logger.debug("PreToolUse hook error", exc_info=True)
