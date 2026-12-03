"""One chat turn's record: what ``chat_runner.run_chat`` keeps while its phases run (#4016).

``run_chat`` runs a turn as phases over one ``TurnRecord``: it prepares the prompt, the runtime and
the posture (`turn_prepare`), streams the runtime's events (`turn_stream`), settles the outcome
and the calls left open (`turn_settle`), says how the turn ended (`turn_say`), and saves it and
drains the chat's queue (`turn_persist`). What one phase learns and a later one reads lives here,
under the name the turn has always used for it; what a phase needs only while it runs stays its
own local.

A phase says what comes next (``Next``): on to the next step, or the turn returns, or the event
loop goes to its next event or ends. Nothing a person sees changes with the split: every frame,
row and log line is the runner's as before (`tests/test_chat_runner_phases.py`).
"""

from __future__ import annotations

import enum
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from personalclaw.context_engine import AssembledContext
    from personalclaw.context_headroom import Window
    from personalclaw.dashboard.state import DashboardState, _ChatSession
    from personalclaw.guardrails.loop_breaker import LoopBreaker
    from personalclaw.llm.events import AgentEvent


class Next(enum.Enum):
    """What a phase, or a step of one, says comes next."""

    #: On to what follows it.
    NEXT = "next"
    #: The turn ends here (``run_chat`` returns, its ``finally`` still runs).
    RETURN = "return"
    #: The event loop takes its next event.
    CONTINUE = "continue"
    #: The event loop ends.
    BREAK = "break"


