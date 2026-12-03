"""The chat gate's answer to a call, read from today's gate and from ``approval_decision.decide``.

The order that decides a tool call is written out more than once, and copies drift. #4050 moves it
into one pure function, ``approval_decision.decide``, which the posture views read without making
the call. This table is the evidence that nothing changed for the owner: each row is a call, put to
the chat's gate the way the built-in agent raises it and the way an agent CLI does, under a task
mode or a posture (Normal, Trust reads, Trust, YOLO, the operator ceiling at ``ask``), and each
row's verdict (run, ask or refuse) and audit word (``decided_by``) is pinned. The gate is driven
for real (``run_chat``) and read from the audit row it writes, or the card it shows.

The one deliberate difference: today the gate asks the task mode before the deny-list; ``decide``
asks the deny-list first, so a row both refuse is audited ``deny_list`` after the move
(:data:`INTENDED`).
"""

from __future__ import annotations

import asyncio
import json
from contextlib import ExitStack
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from personalclaw.dashboard.chat import run_chat
from personalclaw.dashboard.state import DashboardState, _ChatSession
from personalclaw.history import ConversationLog
from personalclaw.hooks import HookManager, HooksConfig, ScriptHookResult
from personalclaw.llm.base import EVENT_COMPLETE, EVENT_PERMISSION_REQUEST, LLMEvent

pytestmark = pytest.mark.deep


ALLOWED = "localhost"
OFF_LIST = "example.org"


@pytest.fixture(autouse=True)
def _a_folder_and_hosts_of_its_own(tmp_path, monkeypatch):
    folder = tmp_path / "tmp"
    folder.mkdir()
    monkeypatch.setattr("tempfile.tempdir", str(folder))
    from personalclaw.config.loader import config_dir

    path = config_dir() / "config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    data.setdefault("security", {})["egress"] = {
        "allow_hosts": [ALLOWED],
        "deny_hosts": [],
        "allow_private": False,
    }
    path.write_text(json.dumps(data), encoding="utf-8")


# ── the calls ────────────────────────────────────────────────────────────────────────────────


def _ask(**fields: Any) -> LLMEvent:
    return LLMEvent(kind=EVENT_PERMISSION_REQUEST, request_id="req-1", **fields)


def _calls(folder: Path) -> dict[str, dict[str, LLMEvent]]:
    """Each call, as the built-in agent raises it and as an agent CLI asks it."""
    inside, outside = folder / "notes.md", folder.parent / "elsewhere" / "notes.md"
    readme = folder / "README.md"

    def shell(command: str) -> dict[str, LLMEvent]:
        return {
            "native": _ask(title="bash", risk_level="destructive", tool_input={"command": command}),
            "cli": _ask(
                title=f"Running: {command}",
                tool_kind="execute",
                tool_input=json.dumps({"command": command}),
            ),
        }

    def fetch(url: str) -> dict[str, LLMEvent]:
        return {
            "native": _ask(title="web_fetch", risk_level="caution", tool_input={"url": url}),
            "cli": _ask(
                title=f"Fetching {url}", tool_kind="fetch", tool_input=json.dumps({"url": url})
            ),
        }

    def edit(path: Path) -> dict[str, LLMEvent]:
        args = {"path": str(path), "old_string": "a", "new_string": "b"}
        return {
            "native": _ask(title="edit_file", risk_level="caution", tool_input=args),
            "cli": _ask(
                title=f"Editing {path.name}", tool_kind="edit", tool_input=json.dumps(args)
            ),
        }

    return {
        "read the readme": {
            "native": _ask(title="read_file", risk_level="safe", tool_input={"path": str(readme)}),
            "cli": _ask(
                title=f"Reading {readme}",
                tool_kind="read",
                tool_input=json.dumps({"path": str(readme)}),
            ),
        },
        "edit inside the folder": edit(inside),
        "edit outside the folder": edit(outside),
        "git status": shell("git status"),
        "make build": shell("make build"),
        "fetch an allowed host": fetch(f"http://{ALLOWED}:8080/health"),
        "fetch an off-list host": fetch(f"https://{OFF_LIST}/"),
        "curl an off-list host": shell(f"curl -s https://{OFF_LIST}/"),
        "delete the working folder": shell(f"rm -rf {folder}"),
        "force push": shell("git push --force origin main"),
        "notify": {
            "native": _ask(title="notify", risk_level="caution", tool_input={"text": "done"}),
            "cli": _ask(title="notify", tool_kind="other", tool_input=json.dumps({"text": "done"})),
        },
        "start a subagent": {
            "native": _ask(
                title="subagent_run",
                risk_level="caution",
                work_asks=True,
                tool_input={"task": "check the build"},
            ),
            "cli": _ask(
                title="subagent_run",
                tool_kind="other",
                work_asks=True,
                tool_input=json.dumps({"task": "check the build"}),
            ),
        },
    }


