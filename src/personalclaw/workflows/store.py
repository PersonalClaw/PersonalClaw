"""Run store — lean SQLite rows for runs, and the on-disk run directory layout.

Same idiom as `loop/store.py`: WAL, a busy timeout, `CREATE TABLE IF NOT EXISTS` as the
additive migration ladder, and `sqlite3.Row` so reads are dict-like.

The split is deliberate. SQLite holds only what queries need — status, genealogy,
counters — and everything large (the spec, per-node outputs, the journal) lives in
`runs/<id>/` as atomically-written files. A run's journal is append-only and can reach
megabytes; putting it in a row would make every status poll pay for it.

The `(root_run_id, status)` index is what makes "show me this run tree" one query
instead of a recursive walk. Subworkflow spawns and forks propagate
`root_run_id`, so a whole tree shares one key.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from pathlib import Path
from typing import Any

from personalclaw import record_files
from personalclaw.atomic_write import atomic_json_write, atomic_write
from personalclaw.config import loader as config_loader
from personalclaw.record_ids import is_path_in_store
from personalclaw.sqlite_compat import connect, connect_or_read, sqlite3
from personalclaw.workflows.models import (
    NodeInstance,
    RunStatus,
    WorkflowRun,
)


def config_dir() -> Path:
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()


logger = logging.getLogger(__name__)


# ── paths ────────────────────────────────────────────────────────────────────


def workflows_dir() -> Path:
    return config_dir() / "workflows"


def runs_root() -> Path:
    return workflows_dir() / "runs"


def run_dir(run_id: str) -> Path:
    return runs_root() / run_id


def _db_path() -> Path:
    return workflows_dir() / "runs.db"


def new_run_id() -> str:
    """8 hex chars, matching the loop/artifact id convention."""
    return secrets.token_hex(4)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


# ── connection + schema ──────────────────────────────────────────────────────


def _connect() -> sqlite3.Connection:
    conn, may_write = connect_or_read(str(_db_path()), timeout=5.0)
    conn.row_factory = sqlite3.Row
    if not may_write:
        return conn  # a command in a sandbox: it reads the runs, and a change is refused
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
    except sqlite3.DatabaseError:
        logger.debug("could not set WAL/busy_timeout pragmas", exc_info=True)
    conn.execute("""CREATE TABLE IF NOT EXISTS runs (
            id TEXT PRIMARY KEY,
            workflow_name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft',
            spec_version INTEGER NOT NULL DEFAULT 1,
            inputs TEXT NOT NULL DEFAULT '{}',
            intent TEXT NOT NULL DEFAULT '',
            origin TEXT NOT NULL DEFAULT '{}',
            parent_run_id TEXT,
            root_run_id TEXT NOT NULL DEFAULT '',
            spawned_by_node_id TEXT,
            branch_key TEXT,
            forked_from TEXT,
            project_id TEXT NOT NULL DEFAULT '',
            mode TEXT NOT NULL DEFAULT 'background',
            budget TEXT NOT NULL DEFAULT '{}',
            pinned INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT '',
            started_at TEXT,
            completed_at TEXT,
            elapsed_seconds REAL NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            total_cost_usd REAL NOT NULL DEFAULT 0,
            unpriced_steps INTEGER NOT NULL DEFAULT 0,
            unpriced_allowed INTEGER NOT NULL DEFAULT 0,
            agent_count INTEGER NOT NULL DEFAULT 0,
            error_message TEXT NOT NULL DEFAULT '',
            attention TEXT,
            policy_overrides TEXT NOT NULL DEFAULT '{}',
            owner_username TEXT NOT NULL DEFAULT '',
            origin_harness TEXT NOT NULL DEFAULT '',
            loop_kind TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            extra TEXT NOT NULL DEFAULT '{}',
            caller_key TEXT NOT NULL DEFAULT '',
            caller_digest TEXT NOT NULL DEFAULT ''
        )""")
    # There is no DROP path, and the retirement of `task_list_id` deliberately
    # does not add one (the same posture as the `total_cycles` in `loop/store.py`). A
    # home created before that change keeps the column: the INSERT/UPDATE name their columns
    # explicitly (so the vestigial one takes its `NOT NULL DEFAULT ''`), reads go through
    # `_row_to_run`, which materializes only `_COLUMNS`, and nothing writes it any more — so
    # a stale column is inert rather than a second source of truth. Rewriting the table to
    # drop it would buy nothing and would make a pre-change snapshot's `runs` rows
    # unrestorable in BOTH directions (`snapshot._merge_sqlite_attach` does
    # `INSERT OR IGNORE … SELECT *`, which skips a table whose column set differs); leaving
    # it converges instead. Pinned by `test_workflows_store.py::TestRetiredTaskListId`.
    #
    # The ADD direction of the same additive ladder, following `loop/store.py`'s
    # `_ensure_columns` (the file whose idiom this store's docstring claims): a home created
    # before a column existed gains it here, with the SAME default the fresh DDL declares, so
    # a migrated row behaves exactly like a fresh one. Without this, the column-named INSERT
    # above would fail on every pre-change home. Pinned by
    # `test_workflows_store.py::TestPolicyOverridesLegacySchema`.
    # `owner_username`/`origin_harness` join the same additive ladder, with the SAME
    # defaults the fresh DDL declares — a home created before this change gains them empty, which
    # `WorkflowRun.belongs_to` reads as the owner's, so a solo install is unchanged.
    # `loop_kind`/`title` likewise: a pre-change run gains them empty, which reads as "not a loop",
    # which is what every run created before the loop door recorded them was.
    # The booked dollars and the unpriced counts likewise, at zero: a run's controller charges them
    # again from its ledger whenever it starts (`RunController._prepare`), so a pre-change run
    # reads its real spend as soon as anything drives it.
    _ensure_columns(
        conn,
        {
            "policy_overrides": "TEXT NOT NULL DEFAULT '{}'",
            "owner_username": "TEXT NOT NULL DEFAULT ''",
            "origin_harness": "TEXT NOT NULL DEFAULT ''",
            "loop_kind": "TEXT NOT NULL DEFAULT ''",
            "title": "TEXT NOT NULL DEFAULT ''",
            "total_cost_usd": "REAL NOT NULL DEFAULT 0",
            "unpriced_steps": "INTEGER NOT NULL DEFAULT 0",
            "unpriced_allowed": "INTEGER NOT NULL DEFAULT 0",
            "caller_key": "TEXT NOT NULL DEFAULT ''",
            "caller_digest": "TEXT NOT NULL DEFAULT ''",
        },
    )
    # The run-tree query. Without it, listing a tree scans the table.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_root_status ON runs(root_run_id, status)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_runs_name_created ON runs(workflow_name, created_at)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_status ON runs(status)")
    # The loop listing (`list_loop_runs`) selects on it every time a loop surface polls.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_loop_kind ON runs(loop_kind, created_at)")
    # The runs a run's steps started (`started_runs`), read on every step of a capped run.
    conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_parent ON runs(parent_run_id)")
    # The run a caller's retry key started (`run_for_caller_key`), read on every keyed start; one
    # run a key, so two starts under it at once make one (`CallerKeyTaken`).
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_runs_caller_key_once ON runs(caller_key) "
        "WHERE caller_key != ''"
    )
    conn.commit()
    return conn


def _ensure_columns(conn: sqlite3.Connection, cols: dict[str, str]) -> None:
    """ALTER TABLE ADD COLUMN for any missing column (SQLite has no ADD-IF-NOT-EXISTS)."""
    try:
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(runs)").fetchall()}
    except sqlite3.DatabaseError:
        return
    for name, decl in cols.items():
        if name not in existing:
            try:
                conn.execute(f"ALTER TABLE runs ADD COLUMN {name} {decl}")
            except sqlite3.DatabaseError:
                logger.debug("could not add column %s", name, exc_info=True)


_COLUMNS = (
    "id",
    "workflow_name",
    "status",
    "spec_version",
    "inputs",
    "intent",
    "origin",
    "parent_run_id",
    "root_run_id",
    "spawned_by_node_id",
    "branch_key",
    "forked_from",
    "project_id",
    "mode",
    "budget",
    "pinned",
    "created_at",
    "started_at",
    "completed_at",
    "elapsed_seconds",
    "total_tokens",
    "total_cost_usd",
    "unpriced_steps",
    "unpriced_allowed",
    "agent_count",
    "error_message",
    "attention",
    "policy_overrides",
    "owner_username",
    "origin_harness",
    "loop_kind",
    "title",
    "extra",
)

#: Columns stored as JSON text. Listed once so the row↔model mapping can't drift.
_JSON_COLUMNS = frozenset(
    {"inputs", "origin", "forked_from", "budget", "attention", "policy_overrides", "extra"}
)


def _row_to_run(row: sqlite3.Row) -> WorkflowRun:
    d: dict[str, Any] = {}
    for col in _COLUMNS:
        val = row[col]
        if col in _JSON_COLUMNS:
            if val in (None, ""):
                d[col] = None if col in ("forked_from", "attention") else {}
            else:
                try:
                    d[col] = json.loads(val)
                except (TypeError, ValueError):
                    # A corrupt JSON cell must not make the whole run unreadable —
                    # the run row is how a user finds a broken run to delete it.
                    logger.warning("run %s: corrupt %s cell", row["id"], col)
                    d[col] = None if col in ("forked_from", "attention") else {}
        elif col == "pinned":
            d[col] = bool(val)
        else:
            d[col] = val
    extra = d.pop("extra", {}) or {}
    run = WorkflowRun.from_dict(d)
    run.extra = extra if isinstance(extra, dict) else {}
    return run


def _run_to_params(run: WorkflowRun) -> dict[str, Any]:
    d = run.to_dict()
    params: dict[str, Any] = {}
    for col in _COLUMNS:
        if col == "extra":
            params[col] = json.dumps(run.extra or {})
            continue
        val = d.get(col)
        if col in _JSON_COLUMNS:
            params[col] = json.dumps(val) if val is not None else None
        elif col == "pinned":
            params[col] = 1 if val else 0
        else:
            params[col] = val
    return params


# ── run CRUD ─────────────────────────────────────────────────────────────────


def ids_with_mode(db: Path, mode: str) -> list[str]:
    """The ids of the runs in the ledger at *db*, a home's or a copy of one, whose record names
    *mode* as the memory mode it inherited (:func:`runs_with_mode`'s test, of any ledger). None
    when no ledger it can read is there."""
    from personalclaw.workflows.ownership import RUN_MODE_KEY

    if not Path(db).is_file():
        return []
    conn = connect(str(db), timeout=5.0)
    try:
        rows = conn.execute(
            "SELECT id, extra FROM runs WHERE extra LIKE ? ORDER BY id", (f'%"{mode}"%',)
        ).fetchall()
    except sqlite3.DatabaseError:
        return []
    finally:
        conn.close()
    ids: list[str] = []
    for run_id, extra in rows:
        try:
            recorded = json.loads(extra or "{}")
        except ValueError:
            continue
        if isinstance(recorded, dict) and recorded.get(RUN_MODE_KEY) == mode:
            ids.append(str(run_id))
    return ids


def drop_runs(db: Path, run_ids: list[str]) -> int:
    """Delete the rows of *run_ids* from the ledger at *db*: a snapshot's copy of it, which leaves
    them out. Their bytes go too: the pages they were on are overwritten, and the file is written
    again without the free ones (``VACUUM``). Returns how many it deleted."""
    if not run_ids or not Path(db).is_file():
        return 0
    conn = connect(str(db), timeout=5.0)
    try:
        conn.execute("PRAGMA secure_delete = ON")
        with conn:
            dropped = conn.executemany("DELETE FROM runs WHERE id = ?", [(i,) for i in run_ids])
        conn.execute("VACUUM")
        return int(dropped.rowcount or 0)
    finally:
        conn.close()


class CallerKeyTaken(Exception):
    """A run is already kept under the caller key :func:`create` was given."""


def create(run: WorkflowRun, *, caller_key: str = "", caller_digest: str = "") -> WorkflowRun:
    """Insert a run row and make its directory. Idempotent on the directory so a
    retried create after a crash does not fail.

    *caller_key* is the retry key a caller started it under, kept with it beside *caller_digest*
    (what the caller asked for) so a retry finds it for as long as the run is kept
    (:func:`run_for_caller_key`). They are columns of their own, outside the run's model: written
    once here, and no save touches them. One run a key: a create under a key a run already holds
    raises :class:`CallerKeyTaken`."""
    if not run.id:
        run.id = new_run_id()
    if not run.root_run_id:
        run.root_run_id = run.id
    if not run.created_at:
        run.created_at = _now()
    # Stamp attribution from the shipped primitives, at the ONE creation seam (like
    # `created_at`/`root_run_id` above). Empty stays empty when there is nothing to stamp —
    # `current_username()` returns "" with no username configured (today's solo behaviour), and a
    # caller that pre-set either field (a foreign-authored fixture, a replayed row) keeps it.
    if not run.owner_username:
        from personalclaw.identity import current_username

        run.owner_username = current_username()
    if not run.origin_harness:
        from personalclaw.durability.home_paths import LinkInTheWay
        from personalclaw.durability.shards import machine_id

        try:
            run.origin_harness = machine_id(config_dir())
        except LinkInTheWay:
            # Origin attribution decorates the run and never stops it: an id the home holds behind
            # a link is unread, so the run is this harness's ("").
            run.origin_harness = ""
    # Who asked for it, when someone other than the owner did (`memory_writes.asker`): its work
    # keeps that for as long as it lasts, after the turn that started it has ended and after a
    # restart (`lasting_work`). A caller that recorded it already keeps its own: a sub-run or a
    # fork (its parent's), a batch the owner allowed (the turn that asked for it).
    from personalclaw import lasting_work, memory_writes

    if lasting_work.ASKED_BY not in (run.extra or {}):
        someone = memory_writes.asker()
        if someone:
            run.extra = {**(run.extra or {}), lasting_work.ASKED_BY: someone}
    conn = _connect()
    try:
        named = (*_COLUMNS, "caller_key", "caller_digest")
        cols = ", ".join(named)
        placeholders = ", ".join(f":{c}" for c in named)
        params = {**_run_to_params(run), "caller_key": caller_key, "caller_digest": caller_digest}
        try:
            conn.execute(f"INSERT INTO runs ({cols}) VALUES ({placeholders})", params)
        except sqlite3.IntegrityError:
            if caller_key and run_for_caller_key(caller_key) is not None:
                raise CallerKeyTaken(caller_key) from None
            raise
        conn.commit()
    finally:
        conn.close()
    run_dir(run.id).mkdir(parents=True, exist_ok=True)
    return run


def release_caller_key(run_id: str) -> None:
    """Let go of the retry key the run *run_id* was made under (:func:`create`): it was never
    launched, so the key answers no retry with it."""
    conn = _connect()
    try:
        conn.execute("UPDATE runs SET caller_key = '', caller_digest = '' WHERE id = ?", (run_id,))
        conn.commit()
    finally:
        conn.close()


def run_for_caller_key(caller_key: str) -> tuple[str, str] | None:
    """The run kept under the retry key *caller_key* (:func:`create`) and the digest of what its
    caller asked for; ``None`` when no run kept is."""
    if not caller_key:
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT id, caller_digest FROM runs WHERE caller_key = ?", (caller_key,)
        ).fetchone()
    finally:
        conn.close()
    return (str(row["id"]), str(row["caller_digest"] or "")) if row is not None else None


def get(run_id: str) -> WorkflowRun | None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    finally:
        conn.close()
    return _row_to_run(row) if row else None


def session_key_of(run_id: str) -> str | None:
    """The session key the run *run_id* was started for (its origin's), or ``None`` when there is
    no such run: whose run it is, and nothing else of it."""
    run = get(run_id)
    return run.origin.session_key if run is not None else None


def save(run: WorkflowRun) -> WorkflowRun:
    """Upsert. The engine's tick loop is the only writer of terminal status,
    but every caller uses this same path — the ownership rule is enforced there, not by
    hiding the setter."""
    conn = _connect()
    try:
        assignments = ", ".join(f"{c} = :{c}" for c in _COLUMNS if c != "id")
        cur = conn.execute(f"UPDATE runs SET {assignments} WHERE id = :id", _run_to_params(run))
        if cur.rowcount == 0:
            cols = ", ".join(_COLUMNS)
            placeholders = ", ".join(f":{c}" for c in _COLUMNS)
            conn.execute(f"INSERT INTO runs ({cols}) VALUES ({placeholders})", _run_to_params(run))
        conn.commit()
    finally:
        conn.close()
    return run


def overwrite(runs: list[WorkflowRun]) -> None:
    """Write *runs* over their rows, leaving nothing of what they replaced in the database's
    files. For a rewrite that takes something out of a record (``input_secrets.redact_home``);
    every other write is :func:`save`.

    An update leaves the old copy of a row in the file's free space, and every save a run's
    controller made left one more, so the file is rebuilt (``VACUUM``) and the write-ahead log
    folded in and emptied."""
    if not runs:
        return
    conn = _connect()
    try:
        assignments = ", ".join(f"{c} = :{c}" for c in _COLUMNS if c != "id")
        for run in runs:
            conn.execute(f"UPDATE runs SET {assignments} WHERE id = :id", _run_to_params(run))
        conn.commit()
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()


def all_runs() -> list[WorkflowRun]:
    """Every run of this home, oldest first."""
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM runs ORDER BY created_at, id").fetchall()
    finally:
        conn.close()
    return [_row_to_run(r) for r in rows]


def list_runs(
    *,
    workflow_name: str = "",
    status: str | RunStatus = "",
    root_run_id: str = "",
    project_id: str = "",
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[WorkflowRun], int]:
    """Filtered, paginated run list plus the total for that filter."""
    where: list[str] = []
    params: list[Any] = []
    if workflow_name:
        where.append("workflow_name = ?")
        params.append(workflow_name)
    if project_id:
        where.append("project_id = ?")
        params.append(project_id)
    if status:
        where.append("status = ?")
        params.append(status.value if isinstance(status, RunStatus) else str(status))
    if root_run_id:
        where.append("root_run_id = ?")
        params.append(root_run_id)
    clause = f" WHERE {' AND '.join(where)}" if where else ""
    conn = _connect()
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM runs{clause}", params).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM runs{clause} ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            [*params, max(1, limit), max(0, offset)],
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_run(r) for r in rows], int(total)


def started_runs(run_id: str) -> list[WorkflowRun]:
    """The runs *run_id*'s steps started and left running (a `run-workflow` step's,
    ``spawned_by_node_id``), oldest first. Not a subworkflow's run, which the step that started it
    waits for, nor a fork, which continues a run rather than being its work."""
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM runs WHERE parent_run_id = ? AND spawned_by_node_id IS NOT NULL "
            "ORDER BY created_at, id",
            (run_id,),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_run(r) for r in rows]


def active_runs() -> list[WorkflowRun]:
    """Runs the engine should still be driving. Used by crash recovery at startup."""
    live = (RunStatus.RUNNING.value, RunStatus.PAUSED.value, RunStatus.NEEDS_INPUT.value)
    conn = _connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM runs WHERE status IN ({','.join('?' * len(live))})", live
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_run(r) for r in rows]


def runs_with_mode(mode: str) -> list[WorkflowRun]:
    """Every run, live or ended, whose record names *mode* as the memory mode it inherited from
    the chat that started it (``ownership.RUN_MODE_KEY`` in ``extra``).

    The stored text is a prefilter, and each record it finds is read and asked: ``extra`` is JSON
    this module writes, so the mode is one of its quoted values, and a run with nothing to match is
    never parsed. JSON functions are not used, since not every platform's SQLite has them."""
    from personalclaw.workflows.ownership import RUN_MODE_KEY

    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM runs WHERE extra LIKE ? ORDER BY created_at, id",
            (f'%"{mode}"%',),
        ).fetchall()
    finally:
        conn.close()
    runs = [_row_to_run(r) for r in rows]
    return [run for run in runs if run.extra.get(RUN_MODE_KEY) == mode]


