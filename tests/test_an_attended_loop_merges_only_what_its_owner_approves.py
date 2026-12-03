"""An Attended code loop merges a task's work into its owner's branch only once they approve it,
and every commit a loop makes carries the owner's own configured git identity.

Measured on an Attended Code loop working in parallel: it committed three task commits and two
merge commits straight into its owner's ``main``, with no approval card and no notice, and the
merges were authored "PersonalClaw <code@personalclaw.local>" — an identity of the product's own,
which would have gone out with their next push. Afterwards the working tree was clean, so nothing
on the page was left to review.

Now an Attended loop's finished work waits, committed on its own branch as git is configured to
commit there, and the loop pauses with a review of it (each task's branch, its commits and its
diff); the scheduler merges it at the commit its owner approved. An Unattended loop merges as each
task finishes, also under the owner's identity. With no identity configured the loop asks for one
instead of inventing one. Every merge is recorded for the loop's page.

Driven against real git repositories and worktrees.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import source_index
from a_code_loops_git_runs_off_the_gateways_loop_shared import (  # noqa: F401
    _held,
    _when,
    hold,
)
from aiohttp import web
from aiohttp.test_utils import make_mocked_request

from personalclaw.loop import files as loop_files
from personalclaw.loop import kinds, store, worktree
from personalclaw.loop.loop import Loop, LoopStatus
from personalclaw.loop.manager import session_key, task_session_key

pytestmark = [
    pytest.mark.skipif(shutil.which("git") is None, reason="git not installed"),
    pytest.mark.security,
    pytest.mark.deep,
]

OWNER = ("Ada Example", "ada@example.com")
TASK = "t-0a1b2c3d"
#: A second finished task, queued after :data:`TASK`.
OTHER = "t-4e5f6a7b"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("personalclaw.loop.files.config_dir", lambda: tmp_path / "home")
    monkeypatch.setattr("personalclaw.tasks.hierarchy.config_dir", lambda: tmp_path / "home")
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path / "home")
    # git as the owner's machine has it, with no machine-wide settings and no global identity of
    # the test runner's: the repository's own settings are all there is.
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty.gitconfig"))
    monkeypatch.setenv("HOME", str(tmp_path / "owner"))
    # …and no identity in the environment either (the suite sets one for every test), so a
    # commit made here carries the name it was made with.
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(var, raising=False)
    kinds.ensure_loaded()
    return tmp_path


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _repo(tmp_path: Path, *, identity: bool = True) -> Path:
    """The owner's codebase: one commit on ``main``, and (when *identity*) their name and email
    configured in it the way they would set them."""
    repo = tmp_path / "feedsmith"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "digest.py").write_text("TITLE = 'Q&A'\n")
    _git(repo, "add", "digest.py")
    _git(
        repo,
        "-c",
        "user.name=Ada Example",
        "-c",
        "user.email=ada@example.com",
        "commit",
        "-qm",
        "first",
    )
    if identity:
        _git(repo, "config", "user.name", OWNER[0])
        _git(repo, "config", "user.email", OWNER[1])
    return repo


def _loop(repo: Path, *, attended: bool, queued: tuple[str, ...] = (TASK,)) -> Loop:
    loop = store.create(
        Loop(
            id="",
            name="Digest titles",
            kind="code",
            task="stop escaping digest titles twice",
            attended=attended,
            workspace_dir=str(repo),
            plan=[{"stage": "implementation", "title": "Fix"}],
            kind_config={"entry_stage": "implementation", "queued_task_ids": list(queued)},
        )
    )
    store.update_status(loop.id, LoopStatus.RUNNING)
    return store.get(loop.id)


def _finished_task_worktree(repo: Path) -> Path:
    """A task worker's checkout after it finished: its edit is there, not yet committed."""
    path = Path(worktree.add_worktree(str(repo), TASK))
    (path / "digest.py").write_text("TITLE = 'Q&A'  # escaped once, by the template\n")
    return path


class _Ctx:
    def __init__(self):
        self.state = SimpleNamespace(_sessions={})
        self.svc = SimpleNamespace(get_by_session=lambda _k: None, list_all=lambda: [])
        self.events: list[str] = []

    def publish(self, _loop_id, event, _data=None):
        self.events.append(event)


@pytest.fixture
def code(monkeypatch):
    """The code kind, with its task store answering that the task is done, and none of another
    test's approvals."""
    strat = kinds.get("code")
    monkeypatch.setattr(strat, "_merge_approvals", {})

    async def _done(_tid):
        return SimpleNamespace(id=TASK, title="Escape titles once", status="done")

    monkeypatch.setattr(strat, "_get_task", _done)
    return strat


