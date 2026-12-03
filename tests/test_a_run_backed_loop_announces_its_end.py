"""A run started as a loop tells the user it ended — complete, failed, or stopped for a decision.

Measured 2026-09-25 on a live drive: one unattended General loop completed, one was cancelled and
one stopped at its cycle ceiling with "This run stopped and needs a decision", and there was not one
notification or inbox row for any of them. A loops-table loop has always announced the same moments
(`loop/watchdog.py:_NOTIFY_EVENTS`); a General loop is a workflow run, and the workflow
engine only ever raised a row for a GATE.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import live_runs
import pytest

from personalclaw import notification_kinds
from personalclaw.workflows import attention, store
from personalclaw.workflows.bundled_defs import read_template
from personalclaw.workflows.controller import EngineServices, RunController
from personalclaw.workflows.models import RunStatus, WorkflowRun
from personalclaw.workflows.resilience import escalation_artifact

pytestmark = pytest.mark.quick


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr("personalclaw.workflows.store.config_dir", lambda: home)
    monkeypatch.setattr("personalclaw.workflows.leases.config_dir", lambda: home)
    return home


class _State:
    def __init__(self) -> None:
        self.notes: list[tuple[str, str, str, dict]] = []

    def notify(self, kind: str, title: str, body: str, *, meta: dict | None = None) -> None:
        self.notes.append((kind, title, body, meta or {}))


@pytest.fixture
def raised(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def _emit(state: Any, **kw: Any) -> str:
        calls.append(kw)
        return "item-1"

    monkeypatch.setattr("personalclaw.inbox.emit_attention_item", _emit)
    return calls


def _run(status: RunStatus, **over: Any) -> WorkflowRun:
    base: dict[str, Any] = dict(
        id="r1",
        workflow_name="general-project",
        status=status,
        loop_kind="general",
        title="Autumn haiku",
    )
    base.update(over)
    return WorkflowRun(**base)


def test_a_completed_loop_says_so(raised: list) -> None:
    state = _State()
    attention.announce_run_end(state, _run(RunStatus.COMPLETE), RunStatus.COMPLETE)
    assert state.notes == [
        (
            notification_kinds.LOOP_COMPLETE,
            "Loop complete",
            "Autumn haiku",
            {"loop_id": "r1", "loop_kind": "general", "run_id": "r1"},
        )
    ]
    assert raised == []


def test_a_failed_loop_says_why() -> None:
    state = _State()
    run = _run(RunStatus.FAILED, error_message="engine error: the provider is down")
    attention.announce_run_end(state, run, RunStatus.FAILED)
    [(kind, title, body, _meta)] = state.notes
    assert (kind, title) == (notification_kinds.LOOP_FAILED, "Loop failed")
    assert "the provider is down" in body


def test_a_loop_that_stopped_at_its_budget_raises_a_standing_row(raised: list) -> None:
    """The row says the loop stopped, and why. It used to say "Loop needs a decision" over a row
    nothing can answer (a stopped run is retried or forked from its page)."""
    state = _State()
    run = _run(
        RunStatus.ESCALATED,
        attention=escalation_artifact(
            "project",
            reason="max_iterations",
            cause="budget",
            detail="It used its budget of 6 cycles before its exit condition was met.",
            remedy="For more cycles, fork it.",
        ),
    )
    assert attention.announce_run_end(state, run, RunStatus.ESCALATED) == "item-1"
    [call] = raised
    assert call["title"] == "Loop stopped at its budget"
    assert "It used its budget of 6 cycles" in call["body"]
    assert call["body"].endswith("For more cycles, fork it."), call["body"]
    # `loop` is what every loop surface deep-links by; `workflow` is what a delete resolves by;
    # the ending is how the waiting list knows an escalated run.
    assert call["refs"] == {
        "loop": "r1",
        "loop_kind": "general",
        "workflow": "r1",
        "ending": "escalated",
    }
    assert call["dedup_key"] == "loop-run:r1:escalated"


def test_a_loop_that_stopped_for_another_reason_says_it_stopped_before_it_finished(
    raised: list,
) -> None:
    run = _run(
        RunStatus.ESCALATED,
        attention=escalation_artifact(
            "project", reason="iterations_failed", cause="step", remedy="", detail="It broke."
        ),
    )
    attention.announce_run_end(_State(), run, RunStatus.ESCALATED)
    assert [c["title"] for c in raised] == ["Loop stopped before it finished"]


@pytest.mark.parametrize(
    ("cause", "title"),
    [
        ("judge", "Loop stopped: the judge could not decide"),
        ("approval_timeout", "Loop stopped: an ask ran out of time"),
    ],
)
def test_the_row_is_titled_by_why_the_loop_stopped(raised: list, cause: str, title: str) -> None:
    """The row's title reads the escalation's cause: "stopped before it finished" said nothing of
    a judge that handed her the decision, or of an ask nobody answered in time."""
    run = _run(
        RunStatus.ESCALATED,
        attention=escalation_artifact(
            "project", reason="judge_escalated", cause=cause, detail="Why.", remedy="What next."
        ),
    )
    attention.announce_run_end(_State(), run, RunStatus.ESCALATED)
    [call] = raised
    assert call["title"] == title
    assert call["body"].endswith("Why. What next."), call["body"]


def test_a_cancel_and_a_template_run_say_nothing(raised: list) -> None:
    state = _State()
    attention.announce_run_end(state, _run(RunStatus.CANCELLED), RunStatus.CANCELLED)
    attention.announce_run_end(state, _run(RunStatus.COMPLETE, loop_kind=""), RunStatus.COMPLETE)
    assert state.notes == [] and raised == []


class _Info:
    def __init__(self, agent_id: str, result: str) -> None:
        self.id, self.result = agent_id, result
        self.done, self.error, self.reaped, self.agent = True, "", False, ""


class _Subagents:
    """The work reports progress each cycle, and the judge does not accept it: a loop that runs out
    of budget for real. (One whose judge accepted its last cycle ends complete.)"""

    def __init__(self) -> None:
        self.infos: dict[str, _Info] = {}

    def spawn(self, **kw: Any) -> _Info:
        judge = "You are verifying work you did not do" in str(kw.get("task"))
        payload: dict[str, Any] = {
            "summary": "wrote it",
            "meaningful_progress": True,
            "evidence": "x",
        }
        if judge:
            payload = {
                "reasoning": "not yet",
                "verdict": "REJECT",
                "scores": {"the step accomplished something real": 2, "evidence is checkable": 2},
                "evidence_refs": ["x"],
                "proof": "x",
                "cannot_judge": "",
            }
        info = _Info(f"s{len(self.infos) + 1}", json.dumps(payload))
        self.infos[info.id] = info
        return info

    def get(self, agent_id: str) -> _Info | None:
        return self.infos.get(agent_id)

    async def cancel(self, agent_id: str, *, reason: str = "") -> bool:  # pragma: no cover
        return False


def test_the_engine_announces_a_loop_run_that_hit_its_cycle_ceiling(raised: list) -> None:
    """Through the real controller. At `origin/main` the run escalates and nothing is raised."""
    spec = read_template("general-project").to_dict()
    run = store.create(
        WorkflowRun(
            id="",
            workflow_name="general-project",
            loop_kind="general",
            title="Autumn haiku",
            inputs={"task": "write a haiku", "exit_condition": "it exists"},
            policy_overrides={"attended": False, "max_cycles": 1},
        )
    )
    store.write_spec(run.id, spec)
    state = _State()
    controller = live_runs.started(
        RunController(
            run, spec, services=EngineServices(subagents=_Subagents(), attention_state=state)
        )
    )

    async def _go() -> RunStatus:
        await controller.start()
        return await asyncio.wait_for(controller.run_to_completion(), timeout=20.0)

    assert live_runs.run(_go()) is RunStatus.ESCALATED
    assert [c["title"] for c in raised] == ["Loop stopped at its budget"], raised