def list_loop_runs(*, project_id: str = "", kind: str = "") -> list[WorkflowRun]:
    """Every run started as a LOOP (``loop_kind`` set), newest first — the run half of the ONE
    loop listing (``GET /api/loops``), which unions these with the loop-table rows.

    Deliberately unpaginated, like the loop-table listing it is unioned with: the loop surfaces
    count and filter the whole list client-side (Active/Ongoing/Done), and a page boundary would
    make those counts disagree with the rows.

    Returns nothing when the store does not exist yet, WITHOUT opening it — the same reason as
    :func:`def_names`: the loop list is polled from Home, and asking "are there any run-backed
    loops?" must not mint an empty ``runs.db`` on a gateway that has never started a run.
    """
    if not _db_path().is_file():
        return []
    where = ["loop_kind != ''"]
    params: list[Any] = []
    if project_id:
        where.append("project_id = ?")
        params.append(project_id)
    if kind:
        where.append("loop_kind = ?")
        params.append(kind)
    conn = _connect()
    try:
        rows = conn.execute(
            f"SELECT * FROM runs WHERE {' AND '.join(where)} ORDER BY created_at DESC, id DESC",
            params,
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_run(r) for r in rows]


def delete(run_id: str) -> bool:
    """Remove the row. The DIRECTORY sweep is retention's job — it has to
    enumerate every sibling artifact kind and refuse paths escaping the run dir, which
    is more than a delete belongs doing."""
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def count_for_def(workflow_name: str) -> int:
    conn = _connect()
    try:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM runs WHERE workflow_name = ?", (workflow_name,)
            ).fetchone()[0]
        )
    finally:
        conn.close()


