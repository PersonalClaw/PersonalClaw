"""An unattended run whose model fails before it replies is answered by the next model of its
chain, and the switch is said where that run is read.

A chat turn already moves down its chain and says so. An unattended runtime was built with no
fallback at all, because nobody reads a live line there and a substitute is always said: the same
failure ended a workflow step, an automation's run or a loop's cycle even with other models set up
for that use. Now every native runtime knows where a turn may go, and a turn moves there only when
its caller says the substitute where the run is read:

* a workflow stage's helper, on its step row (``model_substituted``);
* an automation's agent, on its run in the automation's history;
* a loop's worker, on the loop's activity (the chat runner's live line, which the loop's page
  shows) and on the reply in its transcript.

Any other caller keeps today's failure, and nothing raises a notification for a switch. Every
model here is scripted behind the real registry, the real builder and the real native loop.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import personalclaw.agents.native.runtime as runtime_mod
from personalclaw.agents.native.failover import ModelFailover
from personalclaw.agents.native.runtime import NativeAgentRuntime
from personalclaw.agents.provider import AgentRuntimeDefinition
from personalclaw.config import AppConfig
from personalclaw.hooks import HookManager
from personalclaw.llm.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from personalclaw.llm.capabilities import Capability, ProviderCapability
from personalclaw.llm.events import EVENT_MODEL_SUBSTITUTION
from personalclaw.llm.registry import ProviderEntry, ProviderRegistry
from personalclaw.session import SessionManager
from personalclaw.subagent import SubagentInfo, SubagentManager
from personalclaw.subagent_persistence import create_agent_folder

pytestmark = pytest.mark.deep


DOWN, DOWN_REF = "down-oai", "down-oai:down-1"
UP, UP_REF = "up-oai", "up-oai:up-1"
OVERLOADED = "Error code: 529 - {'type': 'error', 'error': {'type': 'overloaded_error'}}"
OVERLOADED_CLAUSE = "the model provider is rate-limiting or overloaded right now"
SAID = f"Ran on {UP_REF} instead of {DOWN_REF}: it failed before it replied ({OVERLOADED_CLAUSE})."


class _Scripted:
    """A provider for one entry: answers with who it is, or fails as told to."""

    supports_tools = True

    def __init__(self, entry: str, model: str, calls: list[str], fails: bool) -> None:
        self.entry, self.model, self.calls, self.fails = entry, model, calls, fails
        self._model = model
        self.served_ref = f"{entry}:{model}"

    async def start(self) -> None:
        return None

    async def shutdown(self) -> None:
        return None

    async def complete(self, messages: list[dict], **kw: Any):
        self.calls.append(self.entry)
        if self.fails:
            raise RuntimeError(OVERLOADED)
        yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=f"answered by {self.served_ref}")
        yield LLMEvent(kind=EVENT_COMPLETE, input_tokens=3, output_tokens=2)

    async def cancel(self, *, wait_ack_timeout: float = 0.0) -> str:
        return "acked"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(runtime_mod, "_INFERENCE_RETRY_BACKOFF_SECS", 0.0)


# ── the builder arms an unattended runtime; its caller decides ──────────────────────────────────


@pytest.fixture
def calls(monkeypatch) -> list[str]:
    seen: list[str] = []
    registry = ProviderRegistry()

    def _factory(*, entry: ProviderEntry, session_key: str | None = None, **kwargs: Any):
        model = str(kwargs.get("model") or entry.model)
        return _Scripted(entry.name, model, seen, fails=entry.name == DOWN)

    registry.register_type(
        ProviderCapability(
            type="scripted",
            capabilities=frozenset({Capability.CHAT}),
            supports_streaming=True,
            supports_tools=False,
            supports_embeddings=False,
            supports_vision=False,
            max_context_tokens=8192,
        ),
        _factory,
    )
    registry.register_entry(ProviderEntry(name=DOWN, type="scripted", model="down-1"))
    registry.register_entry(ProviderEntry(name=UP, type="scripted", model="up-1"))
    monkeypatch.setattr("personalclaw.llm.registry.get_default_registry", lambda: registry)
    monkeypatch.setattr(
        "personalclaw.providers.use_cases.load_active_models",
        lambda: {"chat": [DOWN_REF, UP_REF]},
    )
    return seen


async def _unattended_runtime():
    from personalclaw.providers import provider_bridge

    rt = provider_bridge._build_native_runtime(
        use_case="chat",
        session_key="cron:nightly-digest",
        agent=None,
        model_override=None,
        cwd=None,
        unattended=True,
    )
    await rt.start()
    rt.set_approval_policy("auto")
    return rt


@pytest.mark.asyncio
async def test_an_unattended_runtime_knows_where_a_turn_may_go(calls):
    """🔴 Red on the parent: the builder left an unattended runtime with no fallback at all."""
    rt = await _unattended_runtime()
    assert rt.failover is not None
    assert rt.failover.requested == DOWN_REF
    assert rt.failover.candidates == (UP_REF,)


@pytest.mark.asyncio
async def test_an_unattended_turn_its_caller_says_is_answered_by_the_next_model(calls):
    rt = await _unattended_runtime()
    rt.announce_failover()

    events = [ev async for ev in rt.stream("Summarise the night.") if ev.kind != "retrying"]

    assert [ev.kind for ev in events] == [
        EVENT_MODEL_SUBSTITUTION,
        EVENT_TEXT_CHUNK,
        EVENT_COMPLETE,
    ]
    assert events[0].text == SAID
    assert events[1].text == f"answered by {UP_REF}"
    assert calls == [DOWN, DOWN, UP]


@pytest.mark.asyncio
async def test_an_unattended_caller_that_records_nothing_still_gets_the_failure(calls):
    rt = await _unattended_runtime()
    with pytest.raises(RuntimeError):
        [ev async for ev in rt.stream("Summarise the night.")]
    assert UP not in calls


# ── the chat runner: a loop's turn says it on the loop's activity; another unattended one not ──


@pytest.mark.parametrize(
    ("app", "unattended", "says"),
    [
        ("", False, True),  # a chat someone reads
        ("loop", True, True),  # a loop's worker: the loop's activity and its reply say it
        ("loops", True, True),
        ("", True, False),  # a scheduled turn: nothing that reads it says a substitute yet
        ("some-app", True, False),
    ],
)
def test_which_chat_runner_turns_may_fall_back(app, unattended, says):
    from personalclaw.dashboard.chat_runner import says_its_substitute

    assert says_its_substitute(SimpleNamespace(_app=app), unattended=unattended) is says


@pytest.mark.parametrize(
    ("app", "unattended", "asks"),
    [("", False, 1), ("loop", True, 1), ("", True, 0), ("some-app", True, 0)],
)
@pytest.mark.asyncio
async def test_a_chat_runner_turn_asks_for_the_fallback_only_where_it_says_it(
    tmp_path, monkeypatch, app, unattended, asks
):
    """The turn's send asks its runtime for the fallback by the same answer: a scheduled turn
    that is not a loop's never asks, so its model's failure stays its failure. Driven through the
    chat runner's real turn (`run_chat`), on a native runtime whose ask is counted."""
    from reply_style_shared import Conversation

    asked: list[int] = []
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr(
        "personalclaw.embedding_providers.registry.get_active_embed_fn", lambda: None
    )
    monkeypatch.setattr(NativeAgentRuntime, "announce_failover", lambda _self: asked.append(1))
    chat = await Conversation(tmp_path).start()
    chat.session._app = app
    chat.session._unattended = unattended
    await chat.send("Summarise the night.")
    assert len(chat.model.requests) == 1, "the turn never reached its model"
    assert len(asked) == asks, f"the turn asked for the fallback {len(asked)} times"


