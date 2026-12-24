"""Unified Loop store. One table + per-id dir serving every kind via a
lean schema (shared columns + JSON list/dict columns + a kind_config blob)."""

from __future__ import annotations

import json
import os

import pytest

from personalclaw.loop import files as loop_files
from personalclaw.loop import store
from personalclaw.loop.loop import Loop, LoopStatus
from personalclaw.sqlite_compat import sqlite3


@pytest.fixture(autouse=True)
def _tmp_config(monkeypatch, tmp_path):
    monkeypatch.setattr("personalclaw.loop.files.config_dir", lambda: tmp_path)
    return tmp_path


def _goal(**over):
    base = dict(
        id="",
        name="G",
        kind="goal",
        task="investigate the latency regression",
        project_id="p-1",
        kind_config={"goal_type": "open_ended", "granularity": "balanced"},
    )
    base.update(over)
    return store.create(Loop(**base))


def _code(**over):
    base = dict(
        id="",
        name="C",
        kind="code",
        task="add oauth login to the app",
        project_id="p-1",
        kind_config={"entry_stage": "design", "queued_task_ids": []},
    )
    base.update(over)
    return store.create(Loop(**base))


def _project(name: str) -> str:
    """A project that exists: a loop is listed under a project only when the project is there
    (`store.loop_project_id`)."""
    from personalclaw.tasks.hierarchy import HierarchyStore

    return HierarchyStore().create_project(name).id


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into any folder")
def test_the_loops_are_read_where_nothing_can_be_written_beside_them(tmp_path):
    """What a command meets in the sandbox, which writes in a loop's folder and not in theirs."""
    made = _goal()
    database = store._db_path()
    database.chmod(0o400)
    database.parent.chmod(0o500)
    try:
        assert store.get(made.id).task == made.task
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            store.delete(made.id)
    finally:
        database.parent.chmod(0o755)
        database.chmod(0o644)


class TestCrud:
    def test_create_assigns_id_and_persists_kind_config(self):
        g = _goal()
        assert loop_files.valid_loop_id(g.id)
        got = store.get(g.id)
        assert got.kind == "goal"
        assert got.kind_config["goal_type"] == "open_ended"

    def test_create_rejects_unknown_kind(self):
        with pytest.raises(ValueError):
            store.create(Loop(id="", name="x", kind="nope", task="t" * 12))

    def test_list_and_list_for_project(self):
        p1, p2 = _project("Garden"), _project("Homelab")
        g, c = _goal(project_id=p1), _code(project_id=p1)
        _goal(project_id=p2)
        assert {lp.id for lp in store.list_all()} >= {g.id, c.id}
        assert {lp.id for lp in store.list_for_project(p1)} == {g.id, c.id}

    def test_list_for_project_follows_the_one_rule(self):
        # A loop is listed under its project_id when that names a project, else under its
        # tasks_project_id when that does (a project-less launch's auto-provisioned backing
        # project, or a task-provisioning code loop), never under both (`loop_project_id`).
        p9, other = _project("Garden"), _project("Homelab")
        explicit = _goal(project_id=p9)
        provisioned = _code(project_id="")
        store.set_tasks_links(provisioned.id, tasks_project_id=p9, task_list_ids={})
        elsewhere = _goal(project_id=other)
        store.set_tasks_links(elsewhere.id, tasks_project_id=p9, task_list_ids={})
        assert {lp.id for lp in store.list_for_project(p9)} == {explicit.id, provisioned.id}
        assert {lp.id for lp in store.list_for_project(other)} == {elsewhere.id}
        # a blank id, or one that names no project, lists nothing
        assert store.list_for_project("") == []
        assert store.list_for_project("p-none") == []

    def test_delete_removes_row_and_dir(self):
        g = _goal()
        d = loop_files.loop_dir(g.id)
        assert d.exists()
        assert store.delete(g.id) is True
        assert store.get(g.id) is None
        assert not d.exists()


class TestStatusTransitions:
    def test_banks_elapsed_on_leaving_running(self):
        g = _goal()
        store.update_status(g.id, LoopStatus.RUNNING)
        store.update_status(g.id, LoopStatus.PAUSED)
        assert store.get(g.id).elapsed_seconds >= 0.0
        assert store.get(g.id).started_at is not None

    def test_terminal_is_frozen(self):
        g = _goal()
        store.update_status(g.id, LoopStatus.COMPLETE)
        with pytest.raises(store.TransitionError):
            store.update_status(g.id, LoopStatus.RUNNING)

    def test_status_mirrors_to_status_json(self):
        g = _goal()
        store.update_status(g.id, LoopStatus.RUNNING)
        sj = json.loads((loop_files.safe_loop_dir(g.id) / "status.json").read_text())
        assert sj["status"] == "running"