def def_names() -> list[str]:
    """Every workflow def that currently has runs, ordered.

    Read from the RUNS table rather than the template registry: retention operates on what is
    stored, and a def whose template was deleted still has rows and directories on disk — those
    are exactly the ones a registry-driven sweep would leave behind forever.

    Returns nothing when the store does not exist yet, WITHOUT opening it: `_connect` creates the
    directory and the whole schema, so the scheduled retention sweep that calls this every tick
    would otherwise mint an empty `runs.db` on a gateway that has never run a workflow. Asking
    "which defs have runs?" must not create the store that answers.
    """
    if not _db_path().is_file():
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT DISTINCT workflow_name FROM runs WHERE workflow_name IS NOT NULL "
            "AND workflow_name != '' ORDER BY workflow_name"
        ).fetchall()
    finally:
        conn.close()
    return [str(r[0]) for r in rows]


def set_policy_overrides(run_id: str, overrides: dict[str, Any]) -> WorkflowRun | None:
    """Persist a run's sparse ``SupervisorPolicy`` overlay.

    The caller passes ONLY the knobs the user overrode; the dict REPLACES the stored overlay,
    so ``{}`` clears every override and the run falls back to its kind/template defaults —
    the sparse contract: a run that overrides nothing persists nothing.

    THE WRITE SIDE IS STRICT WHERE THE READ SIDE IS TOLERANT, and the asymmetry is the
    contract, not an accident. An unknown key is refused HERE, loudly, because this is the
    one seam where a typo still has an author to complain to — persisted silently, it would
    resolve to nothing forever while the user believes the knob is set. The read side
    (`models.WorkflowRun.from_dict`, `supervisor_policy.apply_policy_overrides`) must stay
    tolerant of the same shape, because there the unknown key has a DIFFERENT cause: a core
    downgraded under a run written by a newer one, which must neither crash nor drop the
    newer key on re-save. A narrow single-column UPDATE, like `loop/store.py`'s
    ``update_spec``, so a concurrent engine save of the row's other columns is not clobbered.

    The production caller is the prelaunch write surface: ``PUT
    /api/workflows/runs/{run_id}/policy-overrides`` (`handlers.api_run_policy_overrides`),
    via `service.set_policy_overrides` — which owns the prelaunch PHASE gate and records
    the two reasons that gate is forced. This function stays gate-free on purpose: it is
    the storage contract, and the lifecycle gate lives one layer up where the run's
    status is already being read.

    Returns the updated run, or ``None`` when no such row exists.
    """
    # Lazy, mirroring `loop/files.py`'s lazy `list_all`: the store is imported by nearly
    # everything, and the policy module pulls in the loop/guardrails import chains.
    from personalclaw.workflows.supervisor_policy import OVERRIDABLE_POLICY_KEYS

    unknown = set(overrides) - OVERRIDABLE_POLICY_KEYS
    if unknown:
        raise ValueError(
            f"unknown policy override key(s) {sorted(unknown)} — "
            f"the overridable set is {sorted(OVERRIDABLE_POLICY_KEYS)}"
        )
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE runs SET policy_overrides = ? WHERE id = ?",
            (json.dumps(dict(overrides)), run_id),
        )
        conn.commit()
    finally:
        conn.close()
    return get(run_id) if cur.rowcount else None


