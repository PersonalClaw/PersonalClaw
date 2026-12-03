"""Where a session works is answered in one place (``place.place_of``, shared contracts §13.2).

A chat's project while it exists, its folder, the folder whose memory and trust it uses, its
memory partition, where its folder came from, and the folders the owner granted it, read now from
the chat's own record; other work has the place of the chat or the project it is done for; and an
unknown caller has the empty place, never a default project. 🔴 Before: there was no ``place``
module, and each reader looked the chat's folder or project up its own way.

Asserted against the real records (the open chats, the saved transcripts, the project store, the
trust store and the workflow runs) over the test's own home.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from personalclaw import memory_locality, place
from personalclaw.config.loader import default_workspace_dir, memory_dir_for_cwd, resolve_config_dir
from personalclaw.guardrails.project_trust import record_project_trust
from personalclaw.history import ConversationLog
from personalclaw.tasks.hierarchy import HierarchyStore

pytestmark = pytest.mark.deep


@pytest.fixture
def home(tmp_path: Path, monkeypatch):
    """A gateway's chats over the test's own home: the open ones, the saved transcripts, and the
    folders they work in."""
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path / "home"))
    log = ConversationLog()
    log.init()
    garden, notes = tmp_path / "garden", tmp_path / "notes"
    garden.mkdir()
    notes.mkdir()
    state = SimpleNamespace(_sessions={}, conversation_log=log)
    return SimpleNamespace(
        state=state, log=log, garden=os.path.realpath(garden), notes=os.path.realpath(notes)
    )


def _open(home, name: str, **held) -> SimpleNamespace:
    """An open chat named *name*, holding *held* (``workspace_dir``, ``project_id``, ...)."""
    session = SimpleNamespace(
        **{"key": f"dashboard:{name}", "workspace_dir": "", "project_id": "", "agent": "", **held}
    )
    home.state._sessions[name] = session
    return session


def _saved(home, key: str, **record) -> None:
    """A transcript saved for *key* whose metadata line holds *record*."""
    home.log.append(key, "user", "Where were we with the seed order?")
    if record:
        home.log.update_metadata(key, record)


def _partition(folder: str) -> str:
    return memory_dir_for_cwd(folder).name


def test_a_chat_in_a_project_works_in_the_projects_folder(home) -> None:
    project = HierarchyStore().create_project("Garden", workspace_dir=home.garden)
    _open(home, "beds", workspace_dir=home.garden, project_id=project.id)

    got = place.place_of("dashboard:beds", state=home.state)

    assert got.project_id == project.id
    assert (got.folder, got.source_folder, got.works_in) == (home.garden, home.garden, "folder")
    assert got.origin == {"folder": "project"}
    assert got.partition == _partition(home.garden) != memory_locality.GLOBAL_PARTITION
    assert got.trusted is False
    record_project_trust(home.garden, True)
    assert place.place_of("dashboard:beds", state=home.state).trusted is True


def test_a_chat_in_a_folder_of_its_own_and_in_no_project(home) -> None:
    _open(home, "notes", workspace_dir=home.notes)

    got = place.place_of("dashboard:notes", state=home.state)

    assert (got.project_id, got.folder, got.origin) == ("", home.notes, {"folder": "thread"})
    assert got.partition == _partition(home.notes)


def test_a_chat_whose_project_was_deleted_is_in_no_project(home) -> None:
    store = HierarchyStore()
    project = store.create_project("Old garden", workspace_dir=home.garden)
    _open(home, "beds", workspace_dir=home.garden, project_id=project.id)
    assert store.delete_project(project.id)

    got = place.place_of("dashboard:beds", state=home.state)

    assert (got.project_id, got.folder, got.origin) == ("", home.garden, {"folder": "thread"})


def test_a_chat_in_its_agents_folder(home) -> None:
    config = Path(resolve_config_dir()) / "config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    held = json.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    held.setdefault("agents", {})["gardener"] = {"default_dir": home.notes}
    config.write_text(json.dumps(held), encoding="utf-8")
    _open(home, "rows", workspace_dir=home.notes, agent="gardener")

    assert place.place_of("dashboard:rows", state=home.state).origin == {"folder": "agent"}


def test_a_chat_in_the_workspace_has_one_place_open_or_saved(home) -> None:
    """Its open session holds the workspace and its saved record holds no folder
    (``folder_on_record``): either answers the workspace, in the global memory."""
    workspace = default_workspace_dir()
    _open(home, "dinner", workspace_dir=workspace)
    _saved(home, "dashboard:supper")

    opened = place.place_of("dashboard:dinner", state=home.state)
    saved = place.place_of("dashboard:supper", state=home.state)

    assert opened == saved
    assert (opened.folder, opened.origin, opened.partition) == (workspace, {"folder": "none"}, "")


def test_a_saved_chat_is_read_from_its_record(home) -> None:
    project = HierarchyStore().create_project("Garden", workspace_dir=home.garden)
    _saved(home, "dashboard:beds", workspace_dir=home.garden, project_id=project.id)

    got = place.place_of("dashboard:beds", log=home.log)

    assert (got.project_id, got.folder, got.origin) == (
        project.id,
        home.garden,
        {"folder": "project"},
    )


def test_a_moved_chat_answers_its_new_place_at_the_next_read(home) -> None:
    chat = _open(home, "notes", workspace_dir=home.notes)
    assert place.place_of("dashboard:notes", state=home.state).folder == home.notes

    chat.workspace_dir = home.garden

    assert place.place_of("dashboard:notes", state=home.state).folder == home.garden


def test_a_subagent_has_the_place_of_the_chat_it_works_for(home) -> None:
    _open(home, "notes", workspace_dir=home.notes)
    info = SimpleNamespace(parent_session_key="dashboard:notes", app="")
    home.state.subagents = SimpleNamespace(get=lambda agent_id: info, count=0)

    got = place.place_of("subagent:b1c2d3e4", state=home.state)

    assert (got.folder, got.partition) == (home.notes, _partition(home.notes))
    assert (
        memory_locality.work_folder(home.state, SimpleNamespace(keys=("subagent:b1c2d3e4",)))
        == home.notes
    )


def _step(project_id: str = "", chat: str = "") -> str:
    """A step of a workflow run of project *project_id*, started by *chat* (or by no chat)."""
    from personalclaw.workflows import ownership, store
    from personalclaw.workflows.models import OriginKind, RunOrigin, WorkflowRun

    origin = (
        RunOrigin(kind=OriginKind.CHAT, session_key=chat)
        if chat
        else RunOrigin(kind=OriginKind.API, session_key="")
    )
    run = store.create(
        WorkflowRun(
            id=store.new_run_id(),
            workflow_name="plan-the-beds",
            project_id=project_id,
            origin=origin,
        )
    )
    return ownership.owned_key(run.id, "draft")


def test_a_workflow_step_has_its_runs_project(home) -> None:
    project = HierarchyStore().create_project("Garden", workspace_dir=home.garden)

    got = place.place_of(_step(project.id), state=home.state)

    assert (got.project_id, got.folder, got.origin) == (
        project.id,
        home.garden,
        {"folder": "project"},
    )
    assert place.of_project(project.id) == got


def test_a_step_of_a_run_in_no_project_has_the_place_of_the_chat_that_started_it(home) -> None:
    _open(home, "notes", workspace_dir=home.notes)

    got = place.place_of(_step(chat="dashboard:notes"), state=home.state)

    assert (got.project_id, got.folder) == ("", home.notes)


def test_a_project_that_binds_no_folder_is_in_the_global_memory(home) -> None:
    project = HierarchyStore().create_project("Errands")

    got = place.of_project(project.id)

    assert (got.project_id, got.folder, got.partition) == (project.id, "", "")
    assert got.origin == {"folder": "none"}


@pytest.mark.parametrize("key", ["", "app:garden-planner", "dashboard:ghost", "cron:nightly"])
def test_an_unknown_caller_has_the_empty_place_never_a_default_project(home, key) -> None:
    HierarchyStore().ensure_defaults()  # a Personal project exists, and is never the answer

    assert place.place_of(key, state=home.state) == place.EMPTY
    assert place.of_project("no-such-project") == place.EMPTY


# ── extra folders ─────────────────────────────────────────────────────────────────────────────


def _granted(home, *, unattended: bool | None = None) -> None:
    """A chat working in the notes, which the owner let read the garden for the chat."""
    chat = _open(home, "notes", workspace_dir=home.notes)
    chat.access_grants = [{"path": home.garden, "access": "read", "lasts": "chat"}]
    chat._unattended = unattended


GARDEN_READ = place.ExtraFolder  # its fields: path, origin, access, lasts


def test_an_access_folder_is_in_the_owners_own_turn(home) -> None:
    _granted(home)

    got = place.place_of("dashboard:notes", state=home.state, asked_by={})

    assert got.extra_folders == (GARDEN_READ(home.garden, "access", "read", "chat"),)
    assert got.to_dict()["extra_folders"] == [
        {"path": home.garden, "origin": "access", "access": "read", "lasts": "chat"}
    ]


@pytest.mark.parametrize(
    "asked_by", [None, {"kind": "app", "name": "garden-planner"}, {"kind": "channel", "name": "x"}]
)
def test_an_access_folder_is_absent_from_someone_elses_turn(home, asked_by) -> None:
    """None is a turn nobody said who asked for: the folder stays out."""
    _granted(home)

    assert (
        place.place_of("dashboard:notes", state=home.state, asked_by=asked_by).extra_folders == ()
    )


def test_an_unattended_place_has_no_access_folder(home) -> None:
    """A chat goal's cycle in Unattended Mode, and an automation's run, run with nobody watching."""
    _granted(home, unattended=True)
    assert place.place_of("dashboard:notes", state=home.state, asked_by={}).extra_folders == ()

    grants = [{"path": home.garden, "access": "read_write", "lasts": "chat"}]
    _saved(home, "cron:water-the-beds", workspace_dir=home.notes, access_grants=grants)
    run = place.place_of("cron:water-the-beds", state=home.state, asked_by={})
    assert run.folder == home.notes and run.extra_folders == ()


def test_a_subagent_never_has_its_chats_access_folders(home) -> None:
    _granted(home)
    info = SimpleNamespace(parent_session_key="dashboard:notes", app="")
    home.state.subagents = SimpleNamespace(get=lambda agent_id: info, count=0)

    got = place.place_of("subagent:b1c2d3e4", state=home.state, asked_by={})

    assert got.folder == home.notes and got.extra_folders == ()


def test_a_grant_that_is_no_folder_grant_is_left_out(home) -> None:
    chat = _open(home, "notes", workspace_dir=home.notes)
    chat.access_grants = [
        {"path": "relative/garden", "access": "read", "lasts": "chat"},
        {"path": home.garden, "access": "write_everything", "lasts": "chat"},
        {"path": home.garden, "access": "read", "lasts": "forever"},
        "~/garden",
        {"path": home.garden, "access": "read_write", "lasts": "turn"},
    ]

    got = place.place_of("dashboard:notes", state=home.state, asked_by={})

    assert got.extra_folders == (GARDEN_READ(home.garden, "access", "read_write", "turn"),)


# ── the running call's place ──────────────────────────────────────────────────────────────────


def test_the_calling_place_in_the_gateway_is_the_bound_sessions(home, monkeypatch) -> None:
    from personalclaw import mcp_core
    from personalclaw.inbox_providers import native_source

    monkeypatch.setattr(mcp_core, "_SERVES_AN_AGENT_CLI", False)
    monkeypatch.setattr(native_source, "_dashboard_state", home.state)
    monkeypatch.setattr("personalclaw.mcp_core._get", lambda path: pytest.fail(path))
    _granted(home)

    token = mcp_core._CURRENT_SESSION_KEY.set("dashboard:notes")
    try:
        got = place.calling_place()
    finally:
        mcp_core._CURRENT_SESSION_KEY.reset(token)

    assert got.folder == home.notes
    assert [extra.path for extra in got.extra_folders] == [home.garden]
    assert place.calling_place() == place.EMPTY  # no session bound


def test_the_calling_place_in_an_agent_clis_tool_server_asks_the_gateway(home, monkeypatch) -> None:
    from personalclaw import mcp_core

    monkeypatch.setattr(mcp_core, "_SERVES_AN_AGENT_CLI", True)
    monkeypatch.setattr(mcp_core, "_resolve_session_key", lambda: "dashboard:notes")
    asked: list[str] = []
    answer = {**place.EMPTY.to_dict(), "project_id": "p-garden", "project_name": "Garden"}
    monkeypatch.setattr("personalclaw.mcp_core._get", lambda path: asked.append(path) or answer)

    assert place.calling_place().project_id == "p-garden"
    assert asked == ["/api/chat/sessions/place"]

    for bad in ({"error": "Connection refused"}, {"project_id": 7}, ["p"], {"origin": "thread"}):
        monkeypatch.setattr("personalclaw.mcp_core._get", lambda path, bad=bad: bad)
        with pytest.raises(place.PlaceUnreadable):
            place.calling_place()


def test_a_place_asked_before_its_records_are_wired_is_an_error(tmp_path) -> None:
    """A fresh process that imports the place before ``memory_locality`` (or ``mcp_core``) gets a
    loud error, not an empty place that would read as "in no project"."""
    code = (
        "import personalclaw.place as p\n"
        "for ask in (lambda: p.place_of('dashboard:beds'), p.calling_place):\n"
        "    try:\n"
        "        ask()\n"
        "    except p.PlaceUnwired as unwired:\n"
        "        print('unwired:', unwired)\n"
        "    else:\n"
        "        print('ANSWERED')\n"
        "import personalclaw.memory_locality, personalclaw.mcp_core\n"
        "print('wired:', p.place_of('app:beds') == p.EMPTY, p.calling_place() == p.EMPTY)\n"
    )
    env = {**os.environ, "PERSONALCLAW_HOME": str(tmp_path / "home"), "HOME": str(tmp_path)}
    env.pop("PERSONALCLAW_SESSION_KEY", None)
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120
    )

    assert out.returncode == 0, out.stderr
    lines = out.stdout.strip().splitlines()
    assert lines[0].startswith("unwired: place_of was asked before personalclaw.memory_locality")
    assert lines[1].startswith("unwired: calling_place was asked before personalclaw.mcp_core")
    assert lines[2] == "wired: True True", out.stdout


# ── what reads the place ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def bound(home, monkeypatch):
    """The gateway running a native turn of the chat working in the notes."""
    from personalclaw import mcp_core
    from personalclaw.inbox_providers import native_source

    monkeypatch.setattr(mcp_core, "_SERVES_AN_AGENT_CLI", False)
    monkeypatch.setattr(native_source, "_dashboard_state", home.state)
    chat = _open(home, "notes", workspace_dir=home.notes)
    token = mcp_core._CURRENT_SESSION_KEY.set("dashboard:notes")
    yield chat
    mcp_core._CURRENT_SESSION_KEY.reset(token)


def test_the_file_tools_read_the_places_extra_folders_at_each_call(home, bound) -> None:
    """A read folder is read and never changed, a read_write one is changed as the chat's mode
    says (its asks are the approval gate's, as for the chat's own folder), and a folder taken out
    of the place is out of reach at the next call."""
    from personalclaw.agents.native.builtin_tools import NativeBuiltinToolProvider
    from personalclaw.file_scope import OutOfScope, refusal

    plan = Path(home.garden) / "beds.md"
    plan.write_text("four raised beds\n", encoding="utf-8")
    tools = NativeBuiltinToolProvider(cwd=Path(home.notes))
    write = {"path": str(plan), "content": "five raised beds\n"}
    assert refusal("write_file", write, cwd=home.notes) is not None  # the chat's folder alone

    bound.access_grants = [{"path": home.garden, "access": "read", "lasts": "chat"}]
    assert tools.file_scope().resolve(str(plan)) == str(plan.resolve())
    with pytest.raises(OutOfScope):
        tools.file_scope().resolve(str(plan), change=True)

    bound.access_grants = [{"path": home.garden, "access": "read_write", "lasts": "chat"}]
    assert tools.file_scope().resolve(str(plan), change=True) == str(plan.resolve())

    bound.access_grants = []
    with pytest.raises(OutOfScope):
        tools.file_scope().resolve(str(plan))


@pytest.mark.asyncio
async def test_the_file_tools_preflight_reads_the_same_extra_folders(home, bound) -> None:
    from personalclaw.agents.native.builtin_tools import NativeBuiltinToolProvider

    tools = NativeBuiltinToolProvider(cwd=Path(home.notes))
    write = {"path": str(Path(home.garden) / "beds.md"), "content": "five raised beds\n"}

    assert await tools.preflight("write_file", write) is not None
    bound.access_grants = [{"path": home.garden, "access": "read_write", "lasts": "chat"}]
    assert await tools.preflight("write_file", write) is None


def test_run_bounds_is_not_widened_by_an_extra_folder(home, bound) -> None:
    """An unattended turn's place has no extra folder, and its write bound is its own folders."""
    from personalclaw import run_bounds

    bound.access_grants = [{"path": home.garden, "access": "read_write", "lasts": "chat"}]
    bound._unattended = True
    target = Path(home.garden) / "beds.md"

    assert place.calling_place().extra_folders == ()
    reach, within, _scratch = run_bounds.asked_call_reach(
        "",
        "bash",
        "execute",
        {"command": f"printf x > {target}"},
        session_key="dashboard:notes",
        workspace=home.notes,
        extra_roots=[],
        unattended=True,
    )
    assert str(target) in reach.paths
    assert not any(str(target).startswith(folder) for folder in within)


