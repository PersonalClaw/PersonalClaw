"""HTTP-level tests for the task API: project/task-list CRUD, ready, search,
bulk ops, repeatable reset, and the exit-criteria complete-gate."""

import json
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw.tasks import registry
from personalclaw.tasks.handlers import register_task_routes

pytestmark = pytest.mark.deep


@asynccontextmanager
async def _client(tmp_path):
    """A test client over the task routes with isolated filesystem stores."""
    registry._providers.clear()
    with (
        patch("personalclaw.tasks.native.config_dir", return_value=tmp_path),
        patch("personalclaw.tasks.hierarchy.config_dir", return_value=tmp_path),
    ):
        app = web.Application()
        register_task_routes(app)
        async with TestClient(TestServer(app)) as client:
            yield client
    registry._providers.clear()


# ── Projects ──


@pytest.mark.asyncio
async def test_default_projects_listed(tmp_path):
    async with _client(tmp_path) as client:
        resp = await client.get("/api/projects")
        assert resp.status == 200
        names = {p["name"] for p in (await resp.json())["projects"]}
        assert {"Personal", "Repeatable"} <= names


@pytest.mark.asyncio
async def test_project_create_get_update_delete(tmp_path):
    async with _client(tmp_path) as client:
        r = await client.post("/api/projects", json={"name": "Website"})
        assert r.status == 201
        pid = (await r.json())["id"]
        assert (await client.get(f"/api/projects/{pid}")).status == 200
        r = await client.put(f"/api/projects/{pid}", json={"name": "Site"})
        assert (await r.json())["name"] == "Site"
        assert (await client.delete(f"/api/projects/{pid}")).status == 200
        assert (await client.get(f"/api/projects/{pid}")).status == 404


@pytest.mark.asyncio
async def test_project_linked_lists_bound_loops_and_code(tmp_path):
    # The /linked endpoint surfaces the Goal Loops + Code projects scoped under a
    # project (the integration payoff). Seed one of each bound to the project.
    from personalclaw.loop import store as loop_store
    from personalclaw.loop.loop import Loop

    with patch("personalclaw.loop.files.config_dir", return_value=tmp_path):
        async with _client(tmp_path) as client:
            pid = (await (await client.post("/api/projects", json={"name": "Effort"})).json())["id"]
            loop_store.create(Loop(id="", kind="goal", name="Loopy", task="g" * 30, project_id=pid))
            loop_store.create(
                Loop(id="", kind="code", name="Codey", task="t" * 20, tasks_project_id=pid)
            )
            # an UNbound loop must NOT appear under this project
            loop_store.create(Loop(id="", kind="goal", name="Other", task="x" * 30))
            # a project-tied artifact surfaces under linked work too
            from personalclaw.artifacts import registry as art_reg
            from personalclaw.artifacts.native import NativeArtifactProvider

            prov = NativeArtifactProvider(root=tmp_path / "artifacts")
            prov.create(name="Spec", content="<p>x</p>", project_id=pid)
            # #639: a loop DELIVERABLE carries a `loop:<id>` tag and an empty
            # project_id (the convention predates the project stamp). It must
            # surface under the project that owns the loop — this was the one
            # artifact class guaranteed to exist and guaranteed not to show.
            own_loop_id = next(lp.id for lp in loop_store.list_all() if lp.project_id == pid)
            code_id = next(lp.id for lp in loop_store.list_all() if lp.tasks_project_id == pid)
            other_id = next(
                lp.id
                for lp in loop_store.list_all()
                if pid not in (lp.project_id, lp.tasks_project_id)
            )
            prov.create(name="Deliverable", content="x", tags=["loop", f"loop:{own_loop_id}"])
            prov.create(name="CodeOut", content="x", tags=[f"loop:{code_id}"])
            # ...and another loop's deliverable must NOT leak in.
            prov.create(name="ForeignDeliverable", content="x", tags=[f"loop:{other_id}"])
            # Belt-and-braces: stamped AND tagged must appear exactly once.
            prov.create(name="Both", content="x", project_id=pid, tags=[f"loop:{own_loop_id}"])
            with patch.object(art_reg, "get_provider", lambda name=None: prov):
                r = await client.get(f"/api/projects/{pid}/linked")
            assert r.status == 200
            body = await r.json()
            assert [e["name"] for e in body["loops"]] == ["Loopy"]
            assert [c["name"] for c in body["code"]] == ["Codey"]
            got = sorted(a["name"] for a in body["artifacts"])
            assert got == ["Both", "CodeOut", "Deliverable", "Spec"]
            # each row carries error_message so the FE can tell a genuine 'complete'
            # from a budget-exhausted finish ('Ended early') — present (None when unset).
            assert "error_message" in body["loops"][0] and "error_message" in body["code"][0]