# ── run directory: spec, state, outputs ──────────────────────────────────────


def write_spec(run_id: str, spec: dict[str, Any]) -> Path:
    """The live run spec. Separate from the def so a mid-flight mutation edits THIS
    run without touching the template every other run shares."""
    path = run_dir(run_id) / "spec.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(spec, indent=2, ensure_ascii=False))
    return path


def read_spec(run_id: str) -> dict[str, Any] | None:
    path = run_dir(run_id) / "spec.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("run %s: unreadable spec.json", run_id, exc_info=True)
        return None


def write_spec_history(run_id: str, version: int, record: dict[str, Any]) -> Path:
    """One record per mutation: `{ops, actor, ts, hash}`. Append-only by construction —
    each version is its own file, so a concurrent writer cannot corrupt a prior entry."""
    path = run_dir(run_id) / "spec_history" / f"v{version:03d}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(record, indent=2, ensure_ascii=False))
    return path


#: In the record of a run's first edit (:func:`write_spec_history`): whether the spec the run
#: started from ran as a version of its owner's (`versions.hers`), read just before the edit.
STARTED_YOURS = "started_as_yours"


def first_edit(run_id: str) -> dict[str, Any] | None:
    """The record of the first edit of the run *run_id* after it started, or None when nothing
    edited it: each edit's commit keeps one (:func:`write_spec_history`), and the run's spec is
    then no longer the one it started from. A record that cannot be read reads as ``{}``: an edit,
    of a start nothing can tell."""
    try:
        kept = sorted((run_dir(run_id) / "spec_history").glob("v*.json"))
    except OSError:
        return None
    if not kept:
        return None
    try:
        record = json.loads(kept[0].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def write_state(run_id: str, instances: dict[str, NodeInstance]) -> Path:
    path = run_dir(run_id) / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"instances": {p: inst.to_dict() for p, inst in instances.items()}}
    atomic_write(path, json.dumps(payload, indent=2, ensure_ascii=False))
    return path


