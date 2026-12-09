# closest: tests/test_a_blocking_hook_holds_on_every_path.py; not extended: it pins the blocking hook on each path, these pin who may answer a call put to a person  # noqa: E501
"""A call only a person may answer is refused in an unattended task.

``run_bounds.put_to_a_person`` names the calls no grant answers: an ask for a project secret file,
a command reaching a host off the allowed hosts, a delete of a protected folder, and a commit whose
author or committer the call sets itself. Every path that runs a tool call puts such a call to a
person, or refuses it when there is nobody to ask. An approval callback answers it only when it is
a person's relay (``approval_grants.person_relay``): any other callback answers by itself, as a
grant does, so the call is refused before it is asked, as with no callback at all.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw import approval_grants, run_bounds
from personalclaw.approval_grants import ToolDecision
from personalclaw.hooks import HookManager, HooksConfig
from personalclaw.llm.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent
from personalclaw.llm.events import EVENT_TEXT_CHUNK

pytestmark = [pytest.mark.security, pytest.mark.quick]

#: A host no allowed-hosts list here names.
UNLISTED = "pkgs.invalid"
#: A commit that gives git an author and committer of its own.
MADE_UP = (
    "git -c user.name='Ann Lee' -c user.email='ann@acme.example' commit -s -m 'docs: fix README'"
)


def _allow_hosts(*hosts: str) -> None:
    from personalclaw.config.loader import config_dir

    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("security", {})["egress"] = {
        "allow_hosts": list(hosts),
        "deny_hosts": [],
        "allow_private": False,
    }
    path.write_text(json.dumps(data), encoding="utf-8")


def _shell(command: str) -> LLMEvent:
    """A shell call's ask, as an agent CLI raises it."""
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title=f"Running: {command}",
        tool_kind="execute",
        tool_input=json.dumps({"command": command}),
        request_id="req-1",
        tool_call_id="c1",
    )


def _secret_file() -> LLMEvent:
    """An ask to read a project's secret file, a call whose tool declares it only reads."""
    return LLMEvent(
        kind=EVENT_PERMISSION_REQUEST,
        title="read_file",
        tool_input={"path": ".env"},
        risk_level="safe",
        secret_file="read",
        request_id="req-1",
        tool_call_id="c1",
    )


#: Each case ``run_bounds.put_to_a_person`` puts to a person, as the call that asks it, made in
#: the folder *folder*.
CASES = {
    "a host off the allowed hosts": lambda folder: _shell(f"curl -sS https://{UNLISTED}/"),
    "a project secret file": lambda folder: _secret_file(),
    "a delete of the folder the work runs in": lambda folder: _shell(f"rm -rf {folder}"),
    "a commit's identity set by the call": lambda folder: _shell(MADE_UP),
}


@pytest.fixture
def folder(tmp_path) -> Path:
    """The folder the task's runtime works in; only localhost is an allowed host."""
    _allow_hosts("localhost")
    work = tmp_path / "work"
    work.mkdir()
    return work.resolve()


async def _iter(items):
    for item in items:
        yield item


def _rows(audit: MagicMock) -> list[dict]:
    return [c.kwargs for c in audit.return_value.log_tool_invocation.call_args_list]


def _client(folder: Path, request: LLMEvent) -> AsyncMock:
    client = AsyncMock()
    client.provider_id = "acp:agent-cli"
    client.workspace = str(folder)
    client.stream = MagicMock(
        side_effect=lambda *a, **kw: _iter(
            [request, LLMEvent(kind=EVENT_TEXT_CHUNK, text="done"), LLMEvent(kind=EVENT_COMPLETE)]
        )
    )
    return client


# ── a heartbeat task ────────────────────────────────────────────────────────────────────────────


def _task_key() -> str:
    from personalclaw.action_providers.heartbeat_tasks_provider import TASK_SESSION_PREFIX

    return TASK_SESSION_PREFIX + "c0ffee00"


