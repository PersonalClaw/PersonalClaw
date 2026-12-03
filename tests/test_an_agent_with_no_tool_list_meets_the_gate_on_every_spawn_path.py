"""An agent that never set its tool list still meets the gate its owner chose before a write, on
each path that starts it with nobody in a chat.

An agent profile's tool list starts empty, and empty is every tool: the list is a filter, never a
grant. Every reader of it only narrows what a turn is offered and may call, so an unset list
narrows nothing and grants nothing either. What bounds the call is the gate under the run's own
posture, and this holds that on the two paths that start such an agent unasked, each through its
own entry and the real subagent manager, session manager and runtime factory, with only the model
faked (its first turn calls the platform's own write):

* An A2A client's run. Its start writes no overlay, so its stage has no unattended grant: the
  stage asks the owner before it starts, and once she allows it, its write asks again.
* A loop's worker. An Attended loop's worker asks before the write, and so does one whose creator
  named no Mode. An Unattended loop's worker writes on the standing grant its Mode is, the owner's
  own choice for that loop, and only on it.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest
from test_every_turn_path_holds_an_agent_to_its_tool_list import (  # noqa: F401
    AGENT,
    OUTSIDE,
    world,
)

from personalclaw.config.loader import AgentProfile, AppConfig

pytestmark = pytest.mark.deep


def _never_set() -> None:
    """The agent as a profile that never set its tool list or its approval mode holds it."""
    cfg = AppConfig.load()
    cfg.agents[AGENT] = AgentProfile(provider="native")
    cfg.save()
    profile = AppConfig.load().agents[AGENT]
    assert profile.tools == [] and profile.approval_mode == ""


def _wrote(w) -> bool:
    return (w.workspace / "draft.md").exists()


def _said(w) -> str:
    """What the agent's write call was answered with, "" if it was never answered."""
    answered = [m.results.get("outside", "") for m in w.models if m.offered]
    return answered[0] if answered else ""


class _Asks:
    """An approval surface that records each ask and answers it *allow*."""

    def __init__(self, allow: bool) -> None:
        self.allow = allow
        self.asked: list[Any] = []

    async def __call__(self, event: Any, parent_session_key: str = "") -> bool:
        self.asked.append(event)
        return self.allow


async def _a2a_stage(w, tmp_path) -> Any:
    """Start a run as an A2A client's task does, then dispatch its stage as the engine does for
    that run: the stage declares write access, and runs as the agent."""
    from personalclaw.inbound import a2a
    from personalclaw.workflows import store, supervisor_policy
    from personalclaw.workflows.bindings import BindingContext
    from personalclaw.workflows.engine import dispatch_stage
    from personalclaw.workflows.models import Node, RunStatus, WorkflowRun

    started: dict[str, Any] = {}

    async def start_run(**kwargs: Any) -> dict[str, Any]:
        started.update(kwargs)
        return {"ok": True, "run_id": "run-a2a", "status": "running"}

    async def published(**_kw: Any):
        return [{"id": "notes-check"}], ""

    with (
        patch("personalclaw.workflows.service.start_run", start_run),
        patch.object(a2a, "published_skills", published),
    ):
        request = type("Request", (), {"app": {"state": None}})()
        result, refusal = await a2a._start_task(
            request, {"skillId": "notes-check"}, client_id="client-1"
        )
    assert refusal is None and result is not None and started["started_by"]
    # The start carries no overlay, so nothing grants its stages unattended work.
    overlay = started.get("policy_overrides")
    assert supervisor_policy.unattended_grant(overlay) is False

    store.create(WorkflowRun(id="run-a2a", workflow_name="notes-check", status=RunStatus.RUNNING))
    node = Node.from_dict(
        {
            "kind": "stage",
            "id": "check",
            "config": {"prompt": "Check the notes.", "agent": AGENT, "capability": "mutating"},
        }
    )
    with patch("personalclaw.workflows.leases.config_dir", lambda: tmp_path):
        dispatched = await dispatch_stage(
            node,
            BindingContext(),
            subagents=w.subagents,
            run_id="run-a2a",
            instance_path="root",
            unattended=supervisor_policy.unattended_grant(overlay),
        )
    subagent_id = (dispatched.output or {}).get("subagent_id")
    info = w.subagents.get(subagent_id) if subagent_id else None
    for _ in range(1000):
        if info is None or info.done:
            return info
        await asyncio.sleep(0.01)
    raise AssertionError("the stage's agent never ended")