def read_state(run_id: str) -> dict[str, NodeInstance]:
    """Missing or corrupt state reads as empty rather than raising: an empty instance
    map means "nothing has run", which is the safe interpretation — the frontier
    recomputes from the spec and re-derives what is ready."""
    path = run_dir(run_id) / "state.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("run %s: unreadable state.json", run_id, exc_info=True)
        return {}
    out: dict[str, NodeInstance] = {}
    for p, d in (raw.get("instances") or {}).items():
        inst = NodeInstance.from_dict(d)
        if not inst.path:
            inst.path = str(p)
        out[str(p)] = inst
    return out


def _output_filename(node_path: str) -> str:
    """Hash the node path: `root.children[0].body` has characters that are awkward in a
    filename, and deep paths would exceed length limits."""
    import hashlib

    return hashlib.sha256(node_path.encode("utf-8")).hexdigest()[:16] + ".json"


def write_output(run_id: str, node_path: str, output: Any) -> str:
    """Persist one node's structured output. Returns the run-relative ref stored on the
    instance, so a reader never reconstructs the hash."""
    rel = f"outputs/{_output_filename(node_path)}"
    path = run_dir(run_id) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        path,
        json.dumps({"node_path": node_path, "output": output}, indent=2, ensure_ascii=False),
    )
    return rel