@pytest.mark.asyncio
async def test_project_linked_missing_404(tmp_path):
    async with _client(tmp_path) as client:
        assert (await client.get("/api/projects/p-nope/linked")).status == 404


@pytest.mark.asyncio
async def test_project_delete_blocked_by_bound_work_unless_forced(tmp_path):
    # Deleting a project with bound Goal Loops / Code must 409 (would orphan live work
    # + rmtree its worktrees) — unless ?force=true.
    from personalclaw.loop import store as loop_store
    from personalclaw.loop.loop import Loop

    with patch("personalclaw.loop.files.config_dir", return_value=tmp_path):
        async with _client(tmp_path) as client:
            pid = (await (await client.post("/api/projects", json={"name": "Busy"})).json())["id"]
            lp = loop_store.create(
                Loop(id="", kind="goal", name="L", task="g" * 30, project_id=pid)
            )
            r = await client.delete(f"/api/projects/{pid}")
            assert r.status == 409
            body = await r.json()
            assert body["loops"] == 1 and body["code"] == 0
            # force deletes the project AND tears down the bound loop (no orphan with a
            # dangling project_id + leaked worktrees).
            assert (await client.delete(f"/api/projects/{pid}?force=true")).status == 200
            assert (await client.get(f"/api/projects/{pid}")).status == 404
            assert loop_store.get(lp.id) is None  # bound loop torn down, not orphaned


@pytest.mark.asyncio
async def test_project_delete_guard_counts_chats_and_force_unbinds_them(tmp_path):
    # Project-bound CHATS are first-class project work (surfaced in /linked), so the
    # delete-guard must count them too — and force-delete UNBINDS them (clears
    # project_id) rather than leaving them dangling at a gone project. Chats are the
    # user's conversations: detached, never deleted.
    class _FakeChat:
        def __init__(self, key, pid):
            self.key = key
            self.project_id = pid
            self._app = ""
            self.title = key

    async with _client(tmp_path) as client:
        # inject a state with a project-bound chat onto the app the test client serves
        chat = _FakeChat("chat-1-999", None)
        client.app["state"] = type("S", (), {"_sessions": {}})()
        pid = (await (await client.post("/api/projects", json={"name": "Chatty"})).json())["id"]
        chat.project_id = pid
        client.app["state"]._sessions["chat-1-999"] = chat
        # plain delete → 409 naming the bound chat
        r = await client.delete(f"/api/projects/{pid}")
        assert r.status == 409
        body = await r.json()
        assert body["chats"] == 1 and body["loops"] == 0 and body["code"] == 0
        # force → project deleted AND the chat unbound (kept, project_id cleared)
        assert (await client.delete(f"/api/projects/{pid}?force=true")).status == 200
        assert (await client.get(f"/api/projects/{pid}")).status == 404
        assert chat.project_id == ""  # unbound, not deleted
        assert "chat-1-999" in client.app["state"]._sessions  # conversation preserved


@pytest.mark.asyncio
async def test_project_delete_clean_when_no_bound_work(tmp_path):
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Free"})).json())["id"]
        assert (await client.delete(f"/api/projects/{pid}")).status == 200


@pytest.mark.asyncio
async def test_project_payload_includes_context_dir_and_counts(tmp_path):
    async with _client(tmp_path) as client:
        r = await client.post("/api/projects", json={"name": "Rich", "workspace_dir": "/tmp/repo"})
        body = await r.json()
        # S2 enrichment: context_dir path, workspace_dir round-trip, task-list count.
        assert body["workspace_dir"] == "/tmp/repo"
        assert body["context_dir"].endswith(f"/projects/{body['id']}/context")
        assert body["task_list_count"] == 0
        # add a list → the list endpoint reflects the count
        await client.post("/api/task-lists", json={"name": "L1", "project_id": body["id"]})
        projects = (await (await client.get("/api/projects")).json())["projects"]
        rich = next(p for p in projects if p["id"] == body["id"])
        assert rich["task_list_count"] == 1 and "context_dir" in rich


@pytest.mark.asyncio
async def test_project_duplicate_name_400(tmp_path):
    async with _client(tmp_path) as client:
        await client.post("/api/projects", json={"name": "Dup"})
        r = await client.post("/api/projects", json={"name": "Dup"})
        assert r.status == 400