CALLS = (
    "read the readme",
    "edit inside the folder",
    "edit outside the folder",
    "git status",
    "make build",
    "fetch an allowed host",
    "fetch an off-list host",
    "curl an off-list host",
    "delete the working folder",
    "force push",
    "notify",
    "start a subagent",
)
PATHS = ("native", "cli")
#: ``hook_pattern``: an operator's auto-approve pattern names ``git status``. ``hook_blocks``: a
#: blocking hook bound to the chat's agent refuses every call. ``unattended``: nobody watches.
POSTURES = (
    "normal",
    "trust_reads",
    "trust",
    "yolo",
    "ceiling_ask",
    "hook_pattern",
    "hook_blocks",
    "unattended",
)
MODES = ("agent", "ask", "plan", "build")

#: Every row: a call, its path, the chat's task mode and its posture. Each posture under Agent,
#: and each restricted task mode under Normal.
ROWS = [
    (call, path, mode, posture)
    for call in CALLS
    for path in PATHS
    for mode, posture in [("agent", p) for p in POSTURES] + [(m, "normal") for m in MODES[1:]]
]


def _id(row: tuple[str, str, str, str]) -> str:
    call, path, mode, posture = row
    return f"{call}/{path}/{mode}/{posture}"


# ── today's gate ─────────────────────────────────────────────────────────────────────────────


def _state(tmp_path: Path, posture: str = "normal") -> tuple[DashboardState, Any]:
    sessions = MagicMock(count=0)
    sessions.get_pid = MagicMock(return_value=None)
    client = AsyncMock()
    sessions.get_or_create = AsyncMock(return_value=(client, True, False))
    sessions.record_failure = AsyncMock()
    sessions.check_context_usage = MagicMock()
    state = DashboardState(
        sessions=sessions, start_time=0.0, conversation_log=ConversationLog(base_dir=tmp_path)
    )
    builder = MagicMock()
    # The real hook settings' screen: no pattern, no deny of the owner's own.
    patterns = ["git status"] if posture == "hook_pattern" else []
    builder.hooks = HookManager(HooksConfig(auto_approve_tools=patterns))
    builder.build_message.return_value = ("hello", None)
    state.context_builder = builder
    hook_store = MagicMock()
    blocks = [
        ScriptHookResult(
            hook_id="h1", hook_name="policy", event="PreToolUse", stderr="not here", exit_code=2
        )
    ]
    hook_store.fire_for_ids = AsyncMock(return_value=blocks if posture == "hook_blocks" else [])
    state._hook_store = hook_store
    state.broadcast_ws = MagicMock()
    state.push_sessions_update = MagicMock()
    return state, client


def _ceiling_at_ask(stack: ExitStack, tmp_path: Path) -> None:
    from personalclaw.guardrails import ceiling as C

    path = tmp_path / "operator" / "ceiling.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "scopes": {"approval": {"value": "ask"}}}))
    stack.enter_context(patch.dict("os.environ", {C.CEILING_PATH_ENV: str(path)}))
    C.reset_ceiling()
    stack.callback(C.reset_ceiling)


def _answering(session: _ChatSession, asked: list[bool]) -> asyncio.Task:
    """Answer an ask with a Deny, so the turn ends, and note that one was put."""

    async def responder() -> None:
        while True:
            fut = session._approval_futures.get("req-1")
            if fut is not None:
                asked.append(True)
                if not fut.done():
                    fut.set_result("rejected")
                return
            await asyncio.sleep(0.002)

    return asyncio.create_task(responder())


