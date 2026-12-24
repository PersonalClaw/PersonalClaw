"""Run store — SQLite rows, the run directory, and corruption tolerance.

The split under test: SQLite holds only what queries need, and anything large (spec,
outputs, journal) lives in `runs/<id>/`. A journal can reach megabytes, so putting it in
a row would make every status poll pay for it.

Corruption tolerance is a real requirement rather than defensiveness. A crash mid-append
leaves a half-written final journal line, and a reader that refuses the whole file turns
one lost event into a lost run.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from personalclaw.sqlite_compat import sqlite3
from personalclaw.workflows import store as st
from personalclaw.workflows.models import (
    InstanceState,
    NodeInstance,
    OriginKind,
    RunBudget,
    RunOrigin,
    RunStatus,
    WorkflowRun,
)


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch) -> Path:
    """Patch BOTH bindings: the store imported `config_dir` by value, so patching only
    the config module leaves the store pointed at the real home."""
    import personalclaw.config.loader as cfg

    monkeypatch.setattr(cfg, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(st, "config_dir", lambda: tmp_path)
    return tmp_path


def _run(**kw) -> WorkflowRun:
    base = {"id": "", "workflow_name": "research"}
    base.update(kw)
    return WorkflowRun(**base)  # type: ignore[arg-type]


class TestRunCrud:
    def test_create_assigns_an_id_and_makes_the_directory(self, isolated) -> None:
        run = st.create(_run())
        assert len(run.id) == 8
        assert st.run_dir(run.id).is_dir()
        assert run.created_at  # stamped on create

    def test_a_new_run_is_its_own_root(self) -> None:
        run = st.create(_run())
        assert run.root_run_id == run.id

    def test_round_trip_preserves_every_field(self) -> None:
        run = st.create(
            _run(
                status=RunStatus.RUNNING,
                intent="find the latency cause",
                origin=RunOrigin(kind=OriginKind.CHAT, session_key="s1", tool_call_id="t1"),
                budget=RunBudget(max_tokens=5000, max_cost=1.5),
                inputs={"topic": "checkout"},
                pinned=True,
                total_tokens=1234,
                total_cost_usd=0.42,
                unpriced_steps=2,
                unpriced_allowed=1,
            )
        )
        got = st.get(run.id)
        assert got is not None
        assert got.status is RunStatus.RUNNING
        assert got.intent == "find the latency cause"
        assert got.origin.kind is OriginKind.CHAT
        assert got.origin.session_key == "s1"
        assert got.budget.max_tokens == 5000
        assert got.budget.max_cost == 1.5
        assert got.inputs == {"topic": "checkout"}
        assert got.pinned is True
        assert got.total_tokens == 1234
        assert (got.total_cost_usd, got.unpriced_steps, got.unpriced_allowed) == (0.42, 2, 1)

    def test_save_updates_in_place(self) -> None:
        run = st.create(_run())
        run.status = RunStatus.COMPLETE
        run.total_tokens = 99
        st.save(run)
        rows, total = st.list_runs()
        assert total == 1  # updated, not duplicated
        assert rows[0].status is RunStatus.COMPLETE
        assert rows[0].total_tokens == 99

    def test_save_inserts_when_the_row_is_absent(self) -> None:
        """Upsert: a save after an out-of-band delete must not lose the run."""
        run = _run(id="deadbeef")
        st.save(run)
        assert st.get("deadbeef") is not None

    def test_get_missing_returns_none(self) -> None:
        assert st.get("nope1234") is None

    def test_delete_removes_the_row(self) -> None:
        run = st.create(_run())
        assert st.delete(run.id) is True
        assert st.get(run.id) is None
        assert st.delete(run.id) is False

    def test_delete_leaves_the_directory_for_the_retention_sweep(self) -> None:
        """Directory removal has to enumerate every sibling artifact kind and refuse
        paths escaping the run dir — more than a row delete should be doing."""
        run = st.create(_run())
        st.delete(run.id)
        assert st.run_dir(run.id).is_dir()

    def test_unknown_extra_columns_round_trip(self) -> None:
        run = _run(id="ex000001")
        run.extra = {"future_field": 7}
        st.save(run)
        assert st.get("ex000001").extra == {"future_field": 7}


class TestPolicyOverridesLegacySchema:
    """`runs.policy_overrides` arrived ADDITIVELY, and this measures the upgrade.

    Unlike retiring `task_list_id` (no DROP path; a stale column stays inert), an ADDED column must
    exist before the column-named INSERT runs, so `_connect` carries `_ensure_columns` — the
    ALTER-TABLE-ADD ladder `loop/store.py` established — with the SAME default the fresh DDL
    declares, so a migrated row behaves exactly like a fresh one.
    """

    def test_a_pre_change_home_gains_the_column_and_keeps_its_rows(self) -> None:
        """Simulate the legacy home by dropping the column from a fresh DB (SQLite ALTER
        DROP), then prove the next `_connect` re-adds it, the old row reads back with an
        empty overlay (the declared default), and new rows write fine."""
        import sqlite3

        legacy = st.create(_run(intent="made before the column existed"))

        conn = sqlite3.connect(str(st._db_path()))
        try:
            conn.execute("ALTER TABLE runs DROP COLUMN policy_overrides")
            conn.commit()
            cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)")]
            assert "policy_overrides" not in cols, "the drop did not land — this proves nothing"
        finally:
            conn.close()

        # The next store call goes through `_connect`, which must heal the schema.
        got = st.get(legacy.id)
        assert got is not None and got.intent == "made before the column existed"
        assert got.policy_overrides == {}

        made = st.create(_run(id="cafe4d01", intent="post-upgrade write"))
        st.set_policy_overrides(made.id, {"max_cycles": 3})
        assert st.get(made.id).policy_overrides == {"max_cycles": 3}
        assert st.list_runs()[1] == 2


class TestRetiredTaskListId:
    """`runs.task_list_id` is retired with NO migration, by decision.

    The field was declared, persisted, and completely inert — no writer set a real value and no
    reader consumed it. `_connect` has no DROP path on purpose, the
    same posture as the `total_cycles` in `loop/store.py`: a home created before this change
    keeps the column, and this rail measures rather than assumes that new code stays correct on
    such a home.
    """

    def test_a_legacy_home_with_the_retired_column_still_reads_and_writes(self) -> None:
        """The one real risk of adding no migration: an EXISTING `runs` table keeps the column.

        We simulate the legacy home by adding the column back exactly as the old DDL declared it
        (`NOT NULL DEFAULT ''`) and planting a real value via raw SQL. New code must then
        (a) read that row fine, (b) write NEW rows against the legacy shape — the INSERT and
        UPDATE name their columns, so the leftover takes its default — and (c) round-trip with
        `extra` left EMPTY: `_row_to_run` materializes only `_COLUMNS`, so the legacy cell never
        spills into the tolerant reader.
        """
        import sqlite3

        legacy = st.create(_run(project_id="proj-a"))

        conn = sqlite3.connect(str(st._db_path()))
        try:
            # Vacuity guards: the FRESH schema really lacks the column (otherwise the ALTER
            # below simulates nothing) and the INSERT list no longer names it.
            cols = [r[1] for r in conn.execute("PRAGMA table_info(runs)")]
            assert cols, "no `runs` columns — did the table stop being created?"
            assert "task_list_id" not in cols, f"the retired column is back: {cols}"
            assert "task_list_id" not in st._COLUMNS, "the retired column is back in _COLUMNS"
            conn.execute("ALTER TABLE runs ADD COLUMN task_list_id TEXT NOT NULL DEFAULT ''")
            conn.execute("UPDATE runs SET task_list_id = 'tl-legacy' WHERE id = ?", (legacy.id,))
            conn.commit()
            # …and the legacy value really is in the row new code is about to read.
            planted = conn.execute(
                "SELECT task_list_id FROM runs WHERE id = ?", (legacy.id,)
            ).fetchone()[0]
            assert planted == "tl-legacy", "the raw plant did not land — this test proves nothing"
        finally:
            conn.close()

        # (a) The legacy row reads fine, and the retired name resurfaces nowhere on the model.
        got = st.get(legacy.id)
        assert got is not None and got.project_id == "proj-a"
        assert not hasattr(got, "task_list_id")
        # (c) Nothing spilled into the tolerant reader — the column is simply never read.
        assert got.extra == {}

        # (b) A NEW row still writes against the legacy shape, and round-trips clean.
        made = st.create(_run(id="cafe0001", intent="post-retirement write"))
        back = st.get(made.id)
        assert back is not None and back.intent == "post-retirement write"
        assert back.extra == {}
        back.status = RunStatus.COMPLETE
        st.save(back)  # the column-named UPDATE leg of the writer, on the same legacy schema
        assert st.get(made.id).status is RunStatus.COMPLETE
        assert st.list_runs()[1] == 2  # both rows visible through the ordinary list


class TestQueries:
    def test_run_tree_is_one_query(self) -> None:
        """`(root_run_id, status)` is indexed so a tree is a query, not a recursive walk."""
        parent = st.create(_run())
        for i in range(3):
            st.create(
                _run(
                    root_run_id=parent.id,
                    parent_run_id=parent.id,
                    branch_key=str(i),
                    workflow_name="sub",
                )
            )
        _, total = st.list_runs(root_run_id=parent.id)
        assert total == 4  # the parent plus its three children

    def test_filter_by_name_and_status(self) -> None:
        st.create(_run(workflow_name="a", status=RunStatus.COMPLETE))
        st.create(_run(workflow_name="a", status=RunStatus.FAILED))
        st.create(_run(workflow_name="b", status=RunStatus.COMPLETE))
        assert st.list_runs(workflow_name="a")[1] == 2
        assert st.list_runs(status=RunStatus.COMPLETE)[1] == 2
        assert st.list_runs(workflow_name="a", status="failed")[1] == 1

    def test_filter_by_project_scopes_the_work_board(self) -> None:
        """The Work board reads a project's runs via this filter."""
        st.create(_run(project_id="proj-a"))
        st.create(_run(project_id="proj-a"))
        st.create(_run(project_id="proj-b"))
        st.create(_run())  # no project
        assert st.list_runs(project_id="proj-a")[1] == 2
        assert st.list_runs(project_id="proj-b")[1] == 1
        assert st.list_runs()[1] == 4  # unfiltered still sees every run

    def test_pagination_reports_the_unpaged_total(self) -> None:
        for _ in range(5):
            st.create(_run())
        rows, total = st.list_runs(limit=2)
        assert len(rows) == 2 and total == 5

    def test_active_runs_finds_what_crash_recovery_must_resume(self) -> None:
        st.create(_run(status=RunStatus.RUNNING))
        st.create(_run(status=RunStatus.NEEDS_INPUT))
        st.create(_run(status=RunStatus.PAUSED))
        st.create(_run(status=RunStatus.COMPLETE))
        st.create(_run(status=RunStatus.CANCELLED))
        assert len(st.active_runs()) == 3

    def test_count_for_def_backs_the_per_def_retention_cap(self) -> None:
        for _ in range(3):
            st.create(_run(workflow_name="noisy"))
        st.create(_run(workflow_name="quiet"))
        assert st.count_for_def("noisy") == 3
        assert st.count_for_def("absent") == 0


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes into any folder")
class TestAHomeThatIsOnlyRead:
    """What a step's own command meets in the sandbox: it reads the runs and may write nothing
    beside them, where a search over a workflow's runs ended at its first step."""

    @pytest.fixture
    def sealed(self, isolated: Path):
        st.create(_run(workflow_name="noisy"))
        st.create(_run(workflow_name="noisy"))
        folder = isolated / "workflows"

        def seal() -> None:
            for path in folder.glob("runs.db*"):
                path.chmod(0o400)
            folder.chmod(0o500)

        yield seal
        folder.chmod(0o755)
        for path in folder.glob("runs.db*"):
            path.chmod(0o644)

    def test_the_runs_are_read_and_a_change_is_refused(self, sealed) -> None:
        assert not list(st.workflows_dir().glob("runs.db-*")), "nobody has it open"
        sealed()
        rows, total = st.list_runs(workflow_name="noisy")
        assert len(rows) == total == 2
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            st.delete(rows[0].id)
        assert st.list_runs()[1] == 2

    def test_a_home_copied_without_its_write_bits_is_written_again(self, isolated: Path) -> None:
        """The control: what only lost its owner's write bit gets it back, and the runs go on."""
        st.create(_run(workflow_name="noisy"))
        (isolated / "workflows" / "runs.db").chmod(0o444)
        (isolated / "workflows").chmod(0o555)
        st.create(_run(workflow_name="noisy"))
        assert st.list_runs(workflow_name="noisy")[1] == 2

    def test_a_run_the_gateway_has_only_in_its_wal_is_read_too(self, sealed, isolated) -> None:
        gateway = st._connect()
        try:
            st.create(_run(workflow_name="noisy"))
            assert (st.workflows_dir() / "runs.db-wal").stat().st_size, "the third is in the WAL"
            sealed()
            # In a process of its own, as the command is: one process shares its own open files.
            done = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    "from personalclaw.workflows import store; print(store.list_runs()[1])",
                ],
                capture_output=True,
                text=True,
                env={**os.environ, "PERSONALCLAW_HOME": str(isolated)},
                timeout=120,
            )
        finally:
            gateway.close()
        assert (done.stdout.strip(), done.returncode) == ("3", 0), done.stderr