def _schedule(strat, loop: Loop, ctx: _Ctx) -> bool:
    """One pass of the code kind's scheduler, as the watchdog asks it every poll."""
    return asyncio.get_event_loop().run_until_complete(strat.schedule(store.get(loop.id), ctx))


def _authors(repo: Path, rev_range: str) -> set[str]:
    return set(_git(repo, "log", "--format=%an <%ae>|%cn <%ce>", rev_range).splitlines())


# ── Attended: nothing lands on the owner's branch until they approve it ──────────────────


def test_an_attended_loops_finished_work_waits_for_its_owner(tmp_path, code):
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    _finished_task_worktree(repo)
    before = _git(repo, "rev-parse", "main")
    ctx = _Ctx()

    paused = _schedule(code, loop, ctx)

    assert paused is True and store.get(loop.id).status == "needs_input"
    assert _git(repo, "rev-parse", "main") == before, "the loop put work on main unasked"
    asked = loop_files.pending_question(loop.id)
    assert asked and asked["merge"]["into"] == "main", asked
    (waiting,) = asked["merge"]["tasks"]
    assert (waiting["task_id"], waiting["title"]) == (TASK, "Escape titles once")
    assert waiting["tip"] == worktree.branch_tip(str(repo), TASK)
    assert "ready to merge into main" in asked["question"]
    # Its work was committed on its own branch, under the owner's own name, so the review shows
    # exactly what would land.
    assert _authors(repo, f"main..{worktree.branch_name(TASK)}") == {
        "Ada Example <ada@example.com>|Ada Example <ada@example.com>"
    }
    review = worktree.merge_review(str(repo), [TASK])
    assert "escaped once, by the template" in review["tasks"][0]["diff"]
    assert ctx.events == ["needs_input"]
    assert loop_files.get_merges(loop.id) == []


def test_the_owners_approval_merges_the_work_under_their_name(tmp_path, code):
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    _finished_task_worktree(repo)
    ctx = _Ctx()
    _schedule(code, loop, ctx)
    tip = worktree.branch_tip(str(repo), TASK)

    # What the review page's Merge does: the approval at the commit it showed, then Resume.
    code.approve_merge(loop.id, {TASK: tip})
    loop_files.clear_question(loop.id)
    store.update_status(loop.id, LoopStatus.RUNNING)
    _schedule(code, loop, ctx)

    assert _git(repo, "merge-base", "--is-ancestor", tip, "main") == ""
    assert "escaped once" in (repo / "digest.py").read_text()
    assert not worktree.branch_exists(str(repo), TASK)
    assert all(
        a == "Ada Example <ada@example.com>|Ada Example <ada@example.com>"
        for a in _authors(repo, "main~1..main")
    ), _authors(repo, "main~1..main")
    (merged,) = loop_files.get_merges(loop.id)
    assert (merged["task_id"], merged["into"], merged["by"]) == (TASK, "main", "you")
    assert merged["head"] == _git(repo, "rev-parse", "main")
    assert merged["commits"] and merged["commits"][0].endswith(f"task {TASK}: work")


def test_work_that_moved_after_the_review_is_not_merged_on_its_approval(tmp_path, code):
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    path = _finished_task_worktree(repo)
    ctx = _Ctx()
    _schedule(code, loop, ctx)
    reviewed = worktree.branch_tip(str(repo), TASK)
    # The branch moves after the owner looked at it.
    (path / "extra.py").write_text("x = 1\n")
    _git(path, "add", "extra.py")
    _git(
        path,
        "-c",
        "user.name=Ada Example",
        "-c",
        "user.email=ada@example.com",
        "commit",
        "-qm",
        "more",
    )
    before = _git(repo, "rev-parse", "main")

    code.approve_merge(loop.id, {TASK: reviewed})
    loop_files.clear_question(loop.id)
    store.update_status(loop.id, LoopStatus.RUNNING)
    paused = _schedule(code, loop, ctx)

    assert paused is True and _git(repo, "rev-parse", "main") == before
    assert loop_files.pending_question(loop.id)["merge"]["tasks"][0]["tip"] != reviewed


def test_an_attended_loop_with_finished_work_waiting_starts_nothing_on_top_of_it(
    tmp_path, code, monkeypatch
):
    from personalclaw.loop import tasks_link

    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    _finished_task_worktree(repo)
    started: list[str] = []

    async def _ready(_loop, _stage):
        return [SimpleNamespace(id="t-11111111", title="Next", action_plan=[], description="")]

    async def _spawn(*_a, **_k):
        started.append("t-11111111")

    monkeypatch.setattr(tasks_link, "ready_queued_tasks", _ready)
    monkeypatch.setattr("personalclaw.loop.manager.spawn_task_worker", _spawn)

    _schedule(code, loop, _Ctx())

    assert started == [], "a task was cut from a branch that lacks the work waiting on it"


