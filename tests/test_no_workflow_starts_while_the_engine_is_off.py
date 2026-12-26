"""While the workflow engine is off, nothing new starts on it, and what is running goes on.

It can be switched while PersonalClaw runs, so every start asks it, and is answered in words before
anything is looked up, made or asked of the owner: a workflow, a draft, a batch of subagents and a
loop that runs on it. What a run that is under way starts is no new start. The gateway knows whose
work a start is for by what it recorded itself.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from personalclaw import session_keys
from personalclaw.http_errors import HTTP_ERROR_CODES
from personalclaw.workflows import (
    batch_start,
    handlers,
    loop_aliases,
    ownership,
    service,
    settings,
    store,
)
from personalclaw.workflows.models import RunStatus, WorkflowRun

pytestmark = pytest.mark.quick
# closest: tests/test_workflows_settings.py; not extended because it asserts which number a setting
# gives a caller, and this what a start answers.

OFF = "The workflow engine is off, so this can't start. Turn it on in Settings → Automations."
ON, SWITCHED_OFF = SimpleNamespace(enabled=True), SimpleNamespace(enabled=False)
ENGINE = SimpleNamespace(state=None)


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))


def _start(monkeypatch, config: object, supervisor: object = ENGINE, session_key: str = "") -> dict:
    """The answer to a start of a workflow there is none of, so one that may go on says that."""
    monkeypatch.setattr(settings, "_workflows_config", lambda: config)
    return asyncio.run(
        service.start_run(name="no-such-workflow", supervisor=supervisor, session_key=session_key)
    )


@pytest.mark.parametrize(
    ("supervisor", "said"),
    [(ENGINE, OFF), (None, f"{OFF} Then restart PersonalClaw.")],
    ids=["switched off since", "started with it off"],
)
def test_a_start_is_refused_while_the_switch_is_off(monkeypatch, supervisor, said):
    refused = _start(monkeypatch, SWITCHED_OFF, supervisor)
    assert (refused["code"], refused["message"]) == ("WF_OFF", said)


def test_a_page_gets_the_sentence_and_not_a_broken_engine(monkeypatch):
    """The Loops and the Workflows page show the message of the answer they get."""
    monkeypatch.setattr(settings, "_workflows_config", lambda: SWITCHED_OFF)
    answer = handlers._reply(service.switched_off(ENGINE, ""))
    error = json.loads(answer.text)["error"]
    assert (answer.status, error["code"], error["message"]) == (409, "engine_off", OFF)
    assert error["code"] in HTTP_ERROR_CODES


def test_with_the_switch_on_a_page_hears_that_the_engine_isnt_there(monkeypatch):
    """Nobody switched it off, so the answer isn't that. PersonalClaw started while it was off."""
    monkeypatch.setattr(settings, "_workflows_config", lambda: ON)
    assert service.switched_off(None, "") is None
    draft = store.create(WorkflowRun(id="", workflow_name="tidy", status=RunStatus.DRAFT)).id
    store.write_spec(draft, {"name": "tidy", "root": {"kind": "sequence", "id": "main"}})
    refused = asyncio.run(service.start_draft_run(draft, started_by="", supervisor=None))
    answer = handlers._reply(refused)
    error = json.loads(answer.text)["error"]
    assert (answer.status, error["code"]) == (503, "engine_unavailable")


def test_a_start_is_refused_when_nobody_can_tell(monkeypatch):
    refused = _start(monkeypatch, None)
    assert refused["code"] == "WF_OFF"
    assert refused["message"].startswith("PersonalClaw can't read its settings")


def test_a_start_goes_on_while_the_switch_is_on(monkeypatch):
    """To the next question: here, whether there is such a workflow."""
    assert _start(monkeypatch, ON)["code"] == "WF_DEF_NOT_FOUND"