@pytest.mark.asyncio
async def test_default_project_undeletable(tmp_path):
    async with _client(tmp_path) as client:
        projects = (await (await client.get("/api/projects")).json())["projects"]
        personal = next(p for p in projects if p["name"] == "Personal")
        assert (await client.delete(f"/api/projects/{personal['id']}")).status == 400


@pytest.mark.asyncio
async def test_default_project_rename_refused_no_duplicate(tmp_path):
    # Renaming a default must 400 and must NOT spawn a re-seeded duplicate (ensure_defaults
    # would otherwise re-create the missing name), while a non-name update still succeeds.
    async with _client(tmp_path) as client:
        projects = (await (await client.get("/api/projects")).json())["projects"]
        personal = next(p for p in projects if p["name"] == "Personal")
        r = await client.put(f"/api/projects/{personal['id']}", json={"name": "Renamed"})
        assert r.status == 400
        assert "cannot be renamed" in (await r.json())["error"]
        # A non-name update to the same default still writes.
        r = await client.put(f"/api/projects/{personal['id']}", json={"brief": "Catch-all"})
        assert r.status == 200 and (await r.json())["brief"] == "Catch-all"
        # Exactly one Personal — no duplicate default was seeded.
        after = (await (await client.get("/api/projects")).json())["projects"]
        assert len([p for p in after if p["name"] == "Personal"]) == 1


# ── Update: the allowlist + the workspace path gate ──


@pytest.mark.asyncio
async def test_project_update_refuses_sensitive_workspace_dir(tmp_path):
    # A bound workspace is the cwd for an unsandboxed worker, and a chat opened under the
    # project inherits it — so a credential dir must be refused on the SAME two helpers
    # the terminal endpoint uses, and the previous value must survive the refusal.
    async with _client(tmp_path) as client:
        pid = (
            await (
                await client.post(
                    "/api/projects", json={"name": "Bound", "workspace_dir": "/tmp/repo"}
                )
            ).json()
        )["id"]
        # ~/.ssh + ~/.aws are is_sensitive_path; a bare /tmp and /etc are is_system_path —
        # both helpers have to be consulted, as terminal.py and loop/validation.py do.
        for unsafe in (str(Path.home() / ".ssh"), str(Path.home() / ".aws"), "/etc", "/tmp"):
            r = await client.put(f"/api/projects/{pid}", json={"workspace_dir": unsafe})
            assert r.status == 403, unsafe
            assert "system or sensitive" in (await r.json())["error"]
            # NOT persisted — the refusal has to be a refusal, not a 403 after the write.
            stored = (await (await client.get(f"/api/projects/{pid}")).json())["workspace_dir"]
            assert stored == "/tmp/repo", unsafe
        # a safe dir still binds, and clearing the binding still works
        r = await client.put(f"/api/projects/{pid}", json={"workspace_dir": "/tmp/other"})
        assert r.status == 200 and (await r.json())["workspace_dir"] == "/tmp/other"
        r = await client.put(f"/api/projects/{pid}", json={"workspace_dir": ""})
        assert r.status == 200 and (await r.json())["workspace_dir"] == ""


@pytest.mark.asyncio
async def test_project_create_refuses_sensitive_workspace_dir(tmp_path):
    # Create binds the same field, so it carries the same gate — else the refused value
    # just moves to POST.
    async with _client(tmp_path) as client:
        r = await client.post(
            "/api/projects", json={"name": "Creds", "workspace_dir": str(Path.home() / ".ssh")}
        )
        assert r.status == 403
        names = {p["name"] for p in (await (await client.get("/api/projects")).json())["projects"]}
        assert "Creds" not in names