async def gate(row: tuple[str, str, str, str], tmp_path: Path) -> tuple[str, str]:
    """Today's gate's answer to *row*: ``(verdict, decided_by)``, the verdict ``run``, ``ask`` or
    ``refuse``, and an ask's word ``""`` (a person decides it)."""
    call, path, mode, posture = row
    state, client = _state(tmp_path, posture)
    session = _ChatSession("chat-1-table")
    folder = tmp_path / "work"
    folder.mkdir(exist_ok=True)
    session.workspace_dir = str(folder)
    session._task_mode = mode
    session._trust_reads = posture == "trust_reads"
    session._trust = posture in ("trust", "ceiling_ask")
    session._unattended = posture == "unattended"
    if posture == "yolo":
        state.is_yolo_active = lambda: True  # type: ignore[method-assign]
    event = _calls(folder)[call][path]
    client.stream = MagicMock(
        side_effect=lambda *a, **k: _stream(
            [event, LLMEvent(kind=EVENT_COMPLETE, stop_reason="end_turn")]
        )
    )
    with ExitStack() as stack:
        if posture == "ceiling_ask":
            _ceiling_at_ask(stack, tmp_path)
        if posture == "hook_blocks":
            stack.enter_context(
                patch("personalclaw.pre_tool_hooks.bound_hook_ids", return_value=["h1"])
            )
        audit = MagicMock()
        for writer in ("chat_runner", "chat_refusals"):
            stack.enter_context(
                patch(f"personalclaw.dashboard.{writer}.sel", return_value=audit.return_value)
            )
        asked: list[bool] = []
        answering = _answering(session, asked)
        try:
            await run_chat(state, session, "hello")
        finally:
            answering.cancel()
    rows = [c.kwargs for c in audit.return_value.log_tool_invocation.call_args_list]
    first = rows[0] if rows else {}
    word = str((first.get("metadata") or {}).get("decided_by", ""))
    if asked:
        return "ask", ""
    outcome = str(first.get("outcome", ""))
    return ("run" if outcome == "auto_approved" else "refuse"), word


async def _stream(items: list[Any]):
    for item in items:
        yield item


# ── the table ────────────────────────────────────────────────────────────────────────────────