class TestRunDirectory:
    def test_spec_round_trip(self) -> None:
        run = st.create(_run())
        st.write_spec(run.id, {"root": {"kind": "sequence"}})
        assert st.read_spec(run.id) == {"root": {"kind": "sequence"}}

    def test_missing_spec_reads_as_none(self) -> None:
        assert st.read_spec("absent01") is None

    def test_corrupt_spec_reads_as_none_rather_than_raising(self) -> None:
        run = st.create(_run())
        (st.run_dir(run.id) / "spec.json").write_text("{not json", encoding="utf-8")
        assert st.read_spec(run.id) is None

    def test_spec_history_is_one_file_per_version(self) -> None:
        """Append-only by construction — a concurrent writer cannot corrupt a prior
        entry, because it never opens one."""
        run = st.create(_run())
        st.write_spec_history(run.id, 1, {"ops": [], "actor": "chat"})
        st.write_spec_history(run.id, 2, {"ops": [{"op": "skip"}], "actor": "user"})
        files = sorted(p.name for p in (st.run_dir(run.id) / "spec_history").iterdir())
        assert files == ["v001.json", "v002.json"]

    def test_state_round_trip(self) -> None:
        run = st.create(_run())
        st.write_state(
            run.id,
            {
                "root": NodeInstance(path="root", state=InstanceState.DONE, epoch=2, attempt=1),
                "root.children[0]": NodeInstance(
                    path="root.children[0]",
                    state=InstanceState.DEGRADED,
                    degraded_reason="no_token",
                ),
            },
        )
        got = st.read_state(run.id)
        assert got["root"].state is InstanceState.DONE
        assert got["root"].epoch == 2
        assert got["root.children[0]"].degraded_reason == "no_token"

    def test_missing_state_reads_as_empty_meaning_nothing_ran(self) -> None:
        """The safe interpretation: the frontier recomputes readiness from the spec."""
        assert st.read_state("absent01") == {}

    def test_corrupt_state_reads_as_empty(self) -> None:
        run = st.create(_run())
        (st.run_dir(run.id) / "state.json").write_text("{{{", encoding="utf-8")
        assert st.read_state(run.id) == {}

    def test_output_is_keyed_by_path_hash(self) -> None:
        """Node paths contain brackets and dots and can be long — hashing keeps them
        filesystem-safe, and the caller never reconstructs the hash itself."""
        run = st.create(_run())
        ref = st.write_output(run.id, "root.children[0].body", {"findings": [1, 2]})
        assert ref.startswith("outputs/") and ref.endswith(".json")
        assert st.read_output(run.id, "root.children[0].body") == {"findings": [1, 2]}

    def test_distinct_paths_do_not_collide(self) -> None:
        run = st.create(_run())
        st.write_output(run.id, "root.children[0]", "a")
        st.write_output(run.id, "root.children[1]", "b")
        assert st.read_output(run.id, "root.children[0]") == "a"
        assert st.read_output(run.id, "root.children[1]") == "b"

    def test_missing_output_reads_as_none(self) -> None:
        run = st.create(_run())
        assert st.read_output(run.id, "root.never") is None


