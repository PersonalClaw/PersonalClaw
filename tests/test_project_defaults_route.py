"""Only the owner sets how new chats in a project start, and a save that loosens asks first.

``GET``/``PUT /api/project-defaults/{project_id}`` read and replace a project's defaults
(``dashboard/handlers/project_defaults.py``), through their one writer
(``HierarchyStore.set_project_defaults``). A default that cannot be saved names its key and saves
nothing; a permission mode looser than Trust reads is refused; Trust reads where there was none, or
an extra folder added, asks first; a save based on a stale copy is refused. No app reaches the
route, and an agent's tools (the internal secret) are refused at it. The project reads, the
project write and the project create neither carry nor take the defaults.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw.apps.permissions import owner_only_api_reason
from personalclaw.dashboard.handlers import project_defaults as route
from personalclaw.dashboard.request_boundary import request_boundary_middleware
from personalclaw.stale_write import revision_of
from personalclaw.tasks.handlers import register_task_routes
from personalclaw.tasks.hierarchy import HierarchyStore

pytestmark = [pytest.mark.security, pytest.mark.deep]

CHAIN_MODEL = "cloud:big-model"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path))
    (tmp_path / "config.json").write_text(
        json.dumps({"agents": {"reviewer": {}}}), encoding="utf-8"
    )

    def problem(ref: str, *, use_case: str = "chat") -> tuple[str, str] | None:
        if ref.startswith("cloud:"):
            return None
        return (f"No model {ref} is configured.", "Add it on Settings → Models.")

    monkeypatch.setattr("personalclaw.providers.provider_bridge.named_model_problem", problem)
    return tmp_path


@pytest.fixture
def logged(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []

    class _Log:
        def log_api_access(self, **row: Any) -> None:
            rows.append(row)

    monkeypatch.setattr(route, "sel", lambda: _Log())
    return rows


@web.middleware
async def _signed_in(request: web.Request, handler: Any) -> web.StreamResponse:
    request["user"] = "you"
    if request.headers.get("X-Test-App"):
        request["app"] = request.headers["X-Test-App"]
    return await handler(request)


def _app() -> web.Application:
    app = web.Application(middlewares=[request_boundary_middleware(), _signed_in])
    route.register_project_defaults_routes(app)
    register_task_routes(app)
    return app


def _project(name: str = "Billing API") -> str:
    return HierarchyStore().create_project(name).id


async def _put(http: TestClient, pid: str, defaults: Any, *, base: Any = None, **body: Any):
    base = {} if base is None else base
    return await http.put(
        f"/api/project-defaults/{pid}",
        json={"defaults": defaults, **body},
        headers={"If-Match": revision_of(base)},
    )


@pytest.mark.asyncio
async def test_a_read_answers_the_defaults_their_revision_and_the_global_values(home) -> None:
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        resp = await http.get(f"/api/project-defaults/{pid}")
        assert resp.status == 200, await resp.text()
        body = await resp.json()
        missing = await http.get("/api/project-defaults/p-nothere")
        assert missing.status == 404
        assert (await missing.json())["error"]["code"] == "project_not_found"
    assert body["defaults"] == {} and body["revision"] == revision_of({})
    assert set(body["effective_global"]) >= {"agent", "model", "effort", "folder", "starters"}


@pytest.mark.asyncio
async def test_a_save_replaces_them_through_the_one_writer_and_is_logged(home, logged) -> None:
    pid = _project()
    wanted = {
        "agent": "reviewer",
        "model": CHAIN_MODEL,
        "effort": "low",
        "starters": [{"title": "Plan", "prompt": "Plan the week."}],
    }
    async with TestClient(TestServer(_app())) as http:
        resp = await _put(http, pid, wanted)
        assert resp.status == 200, await resp.text()
        saved = await resp.json()
        read = await (await http.get(f"/api/project-defaults/{pid}")).json()
    assert saved == {"defaults": wanted, "revision": revision_of(wanted)}
    assert read["defaults"] == wanted and read["revision"] == saved["revision"]
    on_disk = json.loads((home / "projects" / pid / "project.json").read_text(encoding="utf-8"))
    assert on_disk["defaults"] == wanted
    [row] = logged
    assert row["operation"] == "projects.defaults_changed" and row["outcome"] == "allowed"
    assert row["resources"] == f"project={pid} keys=agent,model,effort,starters loosened=no"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["trust", "yolo", "auto", "bypass", "TRUST_READS"])
async def test_project_default_refuses_trust_and_yolo(home, logged, mode) -> None:
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        resp = await _put(http, pid, {"permission_mode": mode}, confirm=True)
        assert resp.status == 400
        error = (await resp.json())["error"]
    assert (error["code"], error["key"]) == ("project_default_refused", "permission_mode")
    assert error["message"].endswith("Nothing was saved.")
    assert HierarchyStore().get_project(pid).defaults == {} and logged == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("defaults", "key", "said"),
    [
        ({"agent": "nobody"}, "agent", "There is no agent named 'nobody'."),
        ({"model": "local:tiny"}, "model", "No model local:tiny is configured."),
        ({"effort": "ultra"}, "effort", "The effort is one of"),
        ({"extra_folders": ["code"]}, "extra_folders", "it is not an absolute path"),
        ({"extra_folders": ["/etc"]}, "extra_folders", "system or sensitive location"),
        ({"extra_folders": ["/no/such/folder"]}, "extra_folders", "not a folder on this computer"),
        ({"extra_folders": [f"/f{n}" for n in range(11)]}, "extra_folders", "at most 10"),
        ({"starters": [{"title": "t", "prompt": "p"}] * 7}, "starters", "at most 6"),
        ({"starters": [{"title": "x" * 81, "prompt": "p"}]}, "starters", "1 to 80"),
        ({"starters": [{"title": "Plan", "prompt": " "}]}, "starters", "1 to 2,000"),
        ({"starters": [{"title": "Plan", "prompt": "p", "agent": "x"}]}, "starters", "{title"),
        ({"worktree_copy": True}, "worktree_copy", "is not a project default"),
    ],
    ids=[
        "unknown-agent",
        "model-that-cannot-serve",
        "effort",
        "relative-folder",
        "system-folder",
        "missing-folder",
        "eleven-folders",
        "seven-starters",
        "long-title",
        "blank-prompt",
        "starter-extra-key",
        "unknown-key",
    ],
)
async def test_a_default_that_cannot_be_saved_names_its_key(home, defaults, key, said) -> None:
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        resp = await _put(http, pid, defaults, confirm=True)
        assert resp.status == 400
        error = (await resp.json())["error"]
    assert (error["code"], error["key"]) == ("project_default_invalid", key)
    assert said in error["message"] and error["message"].endswith("Nothing was saved.")
    assert HierarchyStore().get_project(pid).defaults == {}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("named", "why"),
    [
        ("{home}", "it is your home folder"),
        ("{link}", "it is your home folder"),
        ("{home}/code/..", "it is your home folder"),
        ("{holder}", "it holds your home folder, so it would reach all of it"),
        ("{home}/..", "it holds your home folder, so it would reach all of it"),
        ("{home}/code/../../..", "it holds your home folder, so it would reach all of it"),
        ("/", "system or sensitive location"),
        ("{home_spelled}", "it is your home folder"),
        ("{holder_spelled}", "it holds your home folder, so it would reach all of it"),
    ],
    ids=[
        "the-home",
        "a-link-to-it",
        "dot-dot-home",
        "its-parent",
        "dot-dot",
        "climbs-out",
        "root",
        "the-home-spelled-otherwise",
        "its-parent-spelled-otherwise",
    ],
)
async def test_the_home_and_a_folder_that_holds_it_are_no_extra_folder(
    home, tmp_path, monkeypatch, named, why
) -> None:
    """A reach over a folder the home lies inside is a reach over the whole home."""
    you = tmp_path / "people" / "you"
    (you / "code").mkdir(parents=True)
    (tmp_path / "to-you").symlink_to(you)
    monkeypatch.setenv("HOME", str(you))
    spelled = str(you).upper()
    if "spelled" in named and not (
        os.path.isdir(spelled) and os.path.samefile(spelled, you) and spelled != str(you)
    ):
        pytest.skip("this volume reads no other spelling of a folder as the same folder")
    folder = named.format(
        home=you,
        holder=you.parent,
        link=tmp_path / "to-you",
        home_spelled=spelled,
        holder_spelled=str(you.parent).upper(),
    )
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        resp = await _put(http, pid, {"extra_folders": [folder]})
        assert resp.status == 400
        error = (await resp.json())["error"]
        inside = await _put(http, pid, {"extra_folders": [str(you / "code")]}, confirm=True)
        assert inside.status == 200, await inside.text()
    assert (error["code"], error["key"]) == ("project_default_invalid", "extra_folders")
    assert error["message"].startswith(f"{folder} cannot be an extra folder: ")
    assert why in error["message"]
    assert HierarchyStore().get_project(pid).defaults == {
        "extra_folders": [str((you / "code").resolve())]
    }


@pytest.mark.asyncio
async def test_a_home_reached_through_a_link_is_held_by_its_real_parent(
    home, tmp_path, monkeypatch
) -> None:
    """The home is itself a link: the folders above its real place are the ones that hold it."""
    you = tmp_path / "people" / "you"
    you.mkdir(parents=True)
    (tmp_path / "to-you").symlink_to(you)
    monkeypatch.setenv("HOME", str(tmp_path / "to-you"))
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        resp = await _put(http, pid, {"extra_folders": [str(you.parent)]})
        assert resp.status == 400
        error = (await resp.json())["error"]
    assert error["key"] == "extra_folders"
    assert "it holds your home folder, so it would reach all of it" in error["message"]
    assert HierarchyStore().get_project(pid).defaults == {}


@pytest.mark.asyncio
async def test_a_linked_folder_saves_as_its_real_path(home, tmp_path) -> None:
    real = tmp_path / "real-shared"
    real.mkdir()
    (tmp_path / "linked").symlink_to(real)
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        resp = await _put(http, pid, {"extra_folders": [str(tmp_path / "linked")]}, confirm=True)
        assert resp.status == 200, await resp.text()
    assert HierarchyStore().get_project(pid).defaults["extra_folders"] == [str(real.resolve())]


def test_the_one_writer_checks_the_shape_again(home) -> None:
    from personalclaw.tasks.project_defaults import DefaultRefused

    pid = _project()
    with pytest.raises(DefaultRefused):
        HierarchyStore().set_project_defaults(pid, {"permission_mode": "yolo"}, by="you")
    with pytest.raises(ValueError, match="set by someone"):
        HierarchyStore().set_project_defaults(pid, {"effort": "low"}, by="")
    assert HierarchyStore().get_project(pid).defaults == {}


@pytest.mark.asyncio
async def test_loosening_a_project_default_asks_first(home, tmp_path, logged) -> None:
    pid = _project()
    shared = tmp_path / "shared"
    shared.mkdir()
    async with TestClient(TestServer(_app())) as http:
        asked = await _put(http, pid, {"permission_mode": "trust_reads"})
        assert asked.status == 400
        question = (await asked.json())["error"]
        assert question["code"] == "confirmation_required"
        assert question["detail"]["consent"] == (
            "New chats in Billing API will run read-only shell commands without asking. Save?"
        )
        assert HierarchyStore().get_project(pid).defaults == {}, "nothing saved before the yes"
        yes = await _put(http, pid, {"permission_mode": "trust_reads"}, confirm=True)
        assert yes.status == 200, await yes.text()
        trust = {"permission_mode": "trust_reads"}
        folder = {**trust, "extra_folders": [str(shared)]}
        asked = await _put(http, pid, folder, base=trust)
        consent = (await asked.json())["error"]["detail"]["consent"]
        assert consent == (
            f"New chats in Billing API will read and change files in {shared.resolve()} without "
            "asking you first, as in their working folder. Save?"
        )
        yes = await _put(http, pid, folder, base=trust, confirm=True)
        assert yes.status == 200, await yes.text()
        saved = (await yes.json())["defaults"]
        tighter = await _put(http, pid, {"permission_mode": "normal"}, base=saved)
        assert tighter.status == 200, "a save that loosens nothing asks nothing"
    assert [r["resources"].rsplit(" ", 1)[1] for r in logged] == [
        "loosened=yes",
        "loosened=yes",
        "loosened=no",
    ]


@pytest.mark.asyncio
async def test_a_save_on_a_stale_copy_is_refused(home) -> None:
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        unnamed = await http.put(f"/api/project-defaults/{pid}", json={"defaults": {}})
        assert unnamed.status == 428
        assert (await _put(http, pid, {"effort": "low"})).status == 200
        stale = await _put(http, pid, {"effort": "high"}, base={})
        assert stale.status == 409
        assert (await stale.json())["error"]["code"] == "stale_write"
    assert HierarchyStore().get_project(pid).defaults == {"effort": "low"}


def test_project_defaults_route_refuses_app_tokens() -> None:
    assert owner_only_api_reason("/api/project-defaults/p-1") == (
        "how new chats in your projects start: their agent, model, permission and folders"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "caller",
    [
        {"X-Test-App": "notes"},
        {"X-Internal-Secret": "the gateway's", "X-Session-Key": "dashboard:c"},
    ],
    ids=["an-app", "an-agents-tools"],
)
async def test_only_the_owner_reads_or_saves_them(home, caller) -> None:
    pid = _project()
    async with TestClient(TestServer(_app())) as http:
        read = await http.get(f"/api/project-defaults/{pid}", headers=caller)
        save = await http.put(
            f"/api/project-defaults/{pid}",
            json={"defaults": {"permission_mode": "trust_reads"}, "confirm": True},
            headers={**caller, "If-Match": revision_of({})},
        )
        code = (await save.json())["error"]["code"]
    assert (read.status, save.status, code) == (403, 403, "project_defaults_owner_only")
    assert HierarchyStore().get_project(pid).defaults == {}


@pytest.mark.asyncio
async def test_the_project_routes_neither_carry_nor_take_them(home) -> None:
    pid = _project()
    HierarchyStore().set_project_defaults(pid, {"effort": "low"}, by="you")
    async with TestClient(TestServer(_app())) as http:
        one = await (await http.get(f"/api/projects/{pid}")).json()
        listed = await (await http.get("/api/projects")).json()
        put = await http.put(f"/api/projects/{pid}", json={"defaults": {"effort": "high"}})
        made = await http.post("/api/projects", json={"name": "Taxes", "defaults": {}})
    assert "defaults" not in one
    assert all("defaults" not in p for p in listed["projects"])
    assert (put.status, made.status) == (400, 400)
    assert HierarchyStore().get_project(pid).defaults == {"effort": "low"}
    assert HierarchyStore().get_project_by_name("Taxes") is None
    with pytest.raises(ValueError, match="set_project_defaults alone"):
        HierarchyStore().update_project(pid, defaults={"effort": "high"})


def test_defaults_a_record_cannot_read_apply_none(home, caplog) -> None:
    pid = _project()
    record = home / "projects" / pid / "project.json"
    raw = json.loads(record.read_text(encoding="utf-8"))
    raw["defaults"] = {"permission_mode": "yolo", "effort": "low"}
    record.write_text(json.dumps(raw), encoding="utf-8")
    with caplog.at_level("WARNING"):
        assert HierarchyStore().get_project(pid).defaults == {}
    assert "its defaults cannot be read" in caplog.text
