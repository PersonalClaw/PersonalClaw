"""A new chat in a project starts from its project's defaults, and keeps what it took.

``POST /api/chat/sessions`` with a ``project_id`` takes the project's defaults when the chat is
made (``dashboard.chat_defaults.start_in``): the agent when the request names none, the project's
bound folder, the effort, and a copy of the defaults the chat keeps in its record. A later edit of
the project changes the chats made after it, never one already running, and a kept chat a name
opens takes nothing. The copy's extra folders reach the chat's file tools only through its place
(origin ``project``), for the owner's own attended turn, and through no other tool-root list. An
agent switch keeps a project chat in its folder. ``GET /api/chat/sessions/{session}`` says where
each value came from.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from chat_test_helpers import _make_app_with_agent_routes, _make_state

from personalclaw import memory_locality, place  # noqa: F401 - memory_locality wires place
from personalclaw.dashboard import chat_defaults, running_turn
from personalclaw.dashboard.chat_persistence import save_session_to_history
from personalclaw.dashboard.chat_utils import _history_key_for
from personalclaw.tasks.hierarchy import HierarchyStore

pytestmark = [pytest.mark.security, pytest.mark.deep]

MODEL = "cloud:big-model"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    folders = {name: tmp_path / name for name in ("billing", "builder", "shared", "elsewhere")}
    for folder in folders.values():
        folder.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "agents": {
                    "reviewer": {},
                    "builder": {"default_dir": str(folders["builder"])},
                }
            }
        ),
        encoding="utf-8",
    )
    store = HierarchyStore()
    billing = store.create_project("Billing API", workspace_dir=str(folders["billing"])).id
    store.set_project_defaults(
        billing,
        {
            "agent": "reviewer",
            "model": MODEL,
            "effort": "low",
            "extra_folders": [str(folders["shared"].resolve())],
        },
        by="you",
    )
    yield {"tmp": tmp_path, "project": billing, **{k: str(v) for k, v in folders.items()}}


@web.middleware
async def _as_app(request: web.Request, handler: Any) -> web.StreamResponse:
    if request.headers.get("X-Test-App"):
        request["app"] = request.headers["X-Test-App"]
    return await handler(request)


async def _create(state: Any, **body: Any) -> Any:
    async with TestClient(TestServer(_make_app_with_agent_routes(state))) as http:
        resp = await http.post("/api/chat/sessions", json=body)
        assert resp.status == 200, await resp.text()
        key = (await resp.json())["key"]
    return state._sessions[key]


@pytest.mark.asyncio
async def test_a_new_chat_takes_its_projects_agent_folder_and_effort(home) -> None:
    state = _make_state(home["tmp"])
    chat = await _create(state, project_id=home["project"])
    assert (chat.agent, chat.workspace_dir, chat.reasoning_effort) == (
        "reviewer",
        home["billing"],
        "low",
    )
    assert chat.model == "", "the project's model is a choice of its own, not the chat's pick"
    assert chat.project_defaults["project_name"] == "Billing API"
    assert chat.project_defaults["values"]["model"] == MODEL
    assert memory_locality.taken_defaults(f"dashboard:{chat.key}", state=state)["values"] == (
        chat.project_defaults["values"]
    )


@pytest.mark.asyncio
async def test_the_requests_own_agent_wins_and_the_projects_folder_beats_the_agents(home) -> None:
    chat = await _create(_make_state(home["tmp"]), project_id=home["project"], agent="builder")
    assert (chat.agent, chat.workspace_dir) == ("builder", home["billing"])


@pytest.mark.asyncio
async def test_a_later_edit_of_the_project_changes_no_running_chat(home) -> None:
    state = _make_state(home["tmp"])
    first = await _create(state, project_id=home["project"])
    took = json.loads(json.dumps(first.project_defaults))
    HierarchyStore().set_project_defaults(home["project"], {"effort": "high"}, by="you")
    assert (first.project_defaults, first.reasoning_effort, first.agent) == (
        took,
        "low",
        "reviewer",
    )
    later = await _create(state, project_id=home["project"])
    assert (later.reasoning_effort, later.agent) == ("high", "")
    assert later.project_defaults["values"] == {"effort": "high"}


@pytest.mark.asyncio
async def test_a_kept_chat_a_name_opens_takes_nothing(home) -> None:
    state = _make_state(home["tmp"])
    notes = await _create(state, name="Notes")
    again = await _create(state, name="Notes", project_id=home["project"])
    assert again is notes
    assert (notes.project_defaults, notes.agent, notes.reasoning_effort) == ({}, "", "")


@pytest.mark.asyncio
async def test_a_chat_in_a_project_that_sets_nothing_takes_nothing(home) -> None:
    plain = HierarchyStore().create_project("Garden").id
    chat = await _create(_make_state(home["tmp"]), project_id=plain)
    assert (chat.project_defaults, chat.agent, chat.reasoning_effort) == ({}, "", "")


@pytest.mark.asyncio
@pytest.mark.parametrize(("names_it", "origin"), [(False, "global"), (True, "agent")])
async def test_the_default_agents_model_counts_only_for_a_chat_that_names_it(
    home, monkeypatch, names_it, origin
) -> None:
    """A chat that names no agent runs on the chain in Settings, also when the default agent has a
    model of its own. The details say what the turn runs on."""
    (home["tmp"] / "config.json").write_text(
        json.dumps({"agents": {"reviewer": {}, "scout": {"model": MODEL}}}), encoding="utf-8"
    )
    monkeypatch.setattr("personalclaw.agents.defaults.default_agent_name", lambda _cfg: "scout")
    monkeypatch.setattr(chat_defaults, "_chain_head", lambda _session: "chain:head")
    chat = await _create(_make_state(home["tmp"]), **({"agent": "scout"} if names_it else {}))
    chat.agent = "scout" if names_it else ""
    model = chat_defaults.effective_of(chat, where=place.of_session(chat, asked_by={}))["model"]
    assert (model["value"], model["origin"]) == (MODEL if names_it else "chain:head", origin)


@pytest.mark.asyncio
async def test_the_copy_is_kept_in_the_chats_record_and_read_back(home) -> None:
    state = _make_state(home["tmp"])
    chat = await _create(state, project_id=home["project"])
    chat.append("user", "what is overdue", "msg msg-u")
    chat.drain()
    save_session_to_history(state, chat, force=True)
    took = chat.project_defaults
    state._sessions.pop(chat.key)
    back = state.get_or_create_session(chat.key)
    assert back.project_defaults == took
    # A hand-edited copy is read through the one reader: a mode looser than Trust reads is none.
    key = _history_key_for(chat.key)
    state._sessions.pop(chat.key)
    edited = {**took, "values": {**took["values"], "permission_mode": "yolo"}}
    state.conversation_log.update_metadata(key, {"project_defaults": edited})
    assert state.get_or_create_session(chat.key).project_defaults == {}


@pytest.mark.asyncio
async def test_project_extra_folders_reach_the_place(home) -> None:
    state = _make_state(home["tmp"])
    chat = await _create(state, project_id=home["project"])
    shared = str(Path(home["shared"]).resolve())
    owners = place.of_session(chat, asked_by={})
    assert [e.to_dict() for e in owners.extra_folders] == [
        {"path": shared, "origin": "project", "access": "read_write", "lasts": None}
    ]
    assert place.of_session(chat, asked_by={"app": "notes"}).extra_folders == ()
    assert place.of_session(chat, asked_by=None).extra_folders == ()
    chat._unattended = True
    assert place.of_session(chat, asked_by={}).extra_folders == ()
    assert shared not in (chat._extra_tool_roots or []), "no other tool-root list carries it"


@pytest.mark.asyncio
async def test_a_chat_keeps_the_folders_it_took_when_the_project_changes_them(home) -> None:
    """A folder saved later reaches the chats made after it; a folder dropped later stays with
    the chats that took it, open or read from their record."""
    state = _make_state(home["tmp"])
    chat = await _create(state, project_id=home["project"])
    took = [str(Path(home["shared"]).resolve())]
    now = str(Path(home["elsewhere"]).resolve())
    HierarchyStore().set_project_defaults(home["project"], {"extra_folders": [now]}, by="you")

    def folders(where: Any) -> list[str]:
        return [extra.path for extra in where.extra_folders]

    key = f"dashboard:{chat.key}"
    assert folders(place.of_session(chat, asked_by={})) == took
    assert folders(place.place_of(key, state=state, asked_by={})) == took
    chat.append("user", "what is overdue", "msg msg-u")
    chat.drain()
    save_session_to_history(state, chat, force=True)
    state._sessions.pop(chat.key)
    kept = place.place_of(key, state=state, log=state.conversation_log, asked_by={})
    assert folders(kept) == took, "read from the record, it is the copy the chat took"
    later = await _create(state, project_id=home["project"])
    assert folders(place.of_session(later, asked_by={})) == [now]


@pytest.mark.asyncio
async def test_agent_switch_keeps_the_project_folder(home) -> None:
    state = _make_state(home["tmp"])
    chat = await _create(state, project_id=home["project"])
    assert running_turn.to_agent(chat, "builder").fields["workspace_dir"] == home["billing"]
    chat.workspace_dir = home["elsewhere"]
    assert running_turn.to_agent(chat, "builder").fields["workspace_dir"] == home["elsewhere"]
    loose = await _create(state)
    assert (
        running_turn.to_agent(loose, "builder").fields["workspace_dir"] == home["builder"]
    ), "a chat in no project moves to the folder its new agent declares, as before"


@pytest.mark.asyncio
async def test_the_detail_says_where_each_value_came_from(home) -> None:
    state = _make_state(home["tmp"])
    chat = await _create(state, project_id=home["project"])
    app = _make_app_with_agent_routes(state)
    app.middlewares.append(_as_app)
    async with TestClient(TestServer(app)) as http:
        mine = await (await http.get(f"/api/chat/sessions/{chat.key}")).json()
        apps = await (
            await http.get(f"/api/chat/sessions/{chat.key}", headers={"X-Test-App": "notes"})
        ).json()
    effective = mine["effective"]
    for key, value in (("agent", "reviewer"), ("model", MODEL), ("effort", "low")):
        assert (effective[key]["value"], effective[key]["origin"]) == (value, "project"), key
        assert effective[key]["origin_words"] == "From project Billing API"
    assert (effective["folder"]["value"], effective["folder"]["origin"]) == (
        home["billing"],
        "project",
    )
    assert mine["place"]["project_id"] == home["project"]
    assert [e["origin"] for e in mine["place"]["extra_folders"]] == ["project"]
    assert "effective" not in apps and "place" not in apps