class TestArtifactOffload:
    """An offloaded body lives under `artifacts/`, read back by node path or by ref
    (confined to the run's own artifacts dir)."""

    def test_artifact_ref_is_not_an_outputs_ref(self) -> None:
        run = st.create(_run())
        ref = st.write_artifact(run.id, "root.children[0]", {"big": [1, 2, 3]})
        assert ref.startswith("artifacts/") and ref.endswith(".json")
        assert not ref.startswith("outputs/")

    def test_read_output_falls_back_to_artifacts(self) -> None:
        """A body written only to artifacts/ is still found by `read_output` — the fallback is
        what keeps every existing node-path reader working after an offload."""
        run = st.create(_run())
        st.write_artifact(run.id, "root.children[0]", {"big": "value"})
        assert st.read_output(run.id, "root.children[0]") == {"big": "value"}

    def test_read_artifact_round_trips_by_ref(self) -> None:
        run = st.create(_run())
        ref = st.write_artifact(run.id, "root.children[0]", {"payload": "x" * 100})
        assert st.read_artifact(run.id, ref) == {"payload": "x" * 100}

    def test_read_artifact_refuses_a_path_escape(self) -> None:
        """The ref reaches here from a model-authored template, so a `../` escape is refused
        rather than trusted — the provider only reads run-local artifacts."""
        run = st.create(_run())
        st.write_artifact(run.id, "root.a", {"secret": "in-run"})
        # Plant a file OUTSIDE the run's artifacts dir that an escape would try to reach.
        outside = st.run_dir(run.id).parent / "elsewhere.json"
        outside.write_text('{"output": "leaked"}', encoding="utf-8")
        assert st.read_artifact(run.id, "../elsewhere.json") is None
        assert st.read_artifact(run.id, "../../etc/passwd") is None

    def test_read_artifact_refuses_an_outputs_ref(self) -> None:
        """An `outputs/` ref is a non-offloaded value; `read_artifact` reads ONLY the artifacts
        root, so it returns None rather than reaching into outputs/."""
        run = st.create(_run())
        out_ref = st.write_output(run.id, "root.a", {"v": 1})
        assert st.read_artifact(run.id, out_ref) is None

    def test_read_artifact_missing_ref_is_none(self) -> None:
        run = st.create(_run())
        assert st.read_artifact(run.id, "artifacts/deadbeef.json") is None
        assert st.read_artifact(run.id, "") is None

    def test_archive_moves_an_offloaded_body(self) -> None:
        """A rewind archives an offloaded body too, so no stale artifact survives to be resolved
        through the read_output fallback."""
        run = st.create(_run())
        st.write_artifact(run.id, "root.a", {"big": "old"})
        rel = st.archive_output(run.id, "root.a", 2)
        assert rel.startswith("outputs/attic/v002/")
        assert (st.run_dir(run.id) / rel).is_file()
        # The live artifact is gone — read_output no longer resolves it.
        assert st.read_output(run.id, "root.a") is None