def write_artifact(run_id: str, node_path: str, output: Any) -> str:
    """Persist an OFFLOADED node output under `runs/<id>/artifacts/`.

    Same envelope and same path-hash as :func:`write_output`, so :func:`read_output` finds
    an offloaded body by node path with no extra bookkeeping. The distinction is the
    directory: a body the journal spilled (oversize or binary) lives here, and its ref does
    NOT start with `outputs/` — which is the signal every reader uses to know it is a pointer
    to fetch on demand (`{{nodes.x.artifact}}`, the `artifact_inspect` provider) rather than a
    value to inline.
    """
    rel = f"artifacts/{_output_filename(node_path)}"
    path = run_dir(run_id) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(
        path,
        json.dumps({"node_path": node_path, "output": output}, indent=2, ensure_ascii=False),
    )
    return rel


def read_artifact(run_id: str, ref: str) -> Any:
    """Read an offloaded artifact body by its run-relative ref, confined to `artifacts/`.

    The ref reaches here from a template binding a model may have authored (via
    `{{nodes.x.artifact}}`), so it is NOT trusted: the resolved path must sit inside this
    run's `artifacts/` directory or the read is refused. A `../` escape, an absolute path, or
    a pointer into `outputs/` all resolve outside the artifacts root and return None — the
    provider only ever reads run-local offloaded outputs.
    """
    if not ref:
        return None
    root = run_dir(run_id).resolve()
    art_root = (root / "artifacts").resolve()
    try:
        target = (root / ref).resolve()
        target.relative_to(art_root)
    except (ValueError, OSError):
        # relative_to raises when the resolved path escapes the artifacts root — the whole
        # point of the confinement check.
        return None
    if not target.is_file():
        return None
    try:
        return json.loads(target.read_text(encoding="utf-8")).get("output")
    except (OSError, ValueError):
        logger.warning("run %s: unreadable artifact %s", run_id, ref, exc_info=True)
        return None


def archive_output(run_id: str, node_path: str, version: int) -> str:
    """Move a node's output into `outputs/attic/v<NNN>/` before a rewind overwrites it.

    ARCHIVED, not deleted. A rewind that discarded the prior answer would make
    the edit irreversible and leave a reader unable to see what the run used to say. Named
    by the spec version that superseded it, so the attic reads as a history rather than a
    pile of orphans.

    An OFFLOADED body lives under `artifacts/`, not `outputs/`; it is archived from
    there too, into the SAME attic, so a rewind leaves no stale artifact a later read could
    resolve through the `outputs/`→`artifacts/` fallback.

    Returns the archive path, or "" when there was nothing to move.
    """
    filename = _output_filename(node_path)
    src = run_dir(run_id) / "outputs" / filename
    if not src.is_file():
        src = run_dir(run_id) / "artifacts" / filename
    if not src.is_file():
        return ""
    rel = f"outputs/attic/v{version:03d}/{filename}"
    dest = run_dir(run_id) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        src.replace(dest)
    except OSError:
        logger.warning("run %s: could not archive output for %s", run_id, node_path)
        return ""
    return rel


def read_output(run_id: str, node_path: str) -> Any:
    """A node's stored output, or None.

    Checks `outputs/` first, then falls back to `artifacts/` — an oversized or binary output
    the journal spilled lives in the latter. One path-hash, two candidate directories,
    so every existing caller reads an offloaded body back transparently.
    """
    filename = _output_filename(node_path)
    for sub in ("outputs", "artifacts"):
        path = run_dir(run_id) / sub / filename
        if not path.is_file():
            continue
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("output")
        except (OSError, ValueError):
            logger.warning("run %s: unreadable output for %s", run_id, node_path, exc_info=True)
            return None
    return None


def ledger_file(run_id: str, filename: str) -> Path:
    """Where the run keeps its journal or event log *filename* (``LedgerStore.ledger_file``)."""
    return run_dir(run_id) / filename