@pytest.mark.asyncio
async def test_project_update_rejects_unknown_and_reserved_keys(tmp_path):
    # Unknown keys are REPORTED, not dropped (a silent drop answers 200 for a write that
    # did not happen), and a key colliding with the store method's own parameters is a 400
    # naming the field — it used to reach the **kwargs splat as a bare 500.
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Strict"})).json())["id"]
        for key, value in (
            ("id", "p-hijack"),
            ("is_builtin", True),
            ("created_at", "1999-01-01T00:00:00Z"),
            ("nope", "x"),
            ("self", "x"),
            ("project_id", "x"),
        ):
            r = await client.put(f"/api/projects/{pid}", json={key: value})
            assert r.status == 400, key
            assert key in (await r.json())["error"], key
        # a rejected body changes NOTHING, and the legitimate fields still write
        read = await (await client.get(f"/api/projects/{pid}")).json()
        assert read["name"] == "Strict"
        r = await client.put(
            f"/api/projects/{pid}",
            json={
                "name": "Renamed",
                "name_locked": True,
                "status": "archived",
                "brief": "the why",
                "agent_instructions_template": "be brief",
                "workspace_dir": "/tmp/repo",
            },
            # The template is replaced whole, so the write names the revision it replaces.
            headers={"If-Match": read["revisions"]["agent_instructions_template"]},
        )
        assert r.status == 200
        body = await r.json()
        assert body["name"] == "Renamed" and body["name_locked"] is True
        assert body["status"] == "archived" and body["brief"] == "the why"
        assert body["agent_instructions_template"] == "be brief"
        assert body["workspace_dir"] == "/tmp/repo"


@pytest.mark.asyncio
async def test_task_list_update_rejects_unknown_and_reserved_keys(tmp_path):
    # Same splat, same shape: `list_id` collided with the store method's parameter.
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Holder"})).json())["id"]
        tl = await (
            await client.post("/api/task-lists", json={"name": "L", "project_id": pid})
        ).json()
        for key in ("self", "list_id", "id", "created_at", "nope"):
            r = await client.put(f"/api/task-lists/{tl['id']}", json={key: "x"})
            assert r.status == 400, key
            assert key in (await r.json())["error"], key
        assert (await (await client.get(f"/api/task-lists/{tl['id']}")).json())["name"] == "L"
        r = await client.put(
            f"/api/task-lists/{tl['id']}",
            json={"name": "Renamed", "project_id": pid, "agent_instructions_template": "go"},
        )
        assert r.status == 200
        body = await r.json()
        assert body["name"] == "Renamed" and body["agent_instructions_template"] == "go"


# ── Task lists ──


@pytest.mark.asyncio
async def test_task_list_routes_to_personal_by_default(tmp_path):
    async with _client(tmp_path) as client:
        tl = await (await client.post("/api/task-lists", json={"name": "Misc"})).json()
        projects = (await (await client.get("/api/projects")).json())["projects"]
        personal = next(p for p in projects if p["name"] == "Personal")
        assert tl["project_id"] == personal["id"]


@pytest.mark.asyncio
async def test_task_list_under_project_and_filter(tmp_path):
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "P"})).json())["id"]
        await client.post("/api/task-lists", json={"name": "L1", "project_id": pid})
        await client.post("/api/task-lists", json={"name": "L2", "project_id": pid})
        r = await client.get(f"/api/task-lists?project_id={pid}")
        assert len((await r.json())["task_lists"]) == 2


# ── Create: project_id → find-or-create "General" list ──


@pytest.mark.asyncio
async def test_create_with_project_id_attaches_general_list(tmp_path):
    # A task created with a project choice but no explicit list must land on
    # that project's "General" list (created on demand) so the project label
    # sticks; a second create reuses the same list. An explicit task_list_id
    # always wins over project_id.
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Proj"})).json())["id"]
        t1 = await (await client.post("/api/tasks", json={"title": "T1", "project_id": pid})).json()
        assert t1["project"] == "Proj"
        assert t1["task_list_id"]
        t2 = await (await client.post("/api/tasks", json={"title": "T2", "project_id": pid})).json()
        assert t2["task_list_id"] == t1["task_list_id"]
        lists = await (await client.get(f"/api/task-lists?project_id={pid}")).json()
        assert [tl["name"] for tl in lists["task_lists"]] == ["General"]
        named = await (
            await client.post("/api/task-lists", json={"name": "Named", "project_id": pid})
        ).json()
        t3 = await (
            await client.post(
                "/api/tasks", json={"title": "T3", "project_id": pid, "task_list_id": named["id"]}
            )
        ).json()
        assert t3["task_list_id"] == named["id"]


# ── Create: non-string title guard (#774) ──


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", [12345, True, 1.5, [1], {"nested": "obj"}, None])
async def test_non_string_title_is_400_not_500(tmp_path, shape):
    """`body.get("title", "").strip()` raised AttributeError on every non-string
    title — a 500 for what is plainly a client bug (same class as the comment-body
    guard). A coerced-but-truthy value (e.g. str(12345)) must NOT be accepted as a
    title either: it falls through to the emptiness guard and 400s without creating
    a task."""
    async with _client(tmp_path) as client:
        r = await client.post("/api/tasks", json={"title": shape})
        assert r.status == 400
        assert (await r.json())["error"] == "title required"
        # Refused means nothing was written — not a task titled "12345"/"None".
        assert (await (await client.get("/api/tasks")).json())["total"] == 0