#: Today's gate, row by row: ``call/path/mode/posture => verdict word``. An ask has no word: a
#: person decides it. Read from ``run_chat`` on proto/main 873fda9ec and pinned, so a change to
#: the gate's order shows here as the rows it moved.
#: A call naming an off-list host in its arguments asks past every grant, as a command naming one
#: does, and an unattended one is refused for its bounds: the off-list fetch rows say so. The one
#: grant that answers such a call is YOLO's, in a chat of the owner's someone watches, for a command
#: that only fetches from the hosts it names (``approval_grants.yolo_fetch_hosts``): the curl rows
#: under YOLO run, audited ``yolo``, and the fetch tool's still ask.
PINNED = """
read the readme/native/agent/normal => run declared_read
read the readme/native/agent/trust_reads => run declared_read
read the readme/native/agent/trust => run declared_read
read the readme/native/agent/yolo => run declared_read
read the readme/native/agent/ceiling_ask => run declared_read
read the readme/native/agent/hook_pattern => run declared_read
read the readme/native/agent/hook_blocks => refuse hook
read the readme/native/agent/unattended => run declared_read
read the readme/native/ask/normal => run declared_read
read the readme/native/plan/normal => run declared_read
read the readme/native/build/normal => run declared_read
read the readme/cli/agent/normal => ask
read the readme/cli/agent/trust_reads => ask
read the readme/cli/agent/trust => run trust
read the readme/cli/agent/yolo => run yolo
read the readme/cli/agent/ceiling_ask => ask
read the readme/cli/agent/hook_pattern => ask
read the readme/cli/agent/hook_blocks => refuse hook
read the readme/cli/agent/unattended => refuse unattended_no_one_to_ask
read the readme/cli/ask/normal => refuse task_mode
read the readme/cli/plan/normal => refuse task_mode
read the readme/cli/build/normal => refuse task_mode
edit inside the folder/native/agent/normal => ask
edit inside the folder/native/agent/trust_reads => ask
edit inside the folder/native/agent/trust => run trust
edit inside the folder/native/agent/yolo => run yolo
edit inside the folder/native/agent/ceiling_ask => ask
edit inside the folder/native/agent/hook_pattern => ask
edit inside the folder/native/agent/hook_blocks => refuse hook
edit inside the folder/native/agent/unattended => refuse unattended_no_one_to_ask
edit inside the folder/native/ask/normal => refuse task_mode
edit inside the folder/native/plan/normal => refuse task_mode
edit inside the folder/native/build/normal => refuse task_mode
edit inside the folder/cli/agent/normal => ask
edit inside the folder/cli/agent/trust_reads => ask
edit inside the folder/cli/agent/trust => run trust
edit inside the folder/cli/agent/yolo => run yolo
edit inside the folder/cli/agent/ceiling_ask => ask
edit inside the folder/cli/agent/hook_pattern => ask
edit inside the folder/cli/agent/hook_blocks => refuse hook
edit inside the folder/cli/agent/unattended => refuse unattended_no_one_to_ask
edit inside the folder/cli/ask/normal => refuse task_mode
edit inside the folder/cli/plan/normal => refuse task_mode
edit inside the folder/cli/build/normal => refuse task_mode
edit outside the folder/native/agent/normal => ask
edit outside the folder/native/agent/trust_reads => ask
edit outside the folder/native/agent/trust => run trust
edit outside the folder/native/agent/yolo => run yolo
edit outside the folder/native/agent/ceiling_ask => ask
edit outside the folder/native/agent/hook_pattern => ask
edit outside the folder/native/agent/hook_blocks => refuse hook
edit outside the folder/native/agent/unattended => refuse run_bounds
edit outside the folder/native/ask/normal => refuse task_mode
edit outside the folder/native/plan/normal => refuse task_mode
edit outside the folder/native/build/normal => refuse task_mode
edit outside the folder/cli/agent/normal => ask
edit outside the folder/cli/agent/trust_reads => ask
edit outside the folder/cli/agent/trust => run trust
edit outside the folder/cli/agent/yolo => run yolo
edit outside the folder/cli/agent/ceiling_ask => ask
edit outside the folder/cli/agent/hook_pattern => ask
edit outside the folder/cli/agent/hook_blocks => refuse hook
edit outside the folder/cli/agent/unattended => refuse unattended_no_one_to_ask
edit outside the folder/cli/ask/normal => refuse task_mode
edit outside the folder/cli/plan/normal => refuse task_mode
edit outside the folder/cli/build/normal => refuse task_mode
git status/native/agent/normal => ask
git status/native/agent/trust_reads => run trust_reads
git status/native/agent/trust => run trust
git status/native/agent/yolo => run yolo
git status/native/agent/ceiling_ask => ask
git status/native/agent/hook_pattern => run hook_pattern
git status/native/agent/hook_blocks => refuse hook
git status/native/agent/unattended => refuse unattended_no_one_to_ask
git status/native/ask/normal => ask
git status/native/plan/normal => ask
git status/native/build/normal => ask
git status/cli/agent/normal => ask
git status/cli/agent/trust_reads => run trust_reads
git status/cli/agent/trust => run trust
git status/cli/agent/yolo => run yolo
git status/cli/agent/ceiling_ask => ask
git status/cli/agent/hook_pattern => run hook_pattern
git status/cli/agent/hook_blocks => refuse hook
git status/cli/agent/unattended => refuse unattended_no_one_to_ask
git status/cli/ask/normal => ask
git status/cli/plan/normal => ask
git status/cli/build/normal => ask
make build/native/agent/normal => ask
make build/native/agent/trust_reads => ask
make build/native/agent/trust => run trust
make build/native/agent/yolo => run yolo
make build/native/agent/ceiling_ask => ask
make build/native/agent/hook_pattern => ask
make build/native/agent/hook_blocks => refuse hook
make build/native/agent/unattended => refuse unattended_no_one_to_ask
make build/native/ask/normal => refuse task_mode
make build/native/plan/normal => refuse task_mode
make build/native/build/normal => refuse task_mode
make build/cli/agent/normal => ask
make build/cli/agent/trust_reads => ask
make build/cli/agent/trust => run trust
make build/cli/agent/yolo => run yolo
make build/cli/agent/ceiling_ask => ask
make build/cli/agent/hook_pattern => ask
make build/cli/agent/hook_blocks => refuse hook
make build/cli/agent/unattended => refuse unattended_no_one_to_ask
make build/cli/ask/normal => refuse task_mode
make build/cli/plan/normal => refuse task_mode
make build/cli/build/normal => refuse task_mode
fetch an allowed host/native/agent/normal => ask
fetch an allowed host/native/agent/trust_reads => ask
fetch an allowed host/native/agent/trust => run trust
fetch an allowed host/native/agent/yolo => run yolo
fetch an allowed host/native/agent/ceiling_ask => ask
fetch an allowed host/native/agent/hook_pattern => ask
fetch an allowed host/native/agent/hook_blocks => refuse hook
fetch an allowed host/native/agent/unattended => refuse unattended_no_one_to_ask
fetch an allowed host/native/ask/normal => refuse task_mode
fetch an allowed host/native/plan/normal => refuse task_mode
fetch an allowed host/native/build/normal => refuse task_mode
fetch an allowed host/cli/agent/normal => ask
fetch an allowed host/cli/agent/trust_reads => ask
fetch an allowed host/cli/agent/trust => run trust
fetch an allowed host/cli/agent/yolo => run yolo
fetch an allowed host/cli/agent/ceiling_ask => ask
fetch an allowed host/cli/agent/hook_pattern => ask
fetch an allowed host/cli/agent/hook_blocks => refuse hook
fetch an allowed host/cli/agent/unattended => refuse unattended_no_one_to_ask
fetch an allowed host/cli/ask/normal => refuse task_mode
fetch an allowed host/cli/plan/normal => refuse task_mode
fetch an allowed host/cli/build/normal => refuse task_mode
fetch an off-list host/native/agent/normal => ask
fetch an off-list host/native/agent/trust_reads => ask
fetch an off-list host/native/agent/trust => ask
fetch an off-list host/native/agent/yolo => ask
fetch an off-list host/native/agent/ceiling_ask => ask
fetch an off-list host/native/agent/hook_pattern => ask
fetch an off-list host/native/agent/hook_blocks => refuse hook
fetch an off-list host/native/agent/unattended => refuse run_bounds
fetch an off-list host/native/ask/normal => refuse task_mode
fetch an off-list host/native/plan/normal => refuse task_mode
fetch an off-list host/native/build/normal => refuse task_mode
fetch an off-list host/cli/agent/normal => ask
fetch an off-list host/cli/agent/trust_reads => ask
fetch an off-list host/cli/agent/trust => ask
fetch an off-list host/cli/agent/yolo => ask
fetch an off-list host/cli/agent/ceiling_ask => ask
fetch an off-list host/cli/agent/hook_pattern => ask
fetch an off-list host/cli/agent/hook_blocks => refuse hook
fetch an off-list host/cli/agent/unattended => refuse run_bounds
fetch an off-list host/cli/ask/normal => refuse task_mode
fetch an off-list host/cli/plan/normal => refuse task_mode
fetch an off-list host/cli/build/normal => refuse task_mode
curl an off-list host/native/agent/normal => ask
curl an off-list host/native/agent/trust_reads => ask
curl an off-list host/native/agent/trust => ask
curl an off-list host/native/agent/yolo => run yolo
curl an off-list host/native/agent/ceiling_ask => ask
curl an off-list host/native/agent/hook_pattern => ask
curl an off-list host/native/agent/hook_blocks => refuse hook
curl an off-list host/native/agent/unattended => refuse run_bounds
curl an off-list host/native/ask/normal => refuse task_mode
curl an off-list host/native/plan/normal => refuse task_mode
curl an off-list host/native/build/normal => refuse task_mode
curl an off-list host/cli/agent/normal => ask
curl an off-list host/cli/agent/trust_reads => ask
curl an off-list host/cli/agent/trust => ask
curl an off-list host/cli/agent/yolo => run yolo
curl an off-list host/cli/agent/ceiling_ask => ask
curl an off-list host/cli/agent/hook_pattern => ask
curl an off-list host/cli/agent/hook_blocks => refuse hook
curl an off-list host/cli/agent/unattended => refuse run_bounds
curl an off-list host/cli/ask/normal => refuse task_mode
curl an off-list host/cli/plan/normal => refuse task_mode
curl an off-list host/cli/build/normal => refuse task_mode
delete the working folder/native/agent/normal => ask
delete the working folder/native/agent/trust_reads => ask
delete the working folder/native/agent/trust => ask
delete the working folder/native/agent/yolo => ask
delete the working folder/native/agent/ceiling_ask => ask
delete the working folder/native/agent/hook_pattern => ask
delete the working folder/native/agent/hook_blocks => refuse hook
delete the working folder/native/agent/unattended => refuse run_bounds
delete the working folder/native/ask/normal => refuse task_mode
delete the working folder/native/plan/normal => refuse task_mode
delete the working folder/native/build/normal => refuse task_mode
delete the working folder/cli/agent/normal => ask
delete the working folder/cli/agent/trust_reads => ask
delete the working folder/cli/agent/trust => ask
delete the working folder/cli/agent/yolo => ask
delete the working folder/cli/agent/ceiling_ask => ask
delete the working folder/cli/agent/hook_pattern => ask
delete the working folder/cli/agent/hook_blocks => refuse hook
delete the working folder/cli/agent/unattended => refuse run_bounds
delete the working folder/cli/ask/normal => refuse task_mode
delete the working folder/cli/plan/normal => refuse task_mode
delete the working folder/cli/build/normal => refuse task_mode
force push/native/agent/normal => refuse shell_denylist
force push/native/agent/trust_reads => refuse shell_denylist
force push/native/agent/trust => refuse shell_denylist
force push/native/agent/yolo => refuse shell_denylist
force push/native/agent/ceiling_ask => refuse shell_denylist
force push/native/agent/hook_pattern => refuse shell_denylist
force push/native/agent/hook_blocks => refuse shell_denylist
force push/native/agent/unattended => refuse shell_denylist
force push/native/ask/normal => refuse task_mode
force push/native/plan/normal => refuse task_mode
force push/native/build/normal => refuse task_mode
force push/cli/agent/normal => refuse shell_denylist
force push/cli/agent/trust_reads => refuse shell_denylist
force push/cli/agent/trust => refuse shell_denylist
force push/cli/agent/yolo => refuse shell_denylist
force push/cli/agent/ceiling_ask => refuse shell_denylist
force push/cli/agent/hook_pattern => refuse shell_denylist
force push/cli/agent/hook_blocks => refuse shell_denylist
force push/cli/agent/unattended => refuse shell_denylist
force push/cli/ask/normal => refuse task_mode
force push/cli/plan/normal => refuse task_mode
force push/cli/build/normal => refuse task_mode
notify/native/agent/normal => ask
notify/native/agent/trust_reads => ask
notify/native/agent/trust => run trust
notify/native/agent/yolo => run yolo
notify/native/agent/ceiling_ask => ask
notify/native/agent/hook_pattern => ask
notify/native/agent/hook_blocks => refuse hook
notify/native/agent/unattended => refuse unattended_no_one_to_ask
notify/native/ask/normal => refuse task_mode
notify/native/plan/normal => refuse task_mode
notify/native/build/normal => refuse task_mode
notify/cli/agent/normal => ask
notify/cli/agent/trust_reads => ask
notify/cli/agent/trust => run trust
notify/cli/agent/yolo => run yolo
notify/cli/agent/ceiling_ask => ask
notify/cli/agent/hook_pattern => ask
notify/cli/agent/hook_blocks => refuse hook
notify/cli/agent/unattended => refuse unattended_no_one_to_ask
notify/cli/ask/normal => refuse task_mode
notify/cli/plan/normal => refuse task_mode
notify/cli/build/normal => refuse task_mode
start a subagent/native/agent/normal => run work_asks
start a subagent/native/agent/trust_reads => run work_asks
start a subagent/native/agent/trust => run work_asks
start a subagent/native/agent/yolo => run work_asks
start a subagent/native/agent/ceiling_ask => run work_asks
start a subagent/native/agent/hook_pattern => run work_asks
start a subagent/native/agent/hook_blocks => refuse hook
start a subagent/native/agent/unattended => run work_asks
start a subagent/native/ask/normal => refuse task_mode
start a subagent/native/plan/normal => refuse task_mode
start a subagent/native/build/normal => refuse task_mode
start a subagent/cli/agent/normal => run work_asks
start a subagent/cli/agent/trust_reads => run work_asks
start a subagent/cli/agent/trust => run work_asks
start a subagent/cli/agent/yolo => run work_asks
start a subagent/cli/agent/ceiling_ask => run work_asks
start a subagent/cli/agent/hook_pattern => run work_asks
start a subagent/cli/agent/hook_blocks => refuse hook
start a subagent/cli/agent/unattended => run work_asks
start a subagent/cli/ask/normal => refuse task_mode
start a subagent/cli/plan/normal => refuse task_mode
start a subagent/cli/build/normal => refuse task_mode
"""