@pytest.mark.asyncio
async def test_an_a2a_clients_stage_asks_the_owner_before_it_starts(world, tmp_path):  # noqa: F811
    _never_set()
    asks = _Asks(allow=False)
    world.subagents._on_spawn_approval = asks
    info = await _a2a_stage(world, tmp_path)
    assert len(asks.asked) == 1, "the stage started without asking the owner"
    assert info is not None and info.never_ran
    assert not any(m.offered for m in world.models), "the agent ran before the owner allowed it"
    assert not _wrote(world)


@pytest.mark.asyncio
async def test_an_a2a_clients_stage_the_owner_allowed_asks_again_before_its_write(
    world, tmp_path  # noqa: F811
):
    _never_set()
    starts, calls = _Asks(allow=True), _Asks(allow=False)
    world.subagents._on_spawn_approval = starts
    world.subagents._on_tool_approval = calls
    info = await _a2a_stage(world, tmp_path)
    assert len(starts.asked) == 1 and info is not None and not info.never_ran
    assert any(m.offered for m in world.models), "the allowed stage never ran"
    asked_for = [getattr(e, "title", "") for e in calls.asked]
    assert OUTSIDE in asked_for, f"the write was not asked about: {asked_for}"
    assert not _wrote(world), f"the write ran though the owner declined it: {_said(world)}"


async def _loop_worker(w, *, attended: bool | None) -> Any:
    """A loop of the Mode *attended*, started with the agent as its worker, armed as the gateway's
    nudge driver arms it: the worker session and its cycle message. ``None`` is a loop whose
    creator named no Mode."""
    from personalclaw.loop import manager, store
    from personalclaw.loop.loop import Loop

    class _Nudges:
        def __init__(self) -> None:
            self.added: list[dict] = []

        async def add(self, **kwargs: Any) -> Any:
            self.added.append(kwargs)
            return None

        def get_by_session(self, _name: str) -> Any:
            return None

        def list_all(self) -> list:
            return []

    loop = store.create(
        Loop(
            id="",
            name="Notes check",
            kind="goal",
            task="check the notes",
            kind_config={"goal_type": "open_ended"},
            agent=AGENT,
            **({} if attended is None else {"attended": attended}),
        )
    )
    if attended is None:
        assert store.get(loop.id).attended is True
    nudges = _Nudges()
    await manager.start(w.state, nudges, loop.id)
    (armed,) = nudges.added
    worker = w.state._sessions[armed["session_name"]]
    assert worker.agent == AGENT
    worker.append("nudge", armed["message"], "msg msg-nudge")
    return worker, armed["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [True, None], ids=["attended", "never-set"])
async def test_an_attended_loops_worker_asks_before_its_write(world, mode):  # noqa: F811
    """An Attended loop's worker asks, and so does one whose Mode was never set: a loop falls into
    asking, never into a standing grant."""
    from personalclaw.approval_answer import YOU
    from personalclaw.dashboard.chat_runner import run_chat

    _never_set()
    worker, message = await _loop_worker(world, attended=mode)
    turn = asyncio.ensure_future(run_chat(world.state, worker, message))
    try:
        for _ in range(1000):
            if worker._approval_futures:
                break
            await asyncio.sleep(0.01)
        assert worker._approval_futures, f"the write never asked: {_said(world)}"
        assert not _wrote(world), "the write ran before anyone answered it"
        for request_id in list(worker._approval_futures):
            world.state.decide_session_approval(worker, request_id, "rejected", by=YOU)
        await asyncio.wait_for(turn, timeout=30)
    finally:
        if not turn.done():
            turn.cancel()
    assert not _wrote(world), "the write ran though it was declined"


@pytest.mark.asyncio
async def test_an_unattended_loops_worker_writes_only_on_its_loops_grant(world):  # noqa: F811
    from personalclaw.dashboard.chat_runner import run_chat
    from personalclaw.loop import posture

    _never_set()
    worker, message = await _loop_worker(world, attended=False)
    # The grant is the loop's Mode, the owner's choice for this loop, and nothing else.
    assert posture.runs_on_its_loops_grant(worker)
    await run_chat(world.state, worker, message)
    assert _wrote(world), f"the Unattended loop's grant did not run its write: {_said(world)}"