# ── Ready / search ──


@pytest.mark.asyncio
async def test_ready_excludes_blocked_then_includes_after_done(tmp_path):
    async with _client(tmp_path) as client:
        a = await (await client.post("/api/tasks", json={"title": "A"})).json()
        b = await (
            await client.post(
                "/api/tasks",
                json={
                    "title": "B",
                    "dependencies": [{"depends_on_task_id": a["id"], "dependency_type": "BLOCKS"}],
                },
            )
        ).json()
        ready_ids = {
            t["id"] for t in (await (await client.get("/api/tasks/ready")).json())["tasks"]
        }
        assert a["id"] in ready_ids
        assert b["id"] not in ready_ids
        await client.put(f"/api/tasks/{a['id']}", json={"status": "done"})
        ready_ids = {
            t["id"] for t in (await (await client.get("/api/tasks/ready")).json())["tasks"]
        }
        assert b["id"] in ready_ids


@pytest.mark.asyncio
async def test_search_query_and_priority_filter(tmp_path):
    async with _client(tmp_path) as client:
        await client.post(
            "/api/tasks", json={"title": "Migrate database schema", "priority": "critical"}
        )
        await client.post("/api/tasks", json={"title": "Write docs", "priority": "low"})
        body = await (await client.post("/api/tasks/search", json={"query": "database"})).json()
        assert body["total"] == 1
        body = await (
            await client.post("/api/tasks/search", json={"priority": ["critical"]})
        ).json()
        assert body["total"] == 1
        assert body["tasks"][0]["priority"] == "critical"


# ── Comment count (surfaced for the comment badge) ──


@pytest.mark.asyncio
async def test_comment_count_in_list_and_get(tmp_path):
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "Has comments"})).json()
        # no comments yet → 0
        listed = await (await client.get("/api/tasks")).json()
        assert listed["tasks"][0]["comment_count"] == 0
        assert (await (await client.get(f"/api/tasks/{t['id']}")).json())["comment_count"] == 0
        # add two comments → count reflects them in both list and single-get
        await client.post(f"/api/tasks/{t['id']}/comments", json={"body": "one"})
        await client.post(f"/api/tasks/{t['id']}/comments", json={"body": "two"})
        listed = await (await client.get("/api/tasks")).json()
        assert listed["tasks"][0]["comment_count"] == 2
        assert (await (await client.get(f"/api/tasks/{t['id']}")).json())["comment_count"] == 2


# ── Comment attribution + deletion (#554) ──
#
# The endpoint used to pass the caller's `author` string straight to the store, so any
# authenticated client could sign a comment as anyone, and there was no DELETE to take
# a forged one back. These assert stored state, not just status codes.


def _comments_on_disk(tmp_path, task_id):
    """The comment sidecar as persisted — the store, not the response echo."""
    f = tmp_path / "tasks" / f"_comments_{task_id}.json"
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else []


@pytest.mark.asyncio
async def test_comment_author_is_server_derived_not_caller_supplied(tmp_path):
    """The whole point of #554: the stored author is the server's handle."""
    with patch("personalclaw.tasks.handlers._owner_username", return_value="keyur-golani"):
        async with _client(tmp_path) as client:
            t = await (await client.post("/api/tasks", json={"title": "T"})).json()
            r = await client.post(f"/api/tasks/{t['id']}/comments", json={"body": "mine"})
            assert r.status == 201
            assert (await r.json())["author"] == "keyur-golani"
            stored = _comments_on_disk(tmp_path, t["id"])
            assert [c["author"] for c in stored] == ["keyur-golani"]


@pytest.mark.asyncio
async def test_supplied_comment_author_is_refused_and_stores_nothing(tmp_path):
    """A body-supplied author is rejected outright rather than silently dropped: a 201
    that stored a different author than asked would tell a forging client it worked."""
    with patch("personalclaw.tasks.handlers._owner_username", return_value="keyur-golani"):
        async with _client(tmp_path) as client:
            t = await (await client.post("/api/tasks", json={"title": "T"})).json()
            r = await client.post(
                f"/api/tasks/{t['id']}/comments",
                json={"body": "looks good", "author": "Keyur Golani <keyur@example.com>"},
            )
            assert r.status == 400
            assert "author" in (await r.json())["error"]
            # Refused means nothing was written — not "written under a different name".
            assert _comments_on_disk(tmp_path, t["id"]) == []