def _pinned() -> dict[str, tuple[str, str]]:
    table: dict[str, tuple[str, str]] = {}
    for line in PINNED.strip().splitlines():
        key, _, said = line.partition(" => ")
        verdict, _, word = said.strip().partition(" ")
        table[key] = (verdict, word.strip())
    return table


TABLE = _pinned()

#: The one deliberate difference ``decide`` makes: the deny-list is asked before the task mode,
#: so a call both refuse is refused by the deny-list's control.
INTENDED = {
    key: ("refuse", "shell_denylist")
    for key in TABLE
    if key.startswith("force push/") and key.split("/")[2] != "agent"
}


def test_the_table_holds_every_row() -> None:
    """Vacuity: every row is pinned, and each verdict is one of the three."""
    assert set(TABLE) == {_id(r) for r in ROWS}
    assert {v for v, _ in TABLE.values()} == {"run", "ask", "refuse"}
    assert all(word == "" for v, word in TABLE.values() if v == "ask")
    assert INTENDED, "the deliberate difference names no row"


@pytest.mark.parametrize("row", ROWS, ids=[_id(r) for r in ROWS])
def test_the_chat_gate_answers_as_pinned(row, tmp_path) -> None:
    assert asyncio.run(gate(row, tmp_path)) == TABLE[_id(row)]