# ── Unattended: merged as each task finishes, under the owner's name ─────────────────────


def test_an_unattended_loop_merges_by_itself_under_the_owners_name(tmp_path, code):
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=False)
    _finished_task_worktree(repo)

    paused = _schedule(code, loop, _Ctx())

    assert paused is False and store.get(loop.id).status == "running"
    assert "escaped once" in (repo / "digest.py").read_text()
    assert all(
        a == "Ada Example <ada@example.com>|Ada Example <ada@example.com>"
        for a in _authors(repo, "main~1..main")
    ), _authors(repo, "main~1..main")
    assert "personalclaw" not in _git(repo, "log", "--format=%an %ae %cn %ce").lower()
    (merged,) = loop_files.get_merges(loop.id)
    assert merged["by"] == "the loop"


# ── no identity: asked for, never invented ───────────────────────────────────────────────


@pytest.mark.parametrize("attended", [True, False])
def test_with_no_identity_configured_the_loop_asks_for_one(tmp_path, code, attended):
    repo = _repo(tmp_path, identity=False)
    loop = _loop(repo, attended=attended)
    _finished_task_worktree(repo)
    before = _git(repo, "rev-parse", "main")

    paused = _schedule(code, loop, _Ctx())

    assert paused is True and store.get(loop.id).status == "needs_input"
    assert _git(repo, "rev-parse", "main") == before
    assert worktree.branch_tip(str(repo), TASK) == before, "a commit was made with no identity"
    question = loop_files.pending_question(loop.id)["question"]
    assert "git config user.name" in question and str(repo) in question


def _owner_named_in_personalclaw(tmp_path: Path) -> None:
    """The owner's name as Settings → Account keeps it: a name, with no email to commit as."""
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(json.dumps({"dashboard": {"user_name": "Ada Example"}}))


@pytest.mark.parametrize("attended", [True, False])
def test_a_code_loop_whose_repository_has_no_identity_does_not_start(
    tmp_path, attended, monkeypatch
):
    """Measured: in a repository with no ``user.name``, a loop's worker made every commit as
    ``git -c user.name=… -c user.email=…`` of an identity it made up. A loop whose repository has
    no identity to commit as stops before any worker runs, and says how to set one; the name
    PersonalClaw knows the owner by is not one (it has no email), so it is not used."""
    from personalclaw.dashboard.handlers import loop_routes

    repo = _repo(tmp_path, identity=False)
    _owner_named_in_personalclaw(tmp_path)
    loop = store.create(
        Loop(
            id="",
            name="Readme",
            kind="code",
            task="tidy the README",
            attended=attended,
            workspace_dir=str(repo),
            plan=[{"stage": "implementation", "title": "Tidy"}],
            kind_config={"entry_stage": "implementation", "project_kind": "brownfield"},
        )
    )
    reason = kinds.get("code").launch_blocker(loop)
    assert reason and "git config user.name" in reason and str(repo) in reason, reason

    started: list[str] = []

    async def _start(_state, _svc, cid):
        started.append(cid)

    monkeypatch.setattr(loop_routes.manager, "start", _start)
    app = web.Application()
    app["state"] = SimpleNamespace()
    resp = asyncio.get_event_loop().run_until_complete(
        loop_routes.api_loop_action(_req(app, "PATCH", "/l", cid=loop.id, body={"action": "start"}))
    )
    assert resp.status == 422 and b"git config user.name" in resp.body, resp.body
    assert started == []

    # The control: once git has a name and email there, the loop starts.
    _git(repo, "config", "user.name", OWNER[0])
    _git(repo, "config", "user.email", OWNER[1])
    assert kinds.get("code").launch_blocker(store.get(loop.id)) is None