class _Request(dict):
    """A call an agent CLI's tools make: the internal credential, naming their session."""

    def __init__(self, state, headers: dict, query: dict | None = None):
        super().__init__()
        self.app = {"state": state}
        self.headers = {"X-Internal-Secret": "the-gateways-own", **headers}
        self.query = query or {}
        self.match_info = {}


async def _asked(state, headers: dict, query: dict | None = None) -> dict:
    from personalclaw.dashboard.chat_handlers import api_chat_session_place

    resp = await api_chat_session_place(_Request(state, headers, query))
    assert resp.status == 200
    return json.loads(resp.body.decode())


@pytest.mark.asyncio
async def test_place_route_reads_only_the_callers_session(home) -> None:
    project = HierarchyStore().create_project("Garden", workspace_dir=home.garden)
    _open(home, "beds", workspace_dir=home.garden, project_id=project.id)
    _open(home, "notes", workspace_dir=home.notes)

    got = await _asked(
        home.state,
        {"X-Session-Key": "dashboard:notes"},
        {"session": "dashboard:beds", "session_key": "dashboard:beds"},
    )

    assert got == {
        **place.place_of("dashboard:notes", state=home.state).to_dict(),
        "project_name": "",
    }
    beds = await _asked(home.state, {"X-Session-Key": "dashboard:beds"})
    assert (beds["project_id"], beds["project_name"], beds["folder"]) == (
        project.id,
        "Garden",
        home.garden,
    )
    assert set(beds) == {
        "project_id",
        "project_name",
        "folder",
        "source_folder",
        "works_in",
        "partition",
        "trusted",
        "extra_folders",
        "origin",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("key", [None, "dashboard:ui", "app:garden-planner", "dashboard:ghost"])
async def test_the_place_route_answers_the_empty_place_for_no_chat(home, key) -> None:
    project = HierarchyStore().create_project("Garden", workspace_dir=home.garden)
    _open(home, "ui", workspace_dir=home.garden, project_id=project.id)

    got = await _asked(home.state, {"X-Session-Key": key} if key else {})

    assert got == {**place.EMPTY.to_dict(), "project_name": ""}


class _ContextRequest(dict):
    """The ``get_context`` tool's call, made by the helper *key*."""

    def __init__(self, state, key: str):
        super().__init__()
        self.app = {"state": state}
        self.headers = {"X-Internal-Secret": "the-gateways-own", "X-Session-Key": key}
        self.query = {"query": "the seed order"}
        self.match_info = {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "withheld"), [("temporary", True), ("incognito", False), ("persistent", False)]
)
async def test_a_chats_helper_reads_its_chats_project_and_a_temporary_chats_no_memory(
    home, tmp_path, mode, withheld
) -> None:
    """The context route reads the place of the work it is for: a helper's is its chat's, so it is
    given that chat's project, where it was given the Personal default. Who may read memory is
    unchanged (``memory_reads``): a Temporary chat's work reads none of it, and an Incognito
    chat's reads it and keeps nothing."""
    from chat_test_helpers import _make_state

    from personalclaw.dashboard.handlers.context import api_context_get

    state = _make_state(tmp_path)
    state.context_builder = None
    project = HierarchyStore().create_project("Garden", workspace_dir=home.garden)
    chat = state.get_or_create_session(name="beds", memory_mode=mode, project_id=project.id)
    info = SimpleNamespace(parent_session_key=chat.key, app="")
    state.subagents = SimpleNamespace(get=lambda agent_id: info, count=0)

    resp = await api_context_get(_ContextRequest(state, "subagent:b1c2d3e4"))
    got = json.loads(resp.body.decode())

    assert (got["project_id"], got["project_name"]) == (project.id, "Garden")
    assert bool(got["memory_withheld"]) is withheld, got["memory_withheld"]