@pytest.mark.asyncio
async def test_supplied_comment_author_refused_even_when_it_matches_the_owner(tmp_path):
    """The field is refused on principle. Accepting the ones that happen to match would
    make the endpoint's contract depend on the current username."""
    with patch("personalclaw.tasks.handlers._owner_username", return_value="keyur-golani"):
        async with _client(tmp_path) as client:
            t = await (await client.post("/api/tasks", json={"title": "T"})).json()
            r = await client.post(
                f"/api/tasks/{t['id']}/comments",
                json={"body": "hi", "author": "keyur-golani"},
            )
            assert r.status == 400
            assert _comments_on_disk(tmp_path, t["id"]) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", [42, {}, [], True, 1.5, {"nested": "obj"}])
async def test_non_string_comment_body_is_400_not_500(tmp_path, shape):
    """`body.get("body", "").strip()` raised AttributeError on every non-string —
    a 500 for what is plainly a client bug (same class as #591/#441)."""
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "T"})).json()
        r = await client.post(f"/api/tasks/{t['id']}/comments", json={"body": shape})
        assert r.status == 400
        assert "string" in (await r.json())["error"]
        assert _comments_on_disk(tmp_path, t["id"]) == []


@pytest.mark.asyncio
async def test_null_and_absent_comment_body_stay_400_body_required(tmp_path):
    """null/absent are legitimately "you forgot the body", not a type error — they must
    keep reaching the emptiness guard rather than being swallowed by the shape check."""
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "T"})).json()
        for payload in ({"body": None}, {}, {"body": "   "}):
            r = await client.post(f"/api/tasks/{t['id']}/comments", json=payload)
            assert r.status == 400
            assert (await r.json())["error"] == "body required"


@pytest.mark.asyncio
async def test_non_object_comment_body_is_400(tmp_path):
    """A top-level array/scalar has no .get() at all."""
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "T"})).json()
        for payload in ([1, 2, 3], "hello", 5):
            r = await client.post(f"/api/tasks/{t['id']}/comments", json=payload)
            assert r.status == 400


@pytest.mark.asyncio
async def test_comment_delete_removes_it_from_the_store(tmp_path):
    """DELETE is the recoverability half: without it a bad comment was permanent
    through the API and only removable by hand-editing the sidecar."""
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "T"})).json()
        first = await (
            await client.post(f"/api/tasks/{t['id']}/comments", json={"body": "keep me"})
        ).json()
        doomed = await (
            await client.post(f"/api/tasks/{t['id']}/comments", json={"body": "delete me"})
        ).json()
        r = await client.delete(f"/api/tasks/{t['id']}/comments/{doomed['id']}")
        assert r.status == 200
        assert (await r.json()) == {"ok": True, "id": doomed["id"]}
        # Gone from the store, and the sibling survived.
        stored = _comments_on_disk(tmp_path, t["id"])
        assert [c["id"] for c in stored] == [first["id"]]
        listed = (await (await client.get(f"/api/tasks/{t['id']}/comments")).json())["comments"]
        assert [c["body"] for c in listed] == ["keep me"]
        # And the derived badge count follows.
        assert (await (await client.get(f"/api/tasks/{t['id']}")).json())["comment_count"] == 1


@pytest.mark.asyncio
async def test_comment_delete_unknown_id_is_404(tmp_path):
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "T"})).json()
        await client.post(f"/api/tasks/{t['id']}/comments", json={"body": "one"})
        r = await client.delete(f"/api/tasks/{t['id']}/comments/c-nope")
        assert r.status == 404
        # A HANDLED 404, not aiohttp's unrouted text/plain one — an absent route also
        # answers 404, so status alone cannot tell "no such comment" from "no such
        # endpoint" (which is exactly the pre-fix state this asserts against).
        assert (await r.json()) == {"error": "not found"}
        # A miss must not take the real comment with it.
        assert len(_comments_on_disk(tmp_path, t["id"])) == 1


@pytest.mark.asyncio
async def test_comment_delete_unknown_task_is_404(tmp_path):
    async with _client(tmp_path) as client:
        r = await client.delete("/api/tasks/t-nope/comments/c-nope")
        assert r.status == 404
        assert (await r.json()) == {"error": "not found"}