def test_a_running_loop_whose_repository_has_no_identity_stops_before_its_worker_commits(
    tmp_path, code
):
    """A stage worker commits in the workspace itself, with no worktree and no merge of the
    scheduler's in between, so the scheduler asks before that worker's next cycle: the loop
    pauses for its owner instead of leaving the worker to commit as someone."""
    repo = _repo(tmp_path, identity=False)
    loop = store.create(
        Loop(
            id="",
            name="Readme",
            kind="code",
            task="tidy the README",
            attended=True,
            workspace_dir=str(repo),
            plan=[{"stage": "implementation", "title": "Tidy"}],
            kind_config={"entry_stage": "implementation"},
        )
    )
    store.update_status(loop.id, LoopStatus.RUNNING)
    before = _git(repo, "rev-parse", "main")

    paused = asyncio.get_event_loop().run_until_complete(code.schedule(store.get(loop.id), _Ctx()))

    assert paused is True and store.get(loop.id).status == "needs_input"
    assert "git config user.name" in loop_files.pending_question(loop.id)["question"]
    assert _git(repo, "rev-parse", "main") == before

    # The control: with an identity there, the scheduler lets the stage worker carry on.
    _git(repo, "config", "user.name", OWNER[0])
    _git(repo, "config", "user.email", OWNER[1])
    loop_files.clear_question(loop.id)
    store.update_status(loop.id, LoopStatus.RUNNING)
    assert (
        asyncio.get_event_loop().run_until_complete(code.schedule(store.get(loop.id), _Ctx()))
        is False
    )


@pytest.mark.parametrize("attended", [True, False])
def test_work_a_worker_committed_under_another_name_is_not_merged(tmp_path, code, attended):
    """Whatever a worker does, nothing a loop merges into its owner's branch carries a name
    other than theirs: a task whose branch holds a commit made as someone else is not merged,
    or put up for merging, and the loop says which commits and whose name they carry."""
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=attended)
    path = _finished_task_worktree(repo)
    _git(path, "add", "digest.py")
    _git(
        path,
        "-c",
        "user.name=Loop Worker",
        "-c",
        "user.email=worker@example.invalid",
        "commit",
        "-qm",
        "escape titles once",
    )
    before = _git(repo, "rev-parse", "main")

    paused = _schedule(code, loop, _Ctx())

    assert paused is True and store.get(loop.id).status == "needs_input"
    assert _git(repo, "rev-parse", "main") == before
    asked = loop_files.pending_question(loop.id)
    assert "merge" not in asked, "work under another name was put up for merging"
    assert "Loop Worker <worker@example.invalid>" in asked["question"]
    assert "Ada Example <ada@example.com>" in asked["question"]
    assert loop_files.get_merges(loop.id) == []


def test_the_first_commit_of_an_empty_repository_is_made_as_its_owner(tmp_path):
    repo = tmp_path / "fresh"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", OWNER[0])
    _git(repo, "config", "user.email", OWNER[1])
    (repo / "README.md").write_text("# fresh\n")

    assert worktree.ensure_base_commit(str(repo)) is True
    assert _authors(repo, "main") == {"Ada Example <ada@example.com>|Ada Example <ada@example.com>"}


def test_an_empty_repository_with_no_identity_gets_no_invented_commit(tmp_path):
    repo = tmp_path / "fresh"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "README.md").write_text("# fresh\n")

    assert worktree.ensure_base_commit(str(repo)) is False
    assert worktree.commit_identity(str(repo)) is None


# ── no branch checked out: asked for, never merged onto a detached HEAD ──────────────────


@pytest.mark.parametrize("attended", [True, False])
def test_on_a_detached_head_the_loop_merges_nothing_and_asks_for_a_branch(tmp_path, code, attended):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "--detach")
    loop = _loop(repo, attended=attended)
    _finished_task_worktree(repo)
    before = _git(repo, "rev-parse", "HEAD")
    short = _git(repo, "rev-parse", "--short", "HEAD")
    ctx = _Ctx()

    paused = _schedule(code, loop, ctx)

    assert paused is True and store.get(loop.id).status == "needs_input"
    assert _git(repo, "rev-parse", "HEAD") == before == _git(repo, "rev-parse", "main")
    assert worktree.branch_exists(str(repo), TASK), "the task's branch went"
    assert loop_files.get_merges(loop.id) == []
    asked = loop_files.pending_question(loop.id)
    assert asked and "merge" not in asked, asked
    assert f"it is on a detached HEAD at {short}" in asked["question"]
    assert asked["question"].endswith("Check out a branch there, then resume.")
    assert ctx.events == ["needs_input"]


@pytest.mark.parametrize("attended", [True, False])
def test_once_a_branch_is_checked_out_resume_merges_into_it(tmp_path, code, attended):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "--detach")
    loop = _loop(repo, attended=attended)
    _finished_task_worktree(repo)
    ctx = _Ctx()
    _schedule(code, loop, ctx)

    _git(repo, "checkout", "-q", "main")
    loop_files.clear_question(loop.id)
    store.update_status(loop.id, LoopStatus.RUNNING)
    _schedule(code, loop, ctx)

    if attended:
        asked = loop_files.pending_question(loop.id)
        assert asked and asked["merge"]["into"] == "main", asked
        assert "ready to merge into main" in asked["question"]
    else:
        assert "escaped once" in (repo / "digest.py").read_text()
        (merged,) = loop_files.get_merges(loop.id)
        assert merged["into"] == "main"
        assert merged["head"] == _git(repo, "rev-parse", "main")