class TestSpecEditFreeze:
    def test_update_spec_allowed_prelaunch(self):
        c = _code()  # READY = prelaunch
        store.update_spec(
            c.id, {"task": "add oauth + SSO", "kind_config": {"entry_stage": "implementation"}}
        )
        got = store.get(c.id)
        assert got.task == "add oauth + SSO"
        assert got.kind_config["entry_stage"] == "implementation"

    def test_update_spec_frozen_after_start(self):
        c = _code()
        store.update_status(c.id, LoopStatus.RUNNING)
        assert store.update_spec(c.id, {"task": "should not change"}) is None
        assert store.get(c.id).task == "add oauth login to the app"

    def test_rename_works_in_any_state(self):
        c = _code()
        store.update_status(c.id, LoopStatus.RUNNING)  # spec frozen
        store.rename(c.id, "Renamed while running")
        assert store.get(c.id).name == "Renamed while running"


class TestKindConfigQueue:
    def test_queue_unqueue_in_kind_config(self):
        c = _code()
        store.queue_tasks(c.id, ["t-a", "t-b"])
        store.unqueue_tasks(c.id, ["t-a"])
        assert store.get(c.id).kind_config["queued_task_ids"] == ["t-b"]

    def test_queue_dedupes_and_preserves_sibling_keys(self):
        # queue_tasks mutates only queued_task_ids — sibling kind_config keys
        # (entry_stage, execution_plan, …) must survive the round-trip, and dupes drop.
        c = _code(
            kind_config={
                "entry_stage": "design",
                "queued_task_ids": [],
                "execution_plan": [{"role": "impl"}],
            }
        )
        store.queue_tasks(c.id, ["t-a", "t-a", "t-b"])
        cfg = store.get(c.id).kind_config
        assert cfg["queued_task_ids"] == ["t-a", "t-b"]  # deduped
        assert cfg["entry_stage"] == "design"  # sibling preserved
        assert cfg["execution_plan"] == [{"role": "impl"}]  # nested sibling preserved


class TestFileHelpers:
    def test_findings_round_trip_and_attribution(self):
        g = _goal()
        d = loop_files.loop_dir(g.id)
        (d / "findings" / "cycle_001.json").write_text(json.dumps({"cycle": 1, "summary": "did x"}))
        (d / "findings" / "task_t-abc_001.json").write_text(
            json.dumps({"cycle": 1, "summary": "task work"})
        )
        # The worker's files are ingested ONCE into the ledger; get_findings projects it back.
        loop_files.record_cycle_findings(g.id)
        f = loop_files.get_findings(g.id)
        assert f[0]["summary"] == "did x"
        # task finding gets its task_id derived from the filename (resolved at ingest)
        assert any(x.get("task_id") == "t-abc" for x in f)
        # task_finding_count is a ledger projection too
        assert loop_files.task_finding_count(g.id, "t-abc") == 1
        # Idempotent — a second ingest of the same files adds nothing.
        assert loop_files.record_cycle_findings(g.id) == 0
        assert len(loop_files.get_findings(g.id)) == 2

    def test_nudges_applied_stamp(self):
        """A steer is applied at the cycle of its worker's first finding after it was handed
        over, and never before it was handed over."""
        g = _goal()
        loop_files.write_guidance(g.id, "focus on the db path")
        loop_files.append_nudge(g.id, "focus on the db path", 0)
        d = loop_files.loop_dir(g.id)
        (d / "findings").mkdir(exist_ok=True)
        (d / "findings" / "cycle_001.json").write_text("{}")
        loop_files.credit_delivered_steers(g.id, cycle=1)
        assert loop_files.get_nudges(g.id)[0]["applied_cycle"] is None
        assert "focus on the db path" in loop_files.hand_over_steer(g.id)
        (d / "findings" / "cycle_002.json").write_text("{}")
        loop_files.credit_delivered_steers(g.id, cycle=2)
        assert loop_files.get_nudges(g.id)[0]["applied_cycle"] == 2

    def test_per_task_guidance_round_trip(self):
        c = _code()
        loop_files.write_task_guidance(c.id, "t-abc", "prefer pure fns")
        assert loop_files.read_task_guidance(c.id, "t-abc") == "prefer pure fns"
        loop_files.clear_task_guidance(c.id, "t-abc")
        assert loop_files.read_task_guidance(c.id, "t-abc") == ""

    def test_question_round_trip_redacts(self):
        c = _code()
        loop_files.write_question(
            c.id, "Postgres or SQLite?", why="the key AKIAIOSFODNN7EXAMPLE implies scale"
        )
        q = loop_files.pending_question(c.id)
        assert q["question"] == "Postgres or SQLite?"
        assert "AKIAIOSFODNN7EXAMPLE" not in q["why"]