@pytest.mark.parametrize("who", ["a step", "an agent of a step", "a subagent of that agent"])
@pytest.mark.parametrize(
    ("status", "code"),
    [(RunStatus.RUNNING, "WF_DEF_NOT_FOUND"), (RunStatus.COMPLETE, "WF_OFF")],
    ids=["under way", "ended"],
)
def test_what_a_run_under_way_starts_is_no_new_start(monkeypatch, who, status, code):
    """And what one that has ended left behind is."""
    run_id = store.create(WorkflowRun(id="", workflow_name="plan-the-party", status=status)).id
    agent = session_keys.SUBAGENT.prefix
    agents = {
        "a1": SimpleNamespace(workflow_run=run_id, parent_session_key=""),
        "a2": SimpleNamespace(workflow_run="", parent_session_key=f"{agent}a1"),
    }
    key = {
        "a step": ownership.owned_key(run_id, "invite"),
        "an agent of a step": f"{agent}a1",
        "a subagent of that agent": f"{agent}a2",
    }[who]
    engine = SimpleNamespace(state=SimpleNamespace(subagents=agents))
    assert _start(monkeypatch, SWITCHED_OFF, engine, key)["code"] == code


def test_a_loop_is_refused_before_its_template_is_looked_up(monkeypatch):
    """A gateway that started with the engine off has loaded none."""
    looked_up = AsyncMock(return_value=None)
    monkeypatch.setattr(service, "_raw_def", looked_up)
    monkeypatch.setattr(settings, "_workflows_config", lambda: SWITCHED_OFF)
    refused = asyncio.run(service.start_kind_run("general", task="Tidy the notes", supervisor=None))
    assert (refused["code"], refused["message"]) == ("WF_OFF", f"{OFF} Then restart PersonalClaw.")
    assert looked_up.await_count == 0


def test_a_loop_that_doesnt_run_on_the_engine_isnt_told_that_it_is_off(monkeypatch):
    """It goes on as before: this door sends it back to where it runs."""
    monkeypatch.setattr(settings, "_workflows_config", lambda: SWITCHED_OFF)
    for kind in sorted(set(loop_aliases.KIND_TO_TEMPLATE) - service.PORTED_LOOP_KINDS):
        said = asyncio.run(service.start_kind_run(kind, task="Tidy the notes", supervisor=ENGINE))
        assert said["code"] == "WF_LOOP_KIND_NOT_PORTED", kind


def test_settings_names_the_loops_that_run_on_the_engine():
    """A kind added to the list makes the sentence untrue, so it has to be looked at then."""
    root = Path(__file__).resolve().parents[1]
    for page in ("web/src/pages/settings/WorkflowsPanel.tsx", "docs/reference/configuration.md"):
        text = (root / page).read_text(encoding="utf-8")
        assert "Workflows, batches of subagents and General loops run on it." in text, page
    assert service.PORTED_LOOP_KINDS == {"general"}, "Settings names only General loops"


def test_a_draft_isnt_started_and_stays_one(monkeypatch):
    draft = store.create(WorkflowRun(id="", workflow_name="tidy", status=RunStatus.DRAFT)).id
    store.write_spec(draft, {"name": "tidy", "root": {"kind": "sequence", "id": "main"}})
    monkeypatch.setattr(settings, "_workflows_config", lambda: SWITCHED_OFF)
    refused = asyncio.run(service.start_draft_run(draft, started_by="", supervisor=ENGINE))
    assert (refused["code"], refused["message"]) == ("WF_OFF", OFF)
    assert store.get(draft).status == RunStatus.DRAFT


def test_a_batch_is_refused_before_its_owner_is_asked(monkeypatch):
    monkeypatch.setattr(settings, "_workflows_config", lambda: SWITCHED_OFF)
    refused = asyncio.run(
        batch_start.start(
            SimpleNamespace(),
            ENGINE,
            name="tidy-notes",
            root={},
            workspace={},
            inputs={},
            writes={},
            session_key="dashboard:chat-1",
        )
    )
    assert (refused["code"], refused["message"]) == ("WF_OFF", OFF)
    assert batch_start.read_record("tidy-notes") is None