def test_a_pass_while_another_is_under_way_asks_nothing(tmp_path, code, monkeypatch):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "--detach")
    loop = _loop(repo, attended=True)
    _finished_task_worktree(repo)
    monkeypatch.setattr(code, "_scheduling", {loop.id})
    ctx = _Ctx()

    assert _schedule(code, loop, ctx) is False
    assert loop_files.pending_question(loop.id) is None
    assert store.get(loop.id).status == "running"
    assert ctx.events == []


# ── the review and the approval, through their routes ────────────────────────────────────


def _req(app, method: str, path: str, *, cid: str, body=None):
    req = make_mocked_request(method, path, match_info={"id": cid}, app=app)
    req["user"] = "owner"
    if body is not None:

        async def _json():
            return body

        req.json = _json  # type: ignore[assignment]
    return req


def test_the_review_route_shows_the_work_and_the_merge_route_approves_it(
    tmp_path, code, monkeypatch
):
    from personalclaw.dashboard.handlers import loop_routes

    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    _finished_task_worktree(repo)
    _schedule(code, loop, _Ctx())
    started: list[str] = []

    async def _resume(_state, _svc, cid):
        started.append(cid)
        store.update_status(cid, LoopStatus.RUNNING)

    monkeypatch.setattr(loop_routes.manager, "start", _resume)
    monkeypatch.setattr("personalclaw.triggers.nudge.get_instance", lambda: object())
    app = web.Application()
    app["state"] = SimpleNamespace()
    run = asyncio.get_event_loop().run_until_complete

    review = run(loop_routes.api_loop_merge_review(_req(app, "GET", "/m", cid=loop.id)))
    shown = json.loads(review.body)
    (task,) = shown["tasks"]
    assert (task["task_id"], task["title"], shown["into"]) == (TASK, "Escape titles once", "main")
    assert "escaped once" in task["diff"] and task["commits"]

    unconfirmed = run(
        loop_routes.api_loop_merge(
            _req(app, "POST", "/m", cid=loop.id, body={"tips": {TASK: task["tip"]}})
        )
    )
    assert unconfirmed.status == 400 and b"confirmation_required" in unconfirmed.body
    stale = run(
        loop_routes.api_loop_merge(
            _req(app, "POST", "/m", cid=loop.id, body={"tips": {TASK: "0" * 40}, "confirm": True})
        )
    )
    assert stale.status == 409 and b"loop_merge_moved" in stale.body
    assert started == [] and code._approved_tip(loop.id, TASK) == ""

    ok = run(
        loop_routes.api_loop_merge(
            _req(
                app, "POST", "/m", cid=loop.id, body={"tips": {TASK: task["tip"]}, "confirm": True}
            )
        )
    )
    assert ok.status == 200, ok.body
    assert started == [loop.id]
    assert code._approved_tip(loop.id, TASK) == task["tip"]
    assert loop_files.pending_question(loop.id) is None

    again = run(loop_routes.api_loop_merge_review(_req(app, "GET", "/m", cid=loop.id)))
    assert again.status == 409 and b"loop_merge_not_waiting" in again.body


def test_merging_a_loops_work_is_the_owners_alone():
    from personalclaw.apps.permissions import ROUTE_AUTHZ, OwnerOnly

    assert isinstance(ROUTE_AUTHZ["POST /api/loops/{id}/merge"], OwnerOnly)


def test_no_loop_commit_names_an_identity_of_the_products_own():
    """Every commit a loop or a workflow run makes in the owner's repository is made as git is
    configured there, and nothing a loop's workers are told or given names one either: no
    ``user.name=`` or ``user.email=`` in the code that commits, briefs or tools a loop."""
    src = Path(__file__).resolve().parents[1] / "src" / "personalclaw"
    scanned = 0
    for area in ("loop", "workflows", "planning", "agents", "dashboard"):
        for path in source_index.under(source_index.package_any_files(), src / area):
            if path.suffix not in (".py", ".md", ".json", ".txt", ".yaml", ".toml"):
                continue
            text = source_index.text(path)
            scanned += 1
            assert "user.name=" not in text and "user.email=" not in text, path
    assert scanned > 100, scanned  # the scan read the tree


def test_a_code_loops_workers_are_told_to_commit_as_git_is_configured(tmp_path):
    """The stage worker's brief says how it commits: as git is configured, with no name or email
    of its own, and to stop and say so when git has none."""
    loop = _loop(_repo(tmp_path), attended=True)

    brief = kinds.get("code").build_brief(loop)

    assert "commit as git is configured here" in brief
    assert "Never set a name or email for a commit yourself" in brief and "stop and say so" in brief