@dataclass(eq=False, repr=False)
class TurnRecord:
    """What one chat turn keeps across its phases. Each field is the local ``run_chat`` kept it
    in before the split, under its name and with the type it had: the arguments it was called
    with first, then what the turn learns as it runs, in the order the turn first binds it.

    A field the turn has not set yet is not there, so reading it fails as reading an unbound
    local did. Some hold what one event's handler and its steps share (a permission request's
    gates, a call result's parts): set by the handler on each event, before its steps read it.
    """

    state: DashboardState
    session: _ChatSession
    message: str
    _prompt_depth: int = 0
    regenerate_hint: str = ""
    arrived_from_channel: bool = False
    asked_for_by: Mapping[str, str] | None = None
    _retry: bool = False
    resume: Mapping[str, Any] | None = None
    resume_allowed: bool = False
    resume_why: str = ""
    steered: Sequence[str] = ()
    _carrying_on: bool = field(init=False)
    _ran_in: Any = field(init=False)
    _in_flight_text: str = field(init=False)
    _turn_row: dict[str, Any] | None = field(init=False)
    _asked_by_person: Any = field(init=False)
    _attempt_from: int = field(init=False)
    _taken_once: list[Callable[[], None]] = field(init=False)
    _RESENDS: int = field(init=False)
    _turn_agent: str = field(init=False)
    _agent_hook_ids: Callable[..., list[str]] = field(init=False)
    _show_hook_results: Callable[..., None] = field(init=False)
    session_key: str = field(init=False)
    _raw: str = field(init=False)
    assistant_text: str = field(init=False)
    _turn_wrote_text: bool = field(init=False)
    _steer_rows: list[dict[str, Any]] = field(init=False)
    in_tool_group: bool = field(init=False)
    _pending_tools: dict[str, str] = field(init=False)
    _call_risk: dict[str, str] = field(init=False)
    _call_inputs: dict[str, tuple[str, Any]] = field(init=False)
    _gated_tool_calls: set[str] = field(init=False)
    _calls_made: set[str] = field(init=False)
    _calls_refused: set[str] = field(init=False)
    _ungated_candidates: dict[str, tuple[str, str, str, str]] = field(init=False)
    _acp_breaker: LoopBreaker = field(init=False)
    _acp_tool_keys: dict[str, str] = field(init=False)
    _acp_tool_reads: dict[str, bool] = field(init=False)
    _acp_breaker_aborted: bool = field(init=False)
    needs_session_reset: bool = field(init=False)
    saw_compaction: bool = field(init=False)
    first_word: str = field(init=False)
    is_slash: bool = field(init=False)
    _acquired: bool = field(init=False)
    _substitution_note: str = field(init=False)
    _turn_pixels: list[tuple[str, str]] = field(init=False)
    _mirror_stream_ts: str = field(init=False)
    _mirror_chan: str | None = field(init=False)
    _mirror_lines: dict[str, tuple[str, str]] = field(init=False)
    _ended_unshown: dict[str, str] = field(init=False)
    _mirror_thread: str | None = field(init=False)
    _mirror_task_counter: int = field(init=False)
    _mirror_delivery: Any = field(init=False)
    client: Any = field(init=False)
    _end_mirror_line: Callable[..., Awaitable[None]] = field(init=False)
    _turn_tool_call_count: int = field(init=False)
    _stop_reason: str = field(init=False)
    _output_cap: int = field(init=False)
    _runtime_stop_note: str = field(init=False)
    _turn_cancelled: bool = field(init=False)
    _answered: bool = field(init=False)
    _deny_note: str = field(init=False)
    _you_denied: bool = field(init=False)
    _deny_ending: str = field(init=False)
    _app_chat: str = field(init=False)
    _turn_events: AsyncIterator[Any] | None = field(init=False)
    _sent_a_message: bool = field(init=False)
    provider_agent: str | None = field(init=False)
    memory_store: str | None = field(init=False)
    agent_system_prompt: str = field(init=False)
    agent_voice: str = field(init=False)
    provider_kind: str = field(init=False)
    acp_mode: str = field(init=False)
    agent_approval_mode: str = field(init=False)
    global_approval_mode: str = field(init=False)
    _tm_framing: str = field(init=False)
    _unattended_turn: bool = field(init=False)
    _self_approving: bool = field(init=False)
    is_new: Any = field(init=False)
    resumed: Any = field(init=False)
    _compacts_nothing: Any = field(init=False)
    is_command: bool = field(init=False)
    _without_tools: str = field(init=False)
    agent_label: str = field(init=False)
    model_label: str = field(init=False)
    _prov_model: Any = field(init=False)
    _runtime_label: Any = field(init=False)
    _prior_transcript: list[dict[Any, Any]] = field(init=False)
    _fresh: Any = field(init=False)
    _restoring_history: bool = field(init=False)
    _window: Window | None = field(init=False)
    _assembled: AssembledContext | None = field(init=False)
    _context_fed: dict[str, str] = field(init=False)
    full_message: str = field(init=False)
    compressed: str | None = field(init=False)
    _force_skill_ids: list[str] = field(init=False)
    _force_workflow_ids: list[str] = field(init=False)
    _fire: Callable[..., Awaitable[list[str]]] = field(init=False)
    slash_substituted: bool = field(init=False)
    event_stream: AsyncIterator[AgentEvent] = field(init=False)
    _turn_event_count: int = field(init=False)
    _turn_input_tokens: int = field(init=False)
    _turn_steps: int = field(init=False)
    _turn_output_tokens: int = field(init=False)
    _turn_cache_read_tokens: int = field(init=False)
    _turn_cache_creation_tokens: int = field(init=False)
    _turn_model: str = field(init=False)
    _turn_provider: str = field(init=False)
    _turn_chosen: str = field(init=False)
    _turn_cost_usd: float = field(init=False)
    _turn_priced: bool = field(init=False)
    _turn_started_at: float = field(init=False)
    _turn_reported_duration_ms: int = field(init=False)
    _acp_cli: str = field(init=False)
    m: dict[str, Any] = field(init=False)
    _title: str = field(init=False)
    _purpose: str = field(init=False)
    _meta: Any = field(init=False)
    _out: Any = field(init=False)
    _tmeta: Any = field(init=False)
    _tool_ok: Any = field(init=False)
    _tool_name: str = field(init=False)
    _risk_of_call: str = field(init=False)
    _called_as: tuple[str, Any] | None = field(init=False)
    _offered: dict[str, list[dict[str, str]]] = field(init=False)
    _task_mode: Any = field(init=False)
    _refuse_call: Callable[..., Awaitable[None]] = field(init=False)
    _call_folder: str = field(init=False)
    #: The grants tried on the way to an ask, each with its level (``turn_permission._stands``).
    _tried: list[tuple[str, str]] = field(init=False)
    tool_result: Any = field(init=False)
    _let_through: Callable[..., Awaitable[None]] = field(init=False)
    effective_risk: str = field(init=False)
    refused_as: Any = field(init=False)
    _declined: dict[str, Any] = field(init=False)
    _answer: dict[str, str] = field(init=False)
    perm_meta: dict[str, Any] = field(init=False)
    _asked_by: dict[str, str] = field(init=False)
    outcome: str = field(init=False)
    timed_out: bool = field(init=False)
    #: The seconds YOLO's shorter wait allowed an ask that lapsed on it, else 0.
    yolo_wait: float = field(init=False, default=0.0)
    _why: Any = field(init=False)
    _steps_made: Callable[..., int] = field(init=False)
    _send_again: Callable[..., None] = field(init=False)
    _say_resent: Callable[..., None] = field(init=False)
    _unanswered: str = field(init=False)
    pct: Any = field(init=False)
    _turn_line: str = field(init=False)
    _turn_telemetry: dict[str, Any] | None = field(init=False)
    _err_text: str = field(init=False)
    _turn_outcome: str = field(init=False)
    _this_attempt: Callable[..., tuple[dict[str, Any], list[dict[str, Any]]]] = field(init=False)