# ── a helper: a workflow stage's and an automation's fall back and say it; a chat's not yet ────


@pytest.fixture
def agent_root(tmp_path, monkeypatch):
    monkeypatch.setattr("personalclaw.subagent_persistence._subagents_dir", lambda: tmp_path)
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    return tmp_path


def _manager(seen: list[str]) -> SubagentManager:
    def factory(_key: Any = None, **kw: Any) -> NativeAgentRuntime:
        runtime = NativeAgentRuntime(
            definition=AgentRuntimeDefinition(name="reviewer", provider="native", model="down-1"),
            model_provider=_Scripted(DOWN, "down-1", seen, fails=True),
            tool_providers=[],
            unattended=bool(kw.get("unattended")),
        )

        async def takes_images(_ref: str) -> bool:
            return False

        runtime.failover = ModelFailover(
            requested=DOWN_REF,
            who="",
            candidates=(UP_REF,),
            build=lambda _ref: (_Scripted(UP, "up-1", seen, fails=False), "up-1"),
            describe=lambda _exc: OVERLOADED_CLAUSE,
            takes_images=takes_images,
            admits=lambda _ref: True,
        )
        return runtime

    ctx = MagicMock()
    ctx.build_message = MagicMock(return_value=("built_message", None))
    ctx.hooks = HookManager()
    return SubagentManager(
        sessions=SessionManager(AppConfig(), provider_factory=factory),
        ctx_builder=ctx,
        is_yolo=lambda: True,
    )