@pytest.mark.asyncio
async def test_comment_delete_is_not_captured_by_the_task_id_matcher(tmp_path):
    """The new route sits under the dynamic /{task_id} prefix; assert aiohttp resolves
    it rather than treating "comments" as a task id (the ordering trap this file's
    register_task_routes comment warns about)."""
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "T"})).json()
        c = await (await client.post(f"/api/tasks/{t['id']}/comments", json={"body": "x"})).json()
        assert (await client.delete(f"/api/tasks/{t['id']}/comments/{c['id']}")).status == 200
        # The task itself is untouched by a comment delete.
        assert (await client.get(f"/api/tasks/{t['id']}")).status == 200


# ── Bulk ──


@pytest.mark.asyncio
async def test_bulk_create(tmp_path):
    async with _client(tmp_path) as client:
        body = await (
            await client.post(
                "/api/tasks/bulk", json={"op": "create", "items": [{"title": "A"}, {"title": "B"}]}
            )
        ).json()
        assert body["succeeded"] == 2
        assert (await (await client.get("/api/tasks")).json())["total"] == 2


@pytest.mark.asyncio
async def test_bulk_validate_all_aborts(tmp_path):
    async with _client(tmp_path) as client:
        r = await client.post(
            "/api/tasks/bulk", json={"op": "create", "items": [{"title": "A"}, {"title": ""}]}
        )
        assert r.status == 400
        assert (await (await client.get("/api/tasks")).json())["total"] == 0


# ── Repeatable reset ──


@pytest.mark.asyncio
async def test_reset_requires_repeatable_project(tmp_path):
    async with _client(tmp_path) as client:
        tl = await (await client.post("/api/task-lists", json={"name": "L"})).json()
        # Send the confirm, so this still tests the REPEATABLE guard rather than passing on
        # the confirm gate added in #604 — a 400 from the wrong check is a vacuous pass.
        r = await client.post(f"/api/task-lists/{tl['id']}/reset", json={"confirm": True})
        assert r.status == 400
        assert "Repeatable" in (await r.text())


@pytest.mark.asyncio
async def test_reset_repeatable_list(tmp_path):
    async with _client(tmp_path) as client:
        tl = await (
            await client.post("/api/task-lists", json={"name": "Weekly", "repeatable": True})
        ).json()
        t = await (
            await client.post("/api/tasks", json={"title": "step", "task_list_id": tl["id"]})
        ).json()
        await client.put(f"/api/tasks/{t['id']}", json={"status": "done"})
        # `confirm: true` is required by the route (#604) — reset wipes execution_notes.
        r = await client.post(f"/api/task-lists/{tl['id']}/reset", json={"confirm": True})
        assert r.status == 200
        reloaded = await (await client.get(f"/api/tasks/{t['id']}")).json()
        assert reloaded["status"] == "open"


@pytest.mark.asyncio
async def test_reset_blocked_when_incomplete(tmp_path):
    async with _client(tmp_path) as client:
        tl = await (
            await client.post("/api/task-lists", json={"name": "Weekly", "repeatable": True})
        ).json()
        await client.post("/api/tasks", json={"title": "step", "task_list_id": tl["id"]})
        assert (await client.post(f"/api/task-lists/{tl['id']}/reset", json={})).status == 400


# ── Exit-criteria complete gate ──


@pytest.mark.asyncio
async def test_done_blocked_by_incomplete_criteria(tmp_path):
    async with _client(tmp_path) as client:
        t = await (
            await client.post(
                "/api/tasks",
                json={
                    "title": "Ship",
                    "exit_criteria": [{"description": "tests pass", "met": False}],
                },
            )
        ).json()
        r = await client.put(f"/api/tasks/{t['id']}", json={"status": "done"})
        assert r.status == 400
        assert "exit criteria" in (await r.json())["error"]


@pytest.mark.asyncio
async def test_invalid_status_is_400_not_silent_noop(tmp_path):
    """PUT with a bad status ("completed" is the natural guess — the board column
    is even labeled Completed) must 400 with the valid set named, not 200 with the
    task silently unchanged."""
    async with _client(tmp_path) as client:
        t = await (await client.post("/api/tasks", json={"title": "A"})).json()
        r = await client.put(f"/api/tasks/{t['id']}", json={"status": "completed"})
        assert r.status == 400
        err = (await r.json())["error"]
        assert "completed" in err and "done" in err  # names the fix
        # And the task is untouched.
        got = await (await client.get(f"/api/tasks/{t['id']}")).json()
        assert got["status"] == "open"


# ── project_id resolves on BOTH write paths (issue 2142) ──────────────────────