class TestRedactedView:
    def test_get_redacted_attaches_findings_nudges_question(self):
        g = _goal()
        red = store.get_redacted(g.id)
        assert red["kind"] == "goal"
        assert "findings" in red and "nudges" in red and "pending_question" in red
        # files_dir — the cockpit roots its file tree + terminal here for no-workspace
        # (doc-producing) loops; must be present + point at the loop's on-disk dir.
        assert red["files_dir"] and red["files_dir"].endswith(g.id)

    def test_read_deliverable_and_log(self):
        g = _goal()  # open_ended → REPORT.md is the deliverable
        d = loop_files.loop_dir(g.id)
        (d / "REPORT.md").write_text("# Report\nThe findings.")
        (d / "FINDINGS.md").write_text("cycle 1: did x")
        assert "The findings." in store.read_deliverable(g.id)
        assert "did x" in store.read_log(g.id)

    def test_read_deliverable_falls_back_when_no_named_doc(self):
        g = _goal()
        (loop_files.loop_dir(g.id) / "FINDINGS.md").write_text("only the log exists")
        # no REPORT.md yet → falls back across known docs to FINDINGS.md
        assert "only the log" in store.read_deliverable(g.id)

    def test_get_redacted_attaches_verdicts_and_marginal_scores(self):
        g = _goal()
        loop_files.write_verdict(g.id, 1, {"cycle": 1, "done": False, "marginal_value": 2.5})
        store.record_marginal_score(g.id, 2.5)
        red = store.get_redacted(g.id)
        # the cockpit ROI rail reads these off the redacted view for the initial render
        assert red["verdicts"] and red["verdicts"][0]["marginal_value"] == 2.5
        assert red["marginal_scores"] == [2.5]

    def test_list_redacted_attaches_findings_and_filters(self):
        g = _goal(project_id=_project("Garden"))
        (loop_files.loop_dir(g.id) / "findings" / "cycle_001.json").write_text(
            json.dumps({"cycle": 1, "summary": "found it"})
        )
        loop_files.record_cycle_findings(g.id)  # ingest into the ledger the list view projects
        _goal(project_id=_project("Homelab"))
        rows = store.list_redacted()
        row = next(r for r in rows if r["id"] == g.id)
        # findings attached so list cards show count + latest-insight (parity w/ detail)
        assert row["findings"] and row["findings"][-1]["summary"] == "found it"
        # project + kind filters
        assert {r["id"] for r in store.list_redacted(project_id=g.project_id)} == {g.id}
        assert all(r["kind"] == "code" for r in store.list_redacted(kind="code"))


class TestReapOrphans:
    def test_reaps_dir_with_no_row(self, tmp_path):
        # a valid-id dir with no backing row is GC'd
        orphan = tmp_path / "loop" / "abcdef12"
        orphan.mkdir(parents=True)
        (orphan / "status.json").write_text("{}")
        assert loop_files.reap_orphan_dirs() >= 1
        assert not orphan.exists()

    def test_reap_spares_live_dirs_db_and_non_id_entries(self, tmp_path):
        # A live loop's dir survives; the DB file + a non-id-shaped entry are never
        # touched (only valid_loop_id-shaped dirs are candidates).
        g = _goal()
        live_dir = loop_files.loop_dir(g.id)
        root = tmp_path / "loop"
        (root / "loops.db").write_text("x") if not (root / "loops.db").exists() else None
        (root / "not-a-loop-id").mkdir(exist_ok=True)
        orphan = root / "deadbeef"
        orphan.mkdir()
        loop_files.reap_orphan_dirs()
        assert live_dir.exists()  # backing row → spared
        assert (root / "not-a-loop-id").exists()  # wrong shape → never a candidate
        assert not orphan.exists()  # valid id, no row → reaped