def _started(agent_id: str, **started_by: str) -> SubagentInfo:
    info = SubagentInfo(id=agent_id, task="review the diff", parent_session_key="", **started_by)
    create_agent_folder(info.id, task=info.task)
    return info


async def _run(info: SubagentInfo, seen: list[str]) -> None:
    with patch("personalclaw.subagent.Stats"):
        await asyncio.wait_for(_manager(seen)._run_inner(info, f"subagent:{info.id}"), timeout=20)


async def _helper(agent_id: str, **started_by: str) -> tuple[SubagentInfo, list[str]]:
    seen: list[str] = []
    info = _started(agent_id, **started_by)
    await _run(info, seen)
    return info, seen


@pytest.mark.asyncio
async def test_a_workflow_stages_helper_falls_back_and_its_step_row_says_so(agent_root):
    """🔴 Red on the parent: the stage's helper died with its model's error."""
    from personalclaw.workflows.step_usage import subagent_usage

    info, seen = await _helper("sa-stage", workflow_run="wr-1")

    assert seen == [DOWN, DOWN, UP]
    assert info.result == f"answered by {UP_REF}", info.error
    assert info.model_substituted == [SAID]
    assert subagent_usage(info).fields()["model_substituted"] == [SAID]


@pytest.mark.asyncio
async def test_an_automations_agent_falls_back_and_its_run_says_so(agent_root):
    from personalclaw.triggers.settle import _what_its_trace_says

    info, seen = await _helper("sa-fire", trigger_id="trg-nightly")

    assert seen == [DOWN, DOWN, UP]
    assert info.model_substituted == [SAID]
    trace = _what_its_trace_says(info, "success", "Reviewed the diff.")
    assert trace == f"{SAID}\n\nReviewed the diff."


@pytest.mark.asyncio
async def test_a_helper_whose_caller_says_nothing_keeps_the_failure(agent_root):
    """A chat's helper: its model's error ends the run (``_run`` settles it as the failure)."""
    seen: list[str] = []
    info = _started("sa-chat")

    with pytest.raises(RuntimeError, match="529"):
        await _run(info, seen)

    assert DOWN in seen and UP not in seen
    assert info.model_substituted == []


def test_a_run_with_no_switch_keeps_its_row_as_it_was():
    from personalclaw.triggers.settle import _what_its_trace_says
    from personalclaw.workflows.step_usage import subagent_usage

    quiet = SimpleNamespace(model_substituted=[], result="", served_ref="up-oai:up-1")
    assert "model_substituted" not in subagent_usage(quiet).fields()
    assert _what_its_trace_says(quiet, "success", "Reviewed the diff.") == ""


def test_a_failed_automation_run_says_its_substitute_ahead_of_its_failure():
    """A run whose substitute also failed says the switch first, then what failed and what it
    had written: the failure's trace never drops the substitute."""
    from personalclaw.schedule_history import failure_trace
    from personalclaw.triggers.settle import _what_its_trace_says

    info = SimpleNamespace(model_substituted=[SAID], result="Read 3 of 5 files.")
    said = "The automation's agent stopped: the model provider timed out."

    trace = _what_its_trace_says(info, "failure", said)

    assert trace.startswith(SAID)
    assert trace == f"{SAID}\n\n{failure_trace(said, printed=info.result)}"
    assert said in trace and "Read 3 of 5 files." in trace