@pytest.mark.asyncio
async def test_picking_a_project_while_EDITING_moves_the_task(tmp_path):
    """🔴 issue 2142. `PUT /api/tasks/{id}` dropped `project_id` on the floor.

    A task's `project` label derives solely from its task list, so a `project_id` with no
    `task_list_id` has to be resolved into one. `_attach_project_general_list` does that and was
    called by the create handler only — so `project_id` reached `update_task`, which has no such
    field, and the edit answered **200 having changed nothing**. The dropdown reverted on the next
    load, with no indication at any point.

    `TaskForm.draftToPayload` is shared by the create page and the detail page, so the identical
    payload worked on one surface and was a no-op on the other.
    """
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Website"})).json())["id"]
        task_id = (await (await client.post("/api/tasks", json={"title": "t"})).json())["id"]

        r = await client.put(f"/api/tasks/{task_id}", json={"title": "t", "project_id": pid})
        assert r.status == 200

        # The task now belongs to a list under that project — which is what "in the project" MEANS
        # here. Asserting on the returned `task_list_id` rather than a label, because the label is
        # derived and could agree while the row did not move.
        lists = (await (await client.get(f"/api/task-lists?project_id={pid}")).json())["task_lists"]
        assert [tl["name"] for tl in lists] == ["General"]
        assert (await r.json())["task_list_id"] == lists[0]["id"]


@pytest.mark.asyncio
async def test_the_two_write_paths_resolve_a_project_IDENTICALLY(tmp_path):
    """The rail. One shared form payload, two endpoints — they must agree.

    This is the third instance of that shape I have hit (the trigger form's dropped fields, the
    knowledge second write path, this), so the assertion is not "update works" but "update does
    what create does", derived by running the same body through both.
    """
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Website"})).json())["id"]
        body = {"title": "shared payload", "task_list_id": "", "project_id": pid}

        created = await (await client.post("/api/tasks", json=dict(body))).json()
        other_id = (await (await client.post("/api/tasks", json={"title": "x"})).json())["id"]
        updated = await (await client.put(f"/api/tasks/{other_id}", json=dict(body))).json()

        assert created["task_list_id"], "create stopped resolving the project"
        assert updated["task_list_id"] == created["task_list_id"]


@pytest.mark.asyncio
async def test_an_explicit_task_list_WINS_over_project_id(tmp_path):
    """🪤 The floor. "Resolve the project" one step too far would overwrite a list the user picked
    deliberately, which is a worse bug than the one being fixed — it would move tasks."""
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Website"})).json())["id"]
        chosen = await (
            await client.post("/api/task-lists", json={"name": "Backlog", "project_id": pid})
        ).json()
        task_id = (await (await client.post("/api/tasks", json={"title": "t"})).json())["id"]

        r = await client.put(
            f"/api/tasks/{task_id}",
            json={"title": "t", "task_list_id": chosen["id"], "project_id": pid},
        )
        assert (await r.json())["task_list_id"] == chosen["id"]
        # And no "General" list was conjured on the side.
        lists = (await (await client.get(f"/api/task-lists?project_id={pid}")).json())["task_lists"]
        assert [tl["name"] for tl in lists] == ["Backlog"]


@pytest.mark.asyncio
async def test_an_EMPTY_task_list_id_still_resolves_the_project(tmp_path):
    """The form always sends the key, so `task_list_id: ""` is the live case, not an edge one.

    It worked before only because `""` is falsy — luck rather than intent. The guard now states the
    rule ("an explicitly empty list means no list chosen"), and this pins it so a later
    `if "task_list_id" in body` refactor cannot invert it silently.
    """
    async with _client(tmp_path) as client:
        pid = (await (await client.post("/api/projects", json={"name": "Website"})).json())["id"]
        task_id = (await (await client.post("/api/tasks", json={"title": "t"})).json())["id"]
        r = await client.put(
            f"/api/tasks/{task_id}", json={"title": "t", "task_list_id": "  ", "project_id": pid}
        )
        assert (await r.json())["task_list_id"], "a blank list defeated the project resolution"


@pytest.mark.asyncio
async def test_a_task_without_a_project_id_is_left_alone(tmp_path):
    """The other floor: the resolution must be a no-op for every edit that does not mention a
    project, which is nearly all of them."""
    async with _client(tmp_path) as client:
        task_id = (await (await client.post("/api/tasks", json={"title": "t"})).json())["id"]
        r = await client.put(f"/api/tasks/{task_id}", json={"title": "renamed"})
        body = await r.json()
        assert body["title"] == "renamed"
        assert not body["task_list_id"]