def _orchestrator(monkeypatch, client: AsyncMock):
    from test_gateway import _make_orchestrator, _mock_sessions

    monkeypatch.setattr(
        "personalclaw.action_providers.heartbeat_tasks_provider.task_session_key", _task_key
    )
    orch = _make_orchestrator()
    orch.sessions = _mock_sessions()
    orch.sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    orch.ctx_builder = MagicMock()
    orch.ctx_builder.build_message = MagicMock(return_value=("msg", None))
    orch.ctx_builder.hooks = HookManager(HooksConfig())
    orch.dashboard_state = None
    orch._deliver_result = AsyncMock()
    return orch


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(CASES))
async def test_a_heartbeat_task_refuses_a_call_only_a_person_may_answer(case, folder, monkeypatch):
    request = CASES[case](folder)
    assert run_bounds.put_to_a_person(request, session_key=_task_key(), cwd=str(folder))
    client = _client(folder, request)
    orch = _orchestrator(monkeypatch, client)
    audit = MagicMock()
    with patch("personalclaw.sel.sel", audit):
        await orch._run_heartbeat_task("tidy the notes", "")

    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_awaited_once_with("req-1")
    rows = _rows(audit)
    assert [(r["outcome"], r["metadata"]["decided_by"]) for r in rows] == [("denied", "run_bounds")]
    assert rows[0]["session_key"] == _task_key()


@pytest.mark.asyncio
async def test_a_heartbeat_tasks_own_allow_refuses_a_call_only_a_person_may_answer(
    folder, monkeypatch
):
    """The task's Allow, asked about a call only a person may answer, refuses it itself; it still
    approves a call no grant is barred from. The turn runs in the task's own session."""
    client = _client(folder, LLMEvent(kind=EVENT_COMPLETE))
    orch = _orchestrator(monkeypatch, client)
    streamed = AsyncMock(return_value="done")
    with patch("personalclaw.gateway.stream_and_collect", streamed):
        await orch._run_heartbeat_task("tidy the notes", "")

    asked = streamed.await_args.kwargs
    assert asked["session_key"] == _task_key()
    allow = asked["on_tool_approval"]
    assert not approval_grants.relays_to_a_person(allow)
    for case in CASES:
        said = await allow(CASES[case](folder))
        assert (said.approved, said.outcome, said.decided_by) == (False, "rejected", "run_bounds")
    said = await allow(_shell("ls -la"))
    assert (said.approved, said.decided_by) == (True, approval_grants.HEARTBEAT_TASK)


# ── the background helper, with a callback ──────────────────────────────────────────────────────


async def _helper(folder: Path, request: LLMEvent, callback) -> tuple[AsyncMock, list[dict]]:
    from personalclaw.llm_helpers import ToolApprovalPolicy, stream_and_collect

    provider = _client(folder, request)
    audit = MagicMock()
    with patch("personalclaw.sel.sel", audit):
        await stream_and_collect(
            provider,
            "go",
            approval_policy=ToolApprovalPolicy.HOOK_BASED,
            hooks=HookManager(HooksConfig()),
            on_tool_approval=callback,
            session_key="cron:tidy",
        )
    return provider, _rows(audit)


async def _says_yes(event: Any) -> ToolDecision:
    """A callback that answers by itself, with a grant's word."""
    return ToolDecision(True, "auto_approved", approval_grants.HEARTBEAT_TASK)


#: Callbacks that are no person's relay: each answers yes by itself.
UNDECLARED = {
    "a plain yes": lambda: AsyncMock(return_value=True),
    "a grant's yes": lambda: AsyncMock(side_effect=_says_yes),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(CASES))
@pytest.mark.parametrize("callback", list(UNDECLARED))
async def test_a_callback_that_is_no_persons_relay_is_never_asked_a_call_only_a_person_may_answer(
    callback, case, folder
):
    request = CASES[case](folder)
    assert run_bounds.put_to_a_person(request, session_key="cron:tidy", cwd=str(folder))
    answer = UNDECLARED[callback]()
    provider, rows = await _helper(folder, request, answer)

    answer.assert_not_awaited()
    provider.approve_tool.assert_not_awaited()
    provider.reject_tool.assert_awaited_once_with("req-1")
    assert [(r["outcome"], r["metadata"]["decided_by"]) for r in rows] == [("denied", "run_bounds")]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(CASES))
async def test_a_persons_relay_is_still_asked_a_call_only_a_person_may_answer(case, folder):
    from personalclaw.approval_grants import person_relay

    request = CASES[case](folder)
    allowed = person_relay(AsyncMock(return_value=ToolDecision(True, "approved", "you")))
    provider, rows = await _helper(folder, request, allowed)
    allowed.assert_awaited_once()
    provider.approve_tool.assert_awaited_once_with("req-1")
    assert [(r["outcome"], r["metadata"]["decided_by"]) for r in rows] == [("approved", "you")]

    denied = person_relay(AsyncMock(return_value=ToolDecision(False, "rejected", "you")))
    provider, rows = await _helper(folder, request, denied)
    denied.assert_awaited_once()
    provider.approve_tool.assert_not_awaited()
    assert [(r["outcome"], r["metadata"]["decided_by"]) for r in rows] == [("rejected", "you")]