@pytest.mark.asyncio
async def test_the_native_tools_read_their_place_here_and_never_ask_the_gateway(
    home, bound, monkeypatch
) -> None:
    """The native tools run in the gateway, so they read their place in this process. 🔴 Before:
    they asked ``GET /api/chat/sessions/place`` whenever the process said it serves an agent CLI,
    and a gateway in such a process waited on its own loop for the answer, every tool call 10 s.
    Only a tool that names a path reads the place at all. The owner asked for the turn (who asked
    is ``memory_writes``' to say, and in such a process it asks the gateway too)."""
    from personalclaw import mcp_core, memory_writes
    from personalclaw.agents.native.builtin_tools import NativeBuiltinToolProvider

    asked: list[str] = []
    monkeypatch.setattr(mcp_core, "_SERVES_AN_AGENT_CLI", True)
    monkeypatch.setattr(memory_writes, "asker", dict)
    monkeypatch.setattr("personalclaw.mcp_core._get", lambda path, **_kw: asked.append(path) or {})
    bound.access_grants = [{"path": home.garden, "access": "read_write", "lasts": "chat"}]
    tools = NativeBuiltinToolProvider(cwd=Path(home.notes))
    write = {"path": str(Path(home.garden) / "beds.md"), "content": "five raised beds\n"}

    assert await tools.preflight("write_file", write) is None
    assert tools.file_scope().resolve(str(Path(home.garden) / "beds.md"), change=True)
    await tools.preflight("inbox_list", {})
    assert asked == []
