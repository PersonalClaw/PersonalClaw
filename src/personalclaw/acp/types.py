"""ACP (Agent Client Protocol) types — vendor-neutral JSON-RPC primitives.

Holds the protocol-level method names, event kinds, permission outcomes,
and stop reasons used by ACP-compliant agents. The module contains no
agent-specific defaults — no binary lookups, env probes, or hardcoded paths.

Method names fall into two strata:

* **Core ACP** — ``initialize``, ``session/new``, ``session/prompt``,
  ``session/cancel``, ``session/load``, ``session/set_model``,
  ``session/set_mode``, ``session/request_permission``,
  ``session/update``. These are what every ACP-compliant agent speaks.

* **Vendor extensions** (``_vendor.dev/*``) — slash-command execution,
  metadata notifications, compaction/clear status, agent-switch
  notifications. These are properly-namespaced JSON-RPC extensions
  that ACP-compliant agents may opt in to. The client treats them as
  optional: extension notifications from agents that don't speak them
  simply never arrive. Extension *requests* are NOT graceful, though —
  an agent that doesn't implement one answers JSON-RPC ``-32601`` on the
  turn's terminal frame, which fails the whole turn. So every
  extension request is gated on a declared capability (``CAP_*`` below)
  and the caller degrades to a core-ACP path instead. Keeping them here
  lets the same client code drive both vendor-neutral agents and
  vendor-extended ones.
"""

from dataclasses import dataclass, field
from typing import Any

# ── ACP Event Kinds ──
# The canonical home for these constants is ``llm/events.py`` (the neutral event
# layer). They are duplicated here as plain string literals — NOT imported —
# because ``acp`` is a lower layer than ``llm`` and importing upward creates a
# circular import (llm/__init__ eagerly loads acp_agent → acp.client → acp.types).
# ``llm/events.py`` and this module must agree on the values; a unit test pins
# the equality (test_event_constants_parity).
EVENT_TEXT_CHUNK = "text_chunk"
EVENT_THINKING_CHUNK = "thinking_chunk"
EVENT_TOOL_CALL = "tool_call"
EVENT_TOOL_CALL_UPDATE = "tool_call_update"
EVENT_TOOL_RESULT = "tool_result"
EVENT_PERMISSION_REQUEST = "permission_request"
EVENT_COMPLETE = "complete"
EVENT_COMPACTION_STATUS = "compaction_status"
EVENT_CLEAR_STATUS = "clear_status"
EVENT_AGENT_SWITCHED = "agent_switched"
EVENT_CARRIED_ON = "carried_on"
EVENT_STEER = "steer"

# ── ACP Protocol Methods ──

METHOD_INITIALIZE = "initialize"
METHOD_SESSION_NEW = "session/new"
METHOD_SET_MODEL = "session/set_model"
METHOD_SET_MODE = "session/set_mode"
METHOD_PROMPT = "session/prompt"
METHOD_CANCEL = "session/cancel"
METHOD_REQUEST_PERMISSION = "session/request_permission"
#: An agent asking the user a question mid-turn, over a form (``acp/elicitation.py``).
METHOD_ELICITATION_CREATE = "elicitation/create"
METHOD_SESSION_UPDATE = "session/update"
METHOD_METADATA = "_vendor.dev/metadata"
METHOD_COMMANDS_EXECUTE = "_vendor.dev/commands/execute"
METHOD_SESSION_LOAD = "session/load"
METHOD_COMPACTION_STATUS = "_vendor.dev/compaction/status"
METHOD_CLEAR_STATUS = "_vendor.dev/clear/status"
METHOD_AGENT_SWITCHED = "_vendor.dev/agent/switched"

# ── Agent capability keys (``initialize`` → ``agentCapabilities``) ──
#
# ``CAP_COMMANDS`` gates :data:`METHOD_COMMANDS_EXECUTE`. It is an ALLOWLIST: absent means
# "do not send", never "try and see". That direction is measured, not assumed — the
# claude-code adapter 0.60.0 advertises exactly
# ``_meta, auth, loadSession, mcpCapabilities, promptCapabilities, providers,
# sessionCapabilities`` and answers ``commands/execute`` with JSON-RPC ``-32601``, which
# ends the whole turn. The module docstring above used to
# claim such requests "fail gracefully"; they do not, so the client refuses to send one
# an agent never claimed to understand and the caller substitutes a plain prompt.
CAP_COMMANDS = "_vendor.dev/commands"
CAP_LOAD_SESSION = "loadSession"

# ── ACP Session Update Types ──

UPDATE_AGENT_MESSAGE_CHUNK = "agent_message_chunk"
UPDATE_TOOL_CALL = "tool_call"
# Agents stream a tool call as an initial ``tool_call`` (often empty rawInput +
# status=pending) followed by one or more ``tool_call_update`` frames that fill in
# the resolved rawInput and, on completion, the result content/rawOutput.
UPDATE_TOOL_CALL_UPDATE = "tool_call_update"
# ACP's own report of the context in use: ``used`` tokens of a window of ``size``. Some agent CLIs
# report their context only this way, others only through the vendor metadata frame
# (``contextUsagePercentage``), and the chat's context ring reads either.
UPDATE_USAGE = "usage_update"

# ── ACP Permission Outcomes ──