def append_jsonl(run_id: str, filename: str, record: dict[str, Any]) -> None:
    """Append to the journal or event log. Plain append rather than atomic_write: these
    files are append-only by contract and a rewrite would be O(size) per event."""
    path = ledger_file(run_id, filename)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def read_jsonl(run_id: str, filename: str) -> list[dict[str, Any]]:
    """Read an append-only log, skipping corrupt lines. A half-written final line is
    expected after a crash — dropping it is correct, refusing the whole file is not."""
    path = ledger_file(run_id, filename)
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            logger.debug("run %s: skipping corrupt line in %s", run_id, filename)
            continue
        if isinstance(rec, dict):
            out.append(rec)
    return out


# ── cancel intent (sticky) ───────────────────────────────────────────────────


def request_cancel(run_id: str, *, reason: str = "") -> None:
    """Persist a CANCEL *intent*. Sticky on purpose: a cancel issued while the gateway
    is down must still be honoured on restart, so it is a file rather than memory.

    *reason* is why the run is being stopped, as a clause ("its loop “Release notes” was
    stopped"), when something other than its owner's Cancel stops it. It rides the intent, so
    the controller that applies the cancel, in this process or after a restart, says why
    (:func:`cancel_reason`). A Cancel the owner pressed carries none."""
    path = run_dir(run_id) / "CANCEL"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps({"requested_at": _now(), "reason": reason}))


def cancel_requested(run_id: str) -> bool:
    return (run_dir(run_id) / "CANCEL").is_file()


def cancel_reason(run_id: str) -> str:
    """Why the sticky cancel was asked for (:func:`request_cancel`), or "" for none."""
    try:
        record = json.loads((run_dir(run_id) / "CANCEL").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(record.get("reason") or "") if isinstance(record, dict) else ""


def clear_cancel(run_id: str) -> None:
    (run_dir(run_id) / "CANCEL").unlink(missing_ok=True)


def request_pause(run_id: str) -> None:
    """Persist a PAUSE intent — a file, for the same two reasons as :func:`request_cancel`.

    Sticky, so a paused run STAYS paused across a gateway restart (the watchdog does not re-adopt
    it) instead of silently resuming. And a file rather than a key on the row, because the live
    controller rewrites the whole row from its in-memory copy on every save: an intent written
    into ``extra`` by a request handler was overwritten by the next tick, which is how the old
    ``extra["pause_requested"]`` flag could never be read by anything (#370).
    """
    path = run_dir(run_id) / "PAUSE"
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, _now())


def pause_requested(run_id: str) -> bool:
    return (run_dir(run_id) / "PAUSE").is_file()


def clear_pause(run_id: str) -> None:
    (run_dir(run_id) / "PAUSE").unlink(missing_ok=True)


#: The caps its owner set for a run that has not yet taken them (:func:`request_budget`).
BUDGET_FILE = "BUDGET.json"


def request_budget(run_id: str, budget: dict[str, Any]) -> None:
    """Persist the caps a run's owner set as she resumed it (``service.resume_run``): an INTENT
    the tick loop applies at its next step (`RunController._step`), for the reason a pause is one —
    the live controller rewrites the whole row from its in-memory copy on every save, so a cap
    written onto the row by a request handler would be overwritten by the next tick. A file, so a
    run resumed while the gateway restarts takes the caps it was resumed with."""
    path = run_dir(run_id) / BUDGET_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(budget))


def budget_request(run_id: str) -> dict[str, Any] | None:
    """The caps its owner set that the run has not taken yet, or ``None`` when there are none.

    Caps that cannot be read are dropped, logged, and the run keeps the caps it had: they are not
    caps anybody can be said to have set, and the run then pauses at its budget again, where she
    sets them once more."""
    path = run_dir(run_id) / BUDGET_FILE
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict):
        logger.warning("run %s: dropped an unreadable %s", run_id, BUDGET_FILE)
        path.unlink(missing_ok=True)
        return None
    return data


def clear_budget_request(run_id: str) -> None:
    (run_dir(run_id) / BUDGET_FILE).unlink(missing_ok=True)


#: The run's queue of steering instructions not yet taken (:func:`queue_steering`).
STEERING_FILE = "STEERING.json"


def _queued(path: Path) -> list[dict[str, Any]]:
    """The instructions in the queue file at *path*; one that cannot be read holds none."""
    try:
        queued = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return (
        [entry for entry in queued if isinstance(entry, dict)] if isinstance(queued, list) else []
    )


def queue_steering(run_id: str, text: str) -> int:
    """Queue one steering instruction on the run — an INTENT, in the run's folder, for the reason
    a pause is (:func:`request_pause`): the live controller rewrites the whole row from its own copy
    on every save, so an instruction a request handler wrote into ``extra`` was gone at the
    controller's next step, and steering a running loop did nothing. Appended under the queue's
    lock, so two at once both land, in order. Returns how many are queued."""
    path = run_dir(run_id) / STEERING_FILE
    with record_files.locked(path):
        queued = [*_queued(path), {"text": text, "queued_at": _now()}]
        atomic_json_write(path, queued)
    return len(queued)


def pending_steering(run_id: str) -> list[dict[str, Any]]:
    """The steering instructions queued on the run and not yet taken, oldest first."""
    return _queued(run_dir(run_id) / STEERING_FILE)