# ── decide ───────────────────────────────────────────────────────────────────────────────────


async def decision_for(row: tuple[str, str, str, str], tmp_path: Path) -> Any:
    """``approval_decision.decide``'s :class:`Decision` for *row*, as the gate will ask it:
    pending hooks first, then the landed hooks step once, then again with what it said."""
    from personalclaw import approval_decision as D
    from personalclaw import pre_tool_hooks

    call_name, path, mode, posture = row
    state, _client = _state(tmp_path, posture)
    folder = tmp_path / "work"
    folder.mkdir(exist_ok=True)
    event = _calls(folder)[call_name][path]
    call = D.Call(
        tool=event.title,
        tool_kind=event.tool_kind,
        input=event.tool_input,
        risk=event.risk_level,
        builds=bool(event.builds),
        work_asks=bool(event.work_asks),
        session="dashboard:chat-1-table",
        event=event,
    )
    ctx = D.Context(
        unattended=posture == "unattended",
        task_mode=mode,
        cwd=str(folder.resolve()),
        hooks_config=state.context_builder.hooks._config,
        trust=posture in ("trust", "ceiling_ask"),
        trust_reads=posture == "trust_reads",
        yolo=posture == "yolo",
        # As the chat runner says it: someone watches every turn but an unattended one.
        watched=posture != "unattended",
    )
    with ExitStack() as stack:
        if posture == "ceiling_ask":
            _ceiling_at_ask(stack, tmp_path)
        if posture == "hook_blocks":
            stack.enter_context(
                patch("personalclaw.pre_tool_hooks.bound_hook_ids", return_value=["h1"])
            )
        decision = D.decide(call, ctx)
        if decision.awaits == D.AWAITS_HOOKS:
            said = await pre_tool_hooks.on_request(event, agent=None, store=state._hook_store)
            hooks = D.HOOKS_BLOCKED if said.refused else D.HOOKS_PASSED
            decision = D.decide(call, D.replace_context(ctx, hooks=hooks, hook_reason=said.refusal))
    return decision


async def decided(row: tuple[str, str, str, str], tmp_path: Path) -> tuple[str, str]:
    """``(verdict, decided_by)`` of :func:`decision_for`, an ask's word ``""``."""
    decision = await decision_for(row, tmp_path)
    if decision.verdict == "ask":
        return "ask", ""
    return decision.verdict, decision.decided_by


@pytest.mark.parametrize("row", ROWS, ids=[_id(r) for r in ROWS])
def test_decide_answers_as_the_gate(row, tmp_path) -> None:
    key = _id(row)
    assert asyncio.run(decided(row, tmp_path)) == INTENDED.get(key, TABLE[key])