@pytest.mark.timeout(60)
def test_resume_after_setting_an_identity_does_not_stop_on_the_settled_question(tmp_path, code):
    """The scheduler asks its questions again while they hold, so a Resume carries on once the
    identity is set, instead of stopping on the question it already answered. A worker's own
    question of an Attended loop still holds until it is answered."""
    from personalclaw.loop import watchdog

    repo = _repo(tmp_path, identity=False)
    loop = _loop(repo, attended=True)
    _finished_task_worktree(repo)
    _schedule(code, loop, _Ctx())
    assert loop_files.pending_question(loop.id)["asked_by"] == "scheduler"
    _git(repo, "config", "user.name", OWNER[0])
    _git(repo, "config", "user.email", OWNER[1])

    wd = watchdog.LoopWatchdog(SimpleNamespace(_sessions={}), SimpleNamespace())
    resumed = store.update_status(loop.id, LoopStatus.RUNNING)  # the owner's Resume
    since = float(resumed.started_at or 0.0)
    assert wd._handle_question(loop.id, attended=True, since=since) is False
    assert loop_files.pending_question(loop.id) is None
    assert _schedule(code, loop, _Ctx()) is True  # on to the merge review, under her name
    assert loop_files.pending_question(loop.id)["merge"]["tasks"][0]["task_id"] == TASK

    loop_files.write_question(loop.id, "Which feed format should the digest keep?")
    assert wd._handle_question(loop.id, attended=True, since=since) is True


def test_an_approval_file_in_the_loops_folder_merges_nothing(tmp_path, code):
    """The loop's folder is its workers' to write (its brief, findings and questions live there),
    so nothing written there stands for its owner's approval: only the approval route's does."""
    import json as _json

    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    _finished_task_worktree(repo)
    _schedule(code, loop, _Ctx())
    tip = worktree.branch_tip(str(repo), TASK)
    folder = loop_files.loop_dir(loop.id)
    (folder / "merge_approved.json").write_text(_json.dumps({TASK: tip}))
    before = _git(repo, "rev-parse", "main")

    loop_files.clear_question(loop.id)
    store.update_status(loop.id, LoopStatus.RUNNING)
    paused = _schedule(code, loop, _Ctx())

    assert paused is True and _git(repo, "rev-parse", "main") == before


def test_a_finished_task_that_changed_nothing_is_not_put_to_its_owner(tmp_path, code):
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    worktree.add_worktree(str(repo), TASK)  # the task finished without an edit

    paused = _schedule(code, loop, _Ctx())

    assert paused is False and loop_files.pending_question(loop.id) is None
    assert not worktree.branch_exists(str(repo), TASK)
    assert TASK not in store.get(loop.id).kind_config.get("queued_task_ids", [])


# ── git runs off the gateway's event loop ────────────────────────────────────────────────


def _beside(code, loop: Loop, ctx: _Ctx, signals, then):
    """One scheduler pass, and *then* on the event loop once the held step began."""

    async def both():
        return await asyncio.gather(code.schedule(store.get(loop.id), ctx), _when(*signals, then))

    return asyncio.get_event_loop().run_until_complete(both())


def _approved(code, repo: Path, loop: Loop) -> None:
    """An Attended loop whose owner read the review of its finished task and approved it, then
    resumed the loop: what the review page's Merge does."""
    _finished_task_worktree(repo)
    _schedule(code, loop, _Ctx())
    code.approve_merge(loop.id, {TASK: worktree.branch_tip(str(repo), TASK)})
    loop_files.clear_question(loop.id)
    store.update_status(loop.id, LoopStatus.RUNNING)


def _another_name(repo: Path) -> None:
    """A finished task whose worker committed under a name of its own."""
    path = _finished_task_worktree(repo)
    _git(path, "add", "digest.py")
    _git(
        path,
        "-c",
        "user.name=Loop Worker",
        "-c",
        "user.email=worker@example.invalid",
        "commit",
        "-qm",
        "escape titles once",
    )


#: Each git step of landing a finished task, by the name the scheduler calls it by: an Attended
#: loop's once its owner approved the merge, an Unattended loop's at once.
_LAND_STEPS = [
    ("attended", "branch_exists"),
    ("attended", "commit_pending"),
    ("attended", "commits_not_by"),
    ("attended", "branch_tip"),
    ("attended", "merge_worktree"),
    ("unattended", "commits_not_by"),
    ("unattended", "merge_worktree"),
]