def take_steering(run_id: str) -> list[dict[str, Any]]:
    """Take every queued steering instruction, oldest first, leaving the queue empty: what the
    tick loop does at the iteration boundary that acts on them."""
    path = run_dir(run_id) / STEERING_FILE
    if not path.is_file():
        return []
    with record_files.locked(path):
        taken = _queued(path)
        path.unlink(missing_ok=True)
    return taken


#: Why a restore holds a run it brought back running, and one it brought back queued to start.
RESTORED_RUNNING = (
    "Restored from a backup while it was running. It may have gone on after the backup was "
    "taken, on the machine it ran on or here, so it waits for you: Resume runs the rest of it "
    "from where the backup left it."
)
RESTORED_QUEUED = (
    "Restored from a backup before it started. It may have started since, on the machine it was "
    "queued on, so it waits for you: Resume starts it."
)


def hold_restored(home: Path) -> list[str]:
    """Hold every run the ledger in *home* has in flight, or queued to start, as a restore has
    just written it: paused, with the sticky intent :func:`request_pause` writes, which keeps the
    watchdog from adopting it until someone presses Resume, and the reason as its error
    (:data:`RESTORED_RUNNING`, :data:`RESTORED_QUEUED`). Returns the ids it held.

    🔴 A restore brings back a moment in the past. The watchdog adopts every active run it finds
    and resumes it from its journal, and drains every queued start, so a run the archive held
    running ran the steps it took after that moment a second time — here, and on the machine it
    ran on when the archive came from another one. Held, it waits for the owner, who can see what
    it did and resume it.

    Reads and writes *home*'s own files, not the active home's: the restore names the home it
    wrote. A run paused with the intent — by its owner, or held by an earlier restore — is held
    already and left as it was. A row whose id names no folder inside ``runs/``
    (``record_ids.is_path_in_store``) is cancelled with the reason instead, since no intent can
    hold it.
    """
    from personalclaw.workflows.overlap import QUEUED_KEY

    db = Path(home) / "workflows" / "runs.db"
    if not db.is_file():
        return []
    runs = Path(home) / "workflows" / "runs"
    held: list[str] = []
    conn = connect(str(db), timeout=5.0)
    try:
        try:
            rows = conn.execute(
                "SELECT id, status, extra FROM runs WHERE status IN (?, ?, ?, ?)",
                (
                    RunStatus.RUNNING.value,
                    RunStatus.PAUSED.value,
                    RunStatus.NEEDS_INPUT.value,
                    RunStatus.DRAFT.value,
                ),
            ).fetchall()
        except sqlite3.DatabaseError:
            # No ledger the watchdog could read either: nothing in it would be picked up.
            logger.warning("hold_restored: %s holds no run ledger it can read", db)
            return []
        for run_id, status, extra in rows:
            try:
                queued = bool(json.loads(extra or "{}").get(QUEUED_KEY))
            except (ValueError, AttributeError):
                queued = False
            if status == RunStatus.DRAFT.value and not queued:
                continue  # a hand-made draft runs only when someone starts it
            reason = RESTORED_QUEUED if status == RunStatus.DRAFT.value else RESTORED_RUNNING
            run_id = str(run_id or "")
            if not is_path_in_store(runs, run_id):
                conn.execute(
                    "UPDATE runs SET status = ?, error_message = ? WHERE id = ?",
                    (RunStatus.CANCELLED.value, reason, run_id),
                )
                continue
            if status == RunStatus.PAUSED.value and (runs / run_id / "PAUSE").is_file():
                continue  # paused with the intent, which the watchdog honours: held already
            conn.execute(
                "UPDATE runs SET status = ?, error_message = ? WHERE id = ?",
                (RunStatus.PAUSED.value, reason, run_id),
            )
            held.append(run_id)
        conn.commit()
    finally:
        conn.close()
    for run_id in held:
        atomic_write(runs / run_id / "PAUSE", _now())
    return held


#: The edits queued on a run and not yet applied (`mid_flight`): each `{ops, actor}`, in order.
PENDING_MUTATIONS_FILE = "pending_mutations.json"


#: A run's queued edits are the list of them itself.
_PENDING_EDITS = record_files.Shape()


def write_pending_mutations(run_id: str, entries: list[dict[str, Any]]) -> None:
    """Persist the run's queued edits — an INTENT, like a pause's, written by the request that
    queued them and applied by the tick loop. On disk because a paused run applies its edits
    when it is resumed, which can be after a restart: held in the controller's memory, an edit
    queued on a paused run was gone by then. An empty queue removes the file.

    Refused with ``record_files.Unreadable``, writing and removing nothing, while the record there
    cannot be read: *entries* are what the controller holds, which lacks every edit it could not
    read from it, so writing them — or removing the file — would lose those edits."""
    path = run_dir(run_id) / PENDING_MUTATIONS_FILE
    record_files.records(path, _PENDING_EDITS)
    if not entries:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(entries, indent=2, ensure_ascii=False))


def read_pending_mutations(run_id: str) -> list[dict[str, Any]]:
    """The run's queued edits, oldest first. `[]` when there are none or the record is unreadable
    (logged once, and a copy of it kept: an edit that cannot be read cannot be applied, and saying
    so beats guessing; :func:`write_pending_mutations` never writes over it)."""
    path = run_dir(run_id) / PENDING_MUTATIONS_FILE
    return [e for e in record_files.records_or_empty(path, _PENDING_EDITS) if isinstance(e, dict)]