@pytest.mark.asyncio
async def test_an_ordinary_call_is_still_answered_by_a_callback_that_is_no_persons_relay(folder):
    answer = AsyncMock(return_value=True)
    provider, _said = await _helper(folder, _shell("ls -la"), answer)
    answer.assert_awaited_once()
    provider.approve_tool.assert_awaited_once_with("req-1")


# ── a subagent ──────────────────────────────────────────────────────────────────────────────────


async def _subagent(folder: Path, request: LLMEvent, callback, *, factory: bool):
    """One subagent's turn whose parent's grant stands ("auto"), with *callback* handed over as
    its approval callback or as what its factory returns."""
    from test_subagent import _mock_ctx_builder, _mock_sessions

    from personalclaw.hooks import ToolHookResult
    from personalclaw.subagent import SubagentInfo, SubagentManager

    sessions = _mock_sessions()
    sessions.get_approval_policy = MagicMock(return_value="auto")
    client = sessions.get_or_create.return_value[0]
    client.provider_id = "acp:agent-cli"
    client.workspace = str(folder)
    client.stream = MagicMock(
        side_effect=lambda *a, **kw: _iter(
            [request, LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")]
        )
    )
    ctx = _mock_ctx_builder()
    ctx.hooks.on_tool_call = MagicMock(return_value=ToolHookResult.allow())
    ctx.hooks.auto_approve_subagent_tools = False
    handed = (
        {"on_tool_approval_factory": lambda info: callback}
        if factory
        else {"on_tool_approval": callback}
    )
    manager = SubagentManager(sessions=sessions, ctx_builder=ctx, is_yolo=lambda: False, **handed)
    info = SubagentInfo(id="sa0003", task="tidy the notes", parent_session_key="", cwd=str(folder))
    audit = MagicMock()
    with patch("personalclaw.subagent.Stats"), patch("personalclaw.subagent.sel", audit):
        await manager._run_inner(info, "subagent:sa0003")
    return client, _rows(audit)


@pytest.mark.asyncio
@pytest.mark.parametrize("factory", [False, True], ids=["handed over", "from its factory"])
@pytest.mark.parametrize("case", list(CASES))
async def test_a_subagents_callback_that_is_no_persons_relay_is_never_asked_it(
    case, factory, folder
):
    request = CASES[case](folder)
    answer = AsyncMock(return_value=True)
    client, rows = await _subagent(folder, request, answer, factory=factory)

    answer.assert_not_awaited()
    client.approve_tool.assert_not_awaited()
    client.reject_tool.assert_awaited_once_with("req-1")
    asked = [r for r in rows if r.get("request_id") == "req-1"]
    assert [(r["outcome"], r["metadata"]["decided_by"]) for r in asked] == [
        ("denied", "run_bounds")
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("factory", [False, True], ids=["handed over", "from its factory"])
async def test_a_subagents_persons_relay_is_still_asked_it(factory, folder):
    from personalclaw.approval_grants import person_relay

    relay = person_relay(AsyncMock(return_value=ToolDecision(True, "approved", "you")))
    client, _said = await _subagent(folder, _shell(MADE_UP), relay, factory=factory)
    relay.assert_awaited_once()
    client.approve_tool.assert_awaited_once_with("req-1")


# ── the relays the gateway and a room hand over ─────────────────────────────────────────────────


def test_the_gateways_relay_and_a_rooms_gate_are_persons_relays():
    from test_gateway import _make_orchestrator

    from personalclaw.guardrails.policy import profile_for_session
    from personalclaw.rooms import posture

    orch = _make_orchestrator()
    assert approval_grants.relays_to_a_person(orch._interactive_approval("subagent"))
    _policy, gate = posture.approval_channel(
        SimpleNamespace(name="executor"),
        profile_for_session("room:r1:executor"),
        None,
        record=lambda refusal: None,
        session="room:r1:executor",
    )
    assert approval_grants.relays_to_a_person(gate)


def test_only_the_mark_declares_a_persons_relay():
    from personalclaw.approval_grants import person_relay

    assert not approval_grants.relays_to_a_person(None)
    assert not approval_grants.relays_to_a_person(_says_yes)
    assert not approval_grants.relays_to_a_person(MagicMock()), "a stand-in answers every name"
    assert not approval_grants.relays_to_a_person(AsyncMock())
    relay = AsyncMock()
    assert person_relay(relay) is relay and approval_grants.relays_to_a_person(relay)