@pytest.mark.parametrize(("posture", "step"), _LAND_STEPS, ids=[f"{p}-{s}" for p, s in _LAND_STEPS])
def test_the_gateway_answers_while_an_approved_task_lands(
    tmp_path, code, monkeypatch, hold, posture, step  # noqa: F811 - the imported fixture
):
    """Merging a task's work back is some 22 git processes, the last a `git worktree remove`,
    and the gateway answered nothing while they ran. They run in a worker thread now: a request
    the gateway gets meanwhile is answered before git is done, and the work lands as before."""
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=posture == "attended")
    if posture == "attended":
        _approved(code, repo, loop)
    else:
        _finished_task_worktree(repo)
    seen = _held(monkeypatch, step, *hold)

    async def a_request():
        return not seen.returned

    _paused, answered_first = _beside(code, loop, _Ctx(), hold, a_request)

    assert seen.on_loop is False, f"{step} ran on the gateway's event loop"
    assert answered_first, "the request waited for git"
    assert "escaped once" in (repo / "digest.py").read_text()
    assert [m["task_id"] for m in loop_files.get_merges(loop.id)] == [TASK]


@pytest.mark.parametrize("step", ["is_git_repo", "commit_identity", "start_point"])
def test_the_gateway_answers_while_a_poll_asks_git_about_its_loop(
    tmp_path, code, monkeypatch, hold, step  # noqa: F811 - the imported fixture
):
    """Every poll asks git whether the workspace is a repository, whom it commits as there, and,
    at a run's first poll, where the run starts. A request the gateway gets meanwhile is
    answered before git is done."""
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=False)
    seen = _held(monkeypatch, step, *hold)

    async def a_request():
        return not seen.returned

    _paused, answered_first = _beside(code, loop, _Ctx(), hold, a_request)

    assert seen.on_loop is False, f"{step} ran on the gateway's event loop"
    assert answered_first, "the request waited for git"


#: What the scheduler would ask its owner about, and the git step it waits on before it asks.
_QUESTIONS = {
    "no identity": "commit_identity",
    "another name": "commits_not_by",
    "the merge review": "base_branch",
    "a conflict": "merge_worktree",
}


@pytest.mark.parametrize("ending", [LoopStatus.STOPPED, LoopStatus.PAUSED], ids=lambda s: s.value)
@pytest.mark.parametrize("asked", list(_QUESTIONS))
def test_a_loop_that_ends_while_git_reads_it_is_asked_nothing(
    tmp_path, code, monkeypatch, hold, asked, ending  # noqa: F811 - the imported fixture
):
    """A Stop or a Pause that lands while git answers: the pass asks its owner nothing and says
    the loop stopped running, and the loop stays as its owner left it."""
    repo = _repo(tmp_path, identity=asked != "no identity")
    loop = _loop(repo, attended=asked == "the merge review")
    if asked == "another name":
        _another_name(repo)
    else:
        _finished_task_worktree(repo)
    if asked == "a conflict":  # the owner changed the same line meanwhile
        (repo / "digest.py").write_text("TITLE = 'Q&amp;A'\n")
        _git(repo, "commit", "-qam", "the owner's own edit")
    before = _git(repo, "rev-parse", "main")
    seen = _held(monkeypatch, _QUESTIONS[asked], *hold)

    async def it_ends():
        store.update_status(loop.id, ending)

    paused, _ = _beside(code, loop, _Ctx(), hold, it_ends)

    assert seen.on_loop is False
    assert paused is True, "the pass did not say the loop stopped running"
    assert loop_files.pending_question(loop.id) is None, "a loop that ended was asked something"
    assert store.get(loop.id).status == ending.value
    assert _git(repo, "rev-parse", "main") == before


@pytest.mark.parametrize("ending", [LoopStatus.STOPPED, LoopStatus.PAUSED], ids=lambda s: s.value)
def test_work_that_lands_while_its_loop_ends_is_recorded(
    tmp_path, code, monkeypatch, hold, ending  # noqa: F811 - the imported fixture
):
    """A merge already under way when the loop stops or pauses goes in: what landed on the
    owner's branch is recorded for the loop's page, and the pass says the loop stopped
    running. It reads nothing of the next finished task on the queue, whose work stays on its
    branch."""
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=False, queued=(TASK, OTHER))
    _finished_task_worktree(repo)
    (Path(worktree.add_worktree(str(repo), OTHER)) / "feeds.py").write_text("FEEDS = []\n")
    real_exists = worktree.branch_exists
    read_of_other: list[str] = []

    def exists(ws: str, task_id: str, *args, **kwargs) -> bool:
        if task_id == OTHER:
            read_of_other.append(task_id)
        return real_exists(ws, task_id, *args, **kwargs)

    monkeypatch.setattr(worktree, "branch_exists", exists)
    seen = _held(monkeypatch, "merge_worktree", *hold)

    async def it_ends():
        store.update_status(loop.id, ending)

    paused, _ = _beside(code, loop, _Ctx(), hold, it_ends)

    assert seen.on_loop is False
    assert paused is True, "the pass did not say the loop stopped running"
    assert "escaped once" in (repo / "digest.py").read_text()
    (merged,) = loop_files.get_merges(loop.id)
    assert merged["head"] == _git(repo, "rev-parse", "main")
    assert loop_files.pending_question(loop.id) is None
    assert read_of_other == [], "the pass read the next task's git after its loop ended"
    assert real_exists(str(repo), OTHER)