class TestAppendOnlyLogs:
    def test_append_and_read(self) -> None:
        run = st.create(_run())
        st.append_jsonl(run.id, "journal.jsonl", {"e": "start"})
        st.append_jsonl(run.id, "journal.jsonl", {"e": "done"})
        assert [r["e"] for r in st.read_jsonl(run.id, "journal.jsonl")] == ["start", "done"]

    def test_a_corrupt_line_is_skipped_not_fatal(self) -> None:
        """A crash mid-append leaves a half-written final line. Dropping it is correct;
        refusing the file would turn one lost event into a lost run."""
        run = st.create(_run())
        st.append_jsonl(run.id, "journal.jsonl", {"e": "one"})
        with (st.run_dir(run.id) / "journal.jsonl").open("a", encoding="utf-8") as fh:
            fh.write('{"e": "trunc\n')
        st.append_jsonl(run.id, "journal.jsonl", {"e": "three"})
        assert [r["e"] for r in st.read_jsonl(run.id, "journal.jsonl")] == ["one", "three"]

    def test_non_dict_lines_are_skipped(self) -> None:
        run = st.create(_run())
        with (st.run_dir(run.id) / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write('"just a string"\n[1,2]\n')
        st.append_jsonl(run.id, "events.jsonl", {"e": "real"})
        assert [r["e"] for r in st.read_jsonl(run.id, "events.jsonl")] == ["real"]

    def test_missing_log_reads_as_empty(self) -> None:
        assert st.read_jsonl("absent01", "journal.jsonl") == []


class TestStickyCancel:
    def test_cancel_intent_survives_a_restart(self) -> None:
        """A cancel issued while the gateway is down must still be honoured — which is
        why the intent is a file rather than in-memory state."""
        run = st.create(_run())
        assert st.cancel_requested(run.id) is False
        st.request_cancel(run.id)
        assert st.cancel_requested(run.id) is True  # a fresh read, no cached flag

    def test_clear_is_idempotent(self) -> None:
        run = st.create(_run())
        st.request_cancel(run.id)
        st.clear_cancel(run.id)
        st.clear_cancel(run.id)  # must not raise on an absent file
        assert st.cancel_requested(run.id) is False