OUTCOME_SELECTED = "selected"
OUTCOME_CANCELLED = "cancelled"
OPTION_ALLOW_ONCE = "allow_once"
OPTION_ALLOW_ALWAYS = "allow_always"

# ── Stop Reasons ──

STOP_REASON_CANCELLED = "cancelled"
STOP_REASON_END_TURN = "end_turn"
# The user pressed stop. A member of the cancelled FAMILY — every consumer
# that treats a turn as "not an error, not a completion" must accept it — but a
# distinct VALUE, because "you stopped this" and "we gave up on this" (a circuit
# breaker, a watchdog, a shutdown → STOP_REASON_CANCELLED) are different facts about a
# turn. One vocabulary, one membership test below; no consumer re-derives the set.
STOP_REASON_STOPPED_BY_USER = "stopped_by_user"

# Every stop reason that means "the turn was cut short deliberately". Neither an error
# nor a normal completion, so a consumer must not warn on it, retry it, or count it as
# an empty answer.
CANCELLED_STOP_REASONS = (STOP_REASON_CANCELLED, STOP_REASON_STOPPED_BY_USER)


def is_cancelled_stop(reason: str | None) -> bool:
    """True when *reason* belongs to the cancelled family (see above)."""
    return reason in CANCELLED_STOP_REASONS


# ── Approval Modes ──

APPROVAL_AUTO = "auto"
APPROVAL_INTERACTIVE = "interactive"


@dataclass
class JsonRpcRequest:
    """Outbound JSON-RPC 2.0 request."""

    method: str
    params: dict[str, Any]
    id: int
    jsonrpc: str = "2.0"

    def to_dict(self) -> dict[str, Any]:
        return {
            "jsonrpc": self.jsonrpc,
            "id": self.id,
            "method": self.method,
            "params": self.params,
        }


@dataclass
class JsonRpcMessage:
    """Inbound JSON-RPC 2.0 message (response or notification)."""

    id: Any = None
    method: str | None = None
    result: Any = None
    error: Any = None
    params: Any = None

    def is_response_for(self, req_id: int) -> bool:
        return self.id == req_id

    def is_method(self, name: str) -> bool:
        return self.method == name


@dataclass
class AcpEvent:
    """Structured event from an ACP agent stream."""

    kind: str  # text_chunk, tool_call, permission_request, complete
    text: str = ""
    tool_call_id: str = ""
    title: str = ""
    tool_kind: str = ""
    tool_purpose: str = ""
    #: Context-window usage the BACKEND reported, or ``None`` when it reported
    #: nothing. Never a stand-in zero: a fabricated 0% is worse than an absent
    #: chip, because the UI then states a number the backend never supplied.
    context_usage_pct: float | None = None
    stop_reason: str = ""
    request_id: str | int = ""
    options: list[dict[str, str]] = field(default_factory=list)
    tool_input: str = ""
    #: The SAME input as :attr:`tool_input`, kept structured.
    #: ``translate.py`` receives a real ``rawInput`` object and used to
    #: ``json.dumps`` it away, so ``chat_runner``'s schema-driven field renderer
    #: (``_redact_tool_input_obj``) saw a ``str``, returned ``None``, and every ACP
    #: tool card fell back to the flat string preview no matter how well the CLI
    #: described its call. ``None`` when the frame carried no object — an ACP frame
    #: with a bare string ``rawInput`` must NOT be dressed up as a one-key dict.
    tool_input_obj: dict[str, Any] | None = None
    #: A file edit the frame DECLARED, as ``{"path", "before", "after"}``.
    #: The native file-change chip is driven off a name
    #: set (``file_change_preview.WRITE_FILE_TOOLS``) plus a disk read plus arg-shape
    #: knowledge, none of which transfers to a CLI whose edit tool is named and shaped
    #: however it likes.
    #: An ACP ``diff`` content block (or a ``strReplace``-style ``rawInput``) already
    #: states old text, new text and path outright, so the chip needs no inference and
    #: no filesystem access. ``None`` when the frame declared no edit — an absent chip
    #: must never be manufactured from a tool NAME that merely sounds like a write. On a
    #: permission request, the edit the call declared, which its approval shows; no chip.
    file_change: dict[str, str] | None = None
    tool_output: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    num_turns: int = 0
    duration_ms: int = 0
    # Turn telemetry mirror of AgentEvent (events.py) — kept field-identical so
    # LLMEvent can point at either. Populated on the terminal complete event.
    event_count: int = 0
    tool_call_count: int = 0
    # Mirror of AgentEvent.tool_meta (typed tool I/O metadata). ACP backends leave
    # it empty; kept field-identical so LLMEvent can point at either.
    tool_meta: dict[str, Any] = field(default_factory=dict)
    #: On a permission request, the files the call names (``translate.named_files``): its
    #: ``locations`` and its ``diff`` paths, from the request and the call's earlier frames.
    named_files: tuple[str, ...] = ()


@dataclass
class AcpPromptStats:
    """Stats from the last ACP prompt."""

    event_count: int = 0
    text_chunks: int = 0
    tool_calls: list[tuple[str, str]] = field(default_factory=list)
    #: ``None`` until a metadata frame actually carries ``contextUsagePercentage``.
    #: An adapter that never sends one leaves this unknown for the whole session;
    #: 0.0 means a MEASURED empty context, which is a different answer.
    context_pct: float | None = None