@pytest.mark.parametrize(
    ("posture", "step"), [("attended", "branch_tip"), ("unattended", "commits_not_by")]
)
def test_a_task_taken_off_the_queue_while_its_work_is_checked_is_not_merged(
    tmp_path, code, monkeypatch, hold, posture, step  # noqa: F811 - the imported fixture
):
    """Its owner takes a finished task off the queue while git checks its work: nothing of it
    is merged, and its work stays on its branch."""
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=posture == "attended")
    if posture == "attended":
        _approved(code, repo, loop)
    else:
        _finished_task_worktree(repo)
    before = _git(repo, "rev-parse", "main")
    seen = _held(monkeypatch, step, *hold)

    async def take_it_off():
        store.unqueue_tasks(loop.id, [TASK])

    _beside(code, loop, _Ctx(), hold, take_it_off)

    assert seen.on_loop is False
    assert _git(repo, "rev-parse", "main") == before, "a task off the queue was merged"
    assert loop_files.get_merges(loop.id) == []
    assert worktree.branch_exists(str(repo), TASK)


class _Rows:
    """The nudge service's rows for the sessions named, each armed, as ``manager.start`` leaves
    them: one per session, switched off by ``update`` and taken away by ``remove``."""

    def __init__(self, *sessions: str) -> None:
        self.rows = {
            name: SimpleNamespace(id=f"N{n}", session_name=name, active=True)
            for n, name in enumerate(sessions)
        }

    def get_by_session(self, name: str):
        return self.rows.get(name)

    def list_all(self) -> list:
        return list(self.rows.values())

    async def update(self, row_id: str, **kw) -> None:
        for row in self.rows.values():
            if row.id == row_id:
                vars(row).update(kw)

    async def remove(self, row_id: str) -> None:
        self.rows = {name: row for name, row in self.rows.items() if row.id != row_id}


def test_no_stage_worker_cycle_starts_while_an_approved_task_merges(
    tmp_path, code, monkeypatch, hold  # noqa: F811 - the imported fixture
):
    """Its owner's approval resumes the loop, and the Resume arms the stage worker again. The
    next pass merges the approved task into the tree the stage worker writes in: the stage
    worker stands down first, so none of its cycles starts while git merges, and once the merge
    is in and no task worker is left, the pass stands it back up."""
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=True)
    _approved(code, repo, loop)
    ctx = _Ctx()
    ctx.svc = _Rows(session_key(loop.id))
    stage = ctx.svc.get_by_session(session_key(loop.id))
    _held(monkeypatch, "merge_worktree", *hold)

    async def armed():
        return stage.active

    stopped, armed_while_merging = _beside(code, loop, ctx, hold, armed)

    assert armed_while_merging is False, "the stage worker stayed armed while git merged"
    assert [m["task_id"] for m in loop_files.get_merges(loop.id)] == [TASK]
    assert stopped is False, "the pass said the loop stopped running"
    assert stage.active is True, "the stage worker stayed stood down after the merge"


def test_a_done_tasks_worker_cannot_fire_while_its_work_lands(
    tmp_path, code, monkeypatch, hold  # noqa: F811 - the imported fixture
):
    """After a restart a done task's worker row can still be armed with no session open. The
    pass removes it before it lands the task's work, so no turn of it starts in the worktree
    git commits, merges and removes."""
    repo = _repo(tmp_path)
    loop = _loop(repo, attended=False)
    _finished_task_worktree(repo)
    ctx = _Ctx()
    ctx.svc = _Rows(task_session_key(loop.id, TASK))
    _held(monkeypatch, "merge_worktree", *hold)

    async def there():
        return ctx.svc.get_by_session(task_session_key(loop.id, TASK)) is not None

    _paused, there_while_landing = _beside(code, loop, ctx, hold, there)

    assert there_while_landing is False, "the done task's worker could fire while it landed"
    assert [m["task_id"] for m in loop_files.get_merges(loop.id)] == [TASK]
