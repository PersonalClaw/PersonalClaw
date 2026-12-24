"""The Loop ROW store — the SQLite ``loops`` table, serving every
:class:`personalclaw.loop.loop.LoopKind`.

This module used to be TWO stores in one file. The per-loop FILE
dir (ledger events, findings, guidance, questions, nudges, plan session, stop
sentinel) now lives in :mod:`personalclaw.loop.files`; this module keeps the row
— schema, CRUD, transitions — plus the REDACTED VIEWS, which stay here because a
view composes both stores and the row is the authoritative spine it hangs off.
The kind_config runtime trails (marginal/quality scores) are row functions too:
they read-modify-write the row's JSON blob, exactly the coupling the 2026-08-27
measurement warned a naive by-directory split would misplace.

Schema is deliberately LEAN so a new kind never needs a migration: the shared
spine fields are real columns; list/dict fields are JSON-text columns; and
everything type-specific lives in a single ``kind_config`` JSON blob.

The db file lives under ``config_dir()/loop/`` — the same root ``files.py`` owns,
because that root is the declared durability artifact (inventory/snapshot/merge):
the code split moves no byte on disk.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from personalclaw import lasting_work
from personalclaw.atomic_write import atomic_json_write
from personalclaw.loop import files
from personalclaw.loop.loop import (
    ATTENTION_STATUSES,
    ENDED_STATUSES,
    KINDS,
    PRELAUNCH_STATUSES,
    REPORT_CHOICES,
    TERMINAL_STATUSES,
    Loop,
    LoopStatus,
    LoopStopReason,
    held_reason,
)
from personalclaw.security import redact_for_display, redact_values_for_display
from personalclaw.sqlite_compat import connect, connect_or_read, sqlite3

logger = logging.getLogger(__name__)

_LOOP_ID_RE = re.compile(r"^[a-f0-9]{8}$")

#: The worker's cumulative working log, by name. Named rather than inlined in
#: :func:`read_log` so the RUN side can read the same filename from the same declaration
#: (``workflows/deliverable.py``) instead of spelling it a second time — two
#: string literals for one on-disk convention is exactly the drift one declaration removes.
LOG_NAME = "FINDINGS.md"

#: The document names :func:`read_deliverable` falls back across when the kind declares none,
#: newest-convention first. Ends with the log so the cockpit's report panel is never blank
#: while a loop warms up. Exported for the same reason as :data:`LOG_NAME`.
DELIVERABLE_FALLBACKS: tuple[str, ...] = ("REPORT.md", "MONITOR_LOG.md", "DESIGN.md", LOG_NAME)
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STOP_SENTINEL = "STOP"

# JSON-encoded columns (lists/dicts) vs scalar columns. kind_config is a dict blob.
_LIST_COLS = ("plan", "roster", "skill_ids", "workflow_ids", "linked_task_ids")
_DICT_COLS = ("phase_status", "strategy_config", "task_list_ids", "kind_config", "asked_by")


class TransitionError(RuntimeError):
    """Raised on an illegal status transition (e.g. out of a terminal state)."""


def _phase_tracked(kind: str) -> bool:
    """Whether loops of ``kind`` ever advance ``phase_status`` — the kind's own
    ``tracks_phases`` declaration, carried onto the redacted view so the frontend has ONE
    source of truth for it.

    The FE used to decide with ``kind !== 'goal'`` while only code + design write the map,
    so a COMPLETED 20-cycle research run rendered "0/5 stages" (#448). Two enumerations of
    one fact, in two languages, with nothing tying them together. Now the writer declares
    it and every reader is told.

    Unknown kind ⇒ False: no strategy means no ``on_new_cycle``, so nothing can advance a
    phase, and claiming a stage fraction we cannot substantiate is the bug being fixed.
    """
    from personalclaw.loop import kinds as loop_kinds

    strategy = loop_kinds.get_or_none(kind)
    return bool(getattr(strategy, "tracks_phases", False)) if strategy else False


def _redact_loop(row: dict) -> dict:
    """Redact the free-text + capability fields a worker/LLM could echo a secret
    into (task/summary/success_criteria/error + kind_config text)."""
    out = dict(row)
    for k in ("task", "summary", "success_criteria", "error_message", "name"):
        if isinstance(out.get(k), str):
            out[k] = redact_for_display(out[k])
    if isinstance(out.get("kind_config"), dict):
        out["kind_config"] = redact_values_for_display(out["kind_config"])
    if isinstance(out.get("plan"), list):
        out["plan"] = redact_values_for_display(out["plan"])
    return out


def _db_path() -> Path:
    return files.loops_root() / "loops.db"


# ── connection + schema ──


def _connect() -> sqlite3.Connection:
    conn, may_write = connect_or_read(str(_db_path()), timeout=5.0)
    conn.row_factory = sqlite3.Row
    if not may_write:
        return conn  # a command in a sandbox: it reads the loops, and a change is refused
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
    except sqlite3.DatabaseError:
        logger.debug("could not set WAL/busy_timeout pragmas", exc_info=True)
    conn.execute("""CREATE TABLE IF NOT EXISTS loops (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'goal',
            task TEXT NOT NULL,
            project_id TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            intake_rigor TEXT NOT NULL DEFAULT 'auto',
            plan TEXT NOT NULL DEFAULT '[]',
            phase_status TEXT NOT NULL DEFAULT '{}',
            execution TEXT NOT NULL DEFAULT 'solo',
            agent TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            provider TEXT NOT NULL DEFAULT '',
            provider_agent TEXT NOT NULL DEFAULT '',
            reasoning_effort TEXT NOT NULL DEFAULT '',
            roster TEXT NOT NULL DEFAULT '[]',
            strategy_id TEXT NOT NULL DEFAULT 'orchestrator',
            strategy_config TEXT NOT NULL DEFAULT '{}',
            skill_ids TEXT NOT NULL DEFAULT '[]',
            workflow_ids TEXT NOT NULL DEFAULT '[]',
            workspace_dir TEXT NOT NULL DEFAULT '',
            auto_teardown_on_complete INTEGER NOT NULL DEFAULT 0,
            attended INTEGER NOT NULL DEFAULT 1,
            autopilot INTEGER NOT NULL DEFAULT 1,
            max_cycles INTEGER NOT NULL DEFAULT 30,
            max_cost_usd REAL NOT NULL DEFAULT 0,
            deadline_secs REAL NOT NULL DEFAULT 0,
            stop_reason TEXT NOT NULL DEFAULT '',
            idle_secs INTEGER NOT NULL DEFAULT 120,
            success_criteria TEXT,
            kind_config TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'ready',
            created_at REAL NOT NULL,
            started_at REAL,
            completed_at REAL,
            elapsed_seconds REAL NOT NULL DEFAULT 0,
            error_message TEXT,
            tasks_project_id TEXT NOT NULL DEFAULT '',
            task_list_ids TEXT NOT NULL DEFAULT '{}',
            linked_task_ids TEXT NOT NULL DEFAULT '[]',
            session_key TEXT NOT NULL DEFAULT '',
            asked_by TEXT NOT NULL DEFAULT '{}',
            report TEXT NOT NULL DEFAULT 'as_it_goes',
            origin_session TEXT NOT NULL DEFAULT ''
        )""")
    # Idempotent column migrations for DBs created before a field was added (the
    # CREATE above is IF NOT EXISTS, so an existing table won't gain new columns).
    #
    # There is no matching DROP path, and the retirement of `total_cycles`
    # deliberately does not add one. A home created before that change keeps the column: the
    # INSERT below names its columns explicitly (so the vestigial one takes its
    # `NOT NULL DEFAULT 0`), reads go through `_row_to_loop` → `Loop.from_dict`, which drops
    # keys that name no field, and nothing writes it any more — so a stale column is inert
    # rather than a second source of truth. Rewriting the table to drop it would buy nothing
    # and would make a pre-change snapshot's `loops` rows unrestorable in BOTH directions
    # (`snapshot._merge_sqlite_attach` does `INSERT OR IGNORE … SELECT *`, which skips a table
    # whose column set differs); leaving it converges instead. Pinned by
    # `test_total_cycles_retired.py::test_a_legacy_row_with_the_retired_column_still_writes`.
    _ensure_columns(
        conn,
        {
            "auto_teardown_on_complete": "INTEGER NOT NULL DEFAULT 0",
            # Ceilings + the closed stop-reason. Same defaults as CREATE TABLE,
            # so a migrated row behaves exactly like a fresh uncapped one.
            "max_cost_usd": "REAL NOT NULL DEFAULT 0",
            "deadline_secs": "REAL NOT NULL DEFAULT 0",
            "stop_reason": "TEXT NOT NULL DEFAULT ''",
            # Who asked for it, when the owner did not (`lasting_work.ASKED_BY`): a row made
            # before it was recorded is the owner's, as `{}` says.
            "asked_by": "TEXT NOT NULL DEFAULT '{}'",
            # How it reports (`Loop.report`): a row made before the owner was asked keeps the
            # per-cycle notes it always sent, so nothing an owner started changes under them.
            "report": "TEXT NOT NULL DEFAULT 'as_it_goes'",
            # The chat it was made for (`Loop.origin_session`): a row made before it was recorded
            # names none, as a loop made on a page does.
            "origin_session": "TEXT NOT NULL DEFAULT ''",
        },
    )
    conn.commit()
    return conn


def _ensure_columns(conn: sqlite3.Connection, cols: dict[str, str]) -> None:
    """ALTER TABLE ADD COLUMN for any missing column (SQLite has no ADD-IF-NOT-EXISTS)."""
    try:
        existing = {r["name"] for r in conn.execute("PRAGMA table_info(loops)").fetchall()}
    except sqlite3.DatabaseError:
        return
    for name, decl in cols.items():
        if name not in existing:
            try:
                conn.execute(f"ALTER TABLE loops ADD COLUMN {name} {decl}")
            except sqlite3.DatabaseError:
                logger.debug("could not add column %s", name, exc_info=True)


# Columns in INSERT order (everything except the JSON-encoded ones, which are
# handled by serializing the matching Loop fields).
_SCALAR_COLS = (
    "id",
    "name",
    "kind",
    "task",
    "project_id",
    "summary",
    "intake_rigor",
    "execution",
    "agent",
    "model",
    "provider",
    "provider_agent",
    "reasoning_effort",
    "strategy_id",
    "workspace_dir",
    "auto_teardown_on_complete",
    "attended",
    "report",
    "autopilot",
    "max_cycles",
    "max_cost_usd",
    "deadline_secs",
    "idle_secs",
    "success_criteria",
    "status",
    "created_at",
    "started_at",
    "completed_at",
    "elapsed_seconds",
    "error_message",
    "stop_reason",
    "tasks_project_id",
    "session_key",
    "origin_session",
)
_JSON_COLS = _LIST_COLS + _DICT_COLS


def _row_to_loop(row: sqlite3.Row) -> Loop:
    d: dict[str, Any] = dict(row)
    for col in _JSON_COLS:
        raw = d.get(col)
        try:
            d[col] = (
                json.loads(raw)
                if isinstance(raw, str)
                else (raw or ({} if col in _DICT_COLS else []))
            )
        except (json.JSONDecodeError, TypeError):
            d[col] = {} if col in _DICT_COLS else []
    # The Mode: Unattended only where the store wrote one (0). A value it never writes is read
    # as Attended, the reading under which nothing runs without its owner (``loop.posture``).
    d["attended"] = d.get("attended") != 0
    d["autopilot"] = bool(d.get("autopilot", 1))
    d["auto_teardown_on_complete"] = bool(d.get("auto_teardown_on_complete", 0))
    # A choice the record does not know reads as a new loop's: its outcome, and no per-cycle notes.
    if d.get("report") not in REPORT_CHOICES:
        d["report"] = "when_done"
    return Loop.from_dict(d)


def _loop_to_params(loop: Loop) -> dict[str, Any]:
    d = loop.to_dict()
    params: dict[str, Any] = {}
    for col in _SCALAR_COLS:
        v = d.get(col)
        if col in ("attended", "autopilot"):
            v = int(bool(v))
        params[col] = v
    for col in _JSON_COLS:
        params[col] = json.dumps(d.get(col, {} if col in _DICT_COLS else []))
    return params


# ── CRUD ──


def _origin_chat() -> str:
    """The chat the current work is done for, by its own name, or ``""`` for work no chat is at
    the top of (a page's request, a schedule, a loop's worker): ``memory_writes.filed_under``,
    read as ``work_phases.chat_of`` reads a helper's parent."""
    from personalclaw import memory_writes, session_keys

    name = memory_writes.filed_under().removeprefix(session_keys.DASHBOARD.prefix)
    kind = session_keys.kind_of(name)
    return name if name and (kind is None or kind is session_keys.CHAT) else ""


def create(loop: Loop) -> Loop:
    """Insert a new loop (assigning an id + created_at if unset). Validates kind.

    Refused, before anything is written, for the work of an Incognito or Temporary chat: a loop is
    kept after the chat and works on by itself (:mod:`personalclaw.lasting_work`). One made for a
    turn someone other than the owner asked for records who did (``asked_by``), so its cycles are
    held to them for as long as it lasts."""
    lasting_work.refuse(lasting_work.LOOP, lasting_work.CREATE)
    if loop.kind not in KINDS:
        raise ValueError(f"unknown loop kind: {loop.kind!r}")
    if not loop.asked_by:
        from personalclaw import memory_writes

        loop.asked_by = memory_writes.asker()
    if not loop.origin_session:
        loop.origin_session = _origin_chat()
    if not loop.id:
        import uuid

        loop.id = uuid.uuid4().hex[:8]
    if not loop.created_at:
        loop.created_at = time.time()
    conn = _connect()
    try:
        params = _loop_to_params(loop)
        cols = list(params)
        conn.execute(
            f"INSERT INTO loops ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})",
            params,
        )
        conn.commit()
    finally:
        conn.close()
    # Materialize the file dir + initial status.json so the worker has its interface.
    files.loop_dir(loop.id)
    files.write_status(loop.id, LoopStatus(loop.status))
    _announce()
    _say_phase(loop)
    return loop


def get(loop_id: str) -> Loop | None:
    if not files.valid_loop_id(loop_id):
        return None
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM loops WHERE id = ?", (loop_id,)).fetchone()
        return _row_to_loop(row) if row else None
    finally:
        conn.close()


def list_all() -> list[Loop]:
    """Every loop the store can open, newest first. A row whose id it can't open is
    :func:`list_broken`'s: nothing that walks this list opens, runs or resumes it."""
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM loops ORDER BY created_at DESC").fetchall()
        return [_row_to_loop(r) for r in rows if files.valid_loop_id(r["id"])]
    finally:
        conn.close()


#: Why a row :func:`list_broken` names can't be opened, in the words the lists show it with.
BROKEN_ID_REASON = (
    "Its id isn't one PersonalClaw makes, so it can't be opened or run. "
    "Delete removes this row only."
)


@dataclass(frozen=True)
class BrokenRow:
    """A loops row whose id the store can't open (:func:`files.valid_loop_id`): one a seed or
    an old write left in the table. It is listed with its reason and deleted by its exact id
    (:func:`delete_broken`), and never opened, run or resumed."""

    id: str
    name: str
    kind: str
    project_id: str
    created_at: float
    row: dict[str, Any]
    reason: str = BROKEN_ID_REASON


def list_broken(project_id: str = "") -> list[BrokenRow]:
    """The rows :func:`list_all` leaves out, newest first, optionally under *project_id*."""
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM loops ORDER BY created_at DESC").fetchall()
    finally:
        conn.close()
    out: list[BrokenRow] = []
    for r in rows:
        row = dict(r)
        loop_id = str(row.get("id") or "")
        if files.valid_loop_id(loop_id):
            continue
        if project_id and project_id not in (row.get("project_id"), row.get("tasks_project_id")):
            continue
        out.append(
            BrokenRow(
                id=loop_id,
                name=str(row.get("name") or ""),
                kind=str(row.get("kind") or ""),
                project_id=str(row.get("project_id") or ""),
                created_at=_epoch(row.get("created_at")),
                row=row,
            )
        )
    return out


def _epoch(value: Any) -> float:
    """A row's ``created_at`` as the listing sorts it: a number, ``0.0`` when it holds none."""
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def delete_broken(loop_id: str) -> bool:
    """Delete the one row whose id is exactly *loop_id*, when it is a row :func:`list_broken`
    names. Touches no file: a bad id names no folder of the store's, and a path-shaped one must
    never reach the disk. An id the store can open is refused here; :func:`delete` and its
    teardown are for that."""
    if not loop_id or files.valid_loop_id(loop_id):
        return False
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM loops WHERE id = ?", (loop_id,))
        conn.commit()
        deleted = cur.rowcount > 0
    finally:
        conn.close()
    if deleted:
        logger.info("loops: deleted the broken row %r", loop_id)
        _announce()
    return deleted


def list_for_project(
    project_id: str, project_exists: Callable[[str], bool] | None = None
) -> list[Loop]:
    """Every loop in ``project_id`` (the Projects-primary loop history), newest first: exactly
    the loops :func:`loop_project_id` puts in it. A loop launched into no project, or into one
    that is gone, is in the project made for its tasks; one launched into a project that exists is
    in that project only, whatever project its tasks were made in. An id that names no project
    lists nothing. *project_exists* defaults to ``projects.project_exists``, each id read once."""
    if not project_id:
        return []
    if project_exists is None:
        from personalclaw.projects import project_exists as _exists

        project_exists = _exists
    known: dict[str, bool] = {}

    def exists(pid: str) -> bool:
        if pid not in known:
            known[pid] = bool(project_exists(pid))
        return known[pid]

    if not exists(project_id):
        return []
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT * FROM loops WHERE project_id = ? OR tasks_project_id = ? "
            "ORDER BY created_at DESC",
            (project_id, project_id),
        ).fetchall()
        loops = [_row_to_loop(r) for r in rows if files.valid_loop_id(r["id"])]
    finally:
        conn.close()
    return [lp for lp in loops if loop_project_id(lp, exists) == project_id]


def loop_project_id(loop: Loop, project_exists: Callable[[str], bool]) -> str:
    """The one project *loop* is in: its own ``project_id`` when that names a project that
    exists, else the ``tasks_project_id`` a project-less launch was given when that one does,
    else "" (no project). *project_exists* answers whether an id names a project
    (``projects.project_exists``).

    Either key used to place a loop, so a loop holding both was listed under two projects, and
    an artifact its ``loop:<id>`` tag files had two projects too. The library's project rule
    (:mod:`personalclaw.project_items`), ``GET /api/projects/{id}/linked``, the loop manager,
    :func:`list_for_project` and the waiting and running lists (``work_project``) read this one
    answer."""
    for pid in (loop.project_id, loop.tasks_project_id):
        if pid and project_exists(pid):
            return pid
    return ""


def update_status(loop_id: str, new_status: LoopStatus, **fields: Any) -> Loop:
    """Transition status + stamp timing. Raises TransitionError out of a terminal
    state, KeyError if missing. Banks the just-finished running stretch into
    elapsed_seconds whenever we LEAVE running (so displayed time excludes pauses);
    sets started_at on entering RUNNING (+ clears stale error) — RUNNING -> RUNNING, a restart
    re-arm, keeps the stretch it is continuing; stamps completed_at on arriving
    at an ENDED status and clears it on leaving one. Extra ``fields`` are written through
    (JSON-encoded if needed).

    Also **closes the loop's inbox attention row when the loop stops waiting on the user** —
    see :func:`_resolve_attention_rows`. Here rather than at the callers because this is the
    only place that knows the status the loop is coming FROM: a caller would have to re-read
    the row to learn it, and the re-read is both racy and forgettable — the resume path simply
    never did it, which is #335."""
    if not files.valid_loop_id(loop_id):
        raise KeyError(loop_id)
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT status, started_at, elapsed_seconds FROM loops WHERE id = ?", (loop_id,)
        ).fetchone()
        if row is None:
            raise KeyError(loop_id)
        current = LoopStatus(row["status"])
        if current in TERMINAL_STATUSES and new_status != current:
            raise TransitionError(f"{current.value} -> {new_status.value}")
        now = time.time()
        sets = ["status = ?"]
        vals: list[Any] = [new_status.value]
        if current == LoopStatus.RUNNING and new_status != LoopStatus.RUNNING:
            started = row["started_at"]
            if started is not None:
                prior = row["elapsed_seconds"] or 0.0
                sets.append("elapsed_seconds = ?")
                vals.append(float(prior) + max(0.0, now - float(started)))
        if new_status == LoopStatus.RUNNING:
            # RUNNING -> RUNNING is not a new running stretch: it is the watchdog re-arming a
            # loop whose worker died with the previous process (`manager.start` is the one
            # RUNNING writer, and start/resume leave from a non-running status). Restamping here
            # threw the stretch away — measured 2026-09-25, the cockpit's elapsed fell 17m -> 2m
            # across one gateway restart — and it silently restarted every clock measured from
            # `started_at`: the `deadline_secs` ceiling, and the trust window that expires an
            # unattended loop's auto-approval grant. A restart is not the user re-authorizing, so
            # that window keeps running from the grant (the downtime counts toward it, which
            # errs toward the ceiling, never past it).
            if current != LoopStatus.RUNNING or row["started_at"] is None:
                sets.append("started_at = ?")
                vals.append(now)
            fields.setdefault("error_message", None)
        if new_status in ENDED_STATUSES:
            sets.append("completed_at = ?")
            vals.append(now)
            # Normalize the enum to its wire value; a transition that names no
            # reason keeps whatever an earlier write stamped (COMPLETE -> COMPLETE re-stamps
            # are reason-preserving that way).
            if "stop_reason" in fields and isinstance(fields["stop_reason"], LoopStopReason):
                fields["stop_reason"] = fields["stop_reason"].value
        else:
            # Leaving an ended state UN-ends the loop. Only reachable for FAILED — the one ended
            # state `RESUMABLE_ENDED_STATUSES` lets a loop leave — and without this a resumed
            # loop ran with the `completed_at` its failure stamped, i.e. `started_at` after the
            # moment it supposedly finished. The stale stamp was the single observable cost of
            # "ended" and "terminal" having been one word: FAILED was ended enough to stamp and
            # non-terminal enough to leave, and nothing cleared the stamp on the way out.
            fields.setdefault("completed_at", None)
            # A resumed FAILED loop is no longer ended, so its WHY is stale too.
            fields.setdefault("stop_reason", "")
        for key, value in fields.items():
            if key in _JSON_COLS:
                value = json.dumps(value)
            elif key in ("attended", "autopilot"):
                value = int(bool(value))
            sets.append(f"{key} = ?")
            vals.append(value)
        vals.append(loop_id)
        conn.execute(f"UPDATE loops SET {', '.join(sets)} WHERE id = ?", vals)
        conn.commit()
    finally:
        conn.close()
    files.write_status(loop_id, new_status)
    if current in ATTENTION_STATUSES and new_status not in ATTENTION_STATUSES:
        _resolve_attention_rows(loop_id)
    if current == LoopStatus.PLANNING and new_status != LoopStatus.PLANNING:
        _resolve_planning_pause(loop_id)
    _announce()
    out = get(loop_id)
    if out is None:
        raise KeyError(loop_id)
    _say_phase(out)
    return out


#: Why a restore holds a loop it brought back working, as the question the loop asks.
RESTORED_WORKING = (
    "Restored from a backup while it was working. It may have gone on after the backup was "
    "taken, on the machine it ran on or here, so it waits for you: resume it to go on from where "
    "the backup left it."
)

#: The statuses a watchdog picks a loop up in at start: its first poll re-arms a RUNNING loop's
#: worker and re-kicks a PLANNING loop's planner (`watchdog._boot_sweep`).
_PICKED_UP_AT_START = (LoopStatus.RUNNING.value, LoopStatus.PLANNING.value)


def hold_restored(home: Path) -> list[str]:
    """Hold every loop the store in *home* has working, as a restore has just written it: waiting
    for the owner (``needs_input``), asking :data:`RESTORED_WORKING`. Returns the ids it held.

    🔴 A restore brings back a moment in the past, and the loop watchdog's first poll re-armed
    every loop it found running and re-kicked every one planning: a loop the archive held working
    went on here from that moment, repeating what it did after it — and on the machine it ran on
    too, when the archive came from another one. Held, it waits for a deliberate Resume.

    Reads and writes *home*'s own files, not the active home's: the restore names the home it
    wrote. The status goes straight onto the row, as the archive left it otherwise: leaving
    ``running`` through :func:`update_status` would bank the time since the archive was taken as
    time the loop worked. Its ``status.json``, the gate its worker reads each turn, says the same.
    """
    db = Path(home) / "loop" / "loops.db"
    if not db.is_file():
        return []
    conn = connect(str(db), timeout=5.0)
    try:
        marks = ", ".join("?" * len(_PICKED_UP_AT_START))
        try:
            found = conn.execute(
                f"SELECT id FROM loops WHERE status IN ({marks})", _PICKED_UP_AT_START
            ).fetchall()
        except sqlite3.DatabaseError:
            # No store the watchdog could read either: nothing in it would be picked up.
            logger.warning("hold_restored: %s holds no loop store it can read", db)
            return []
        ids = [str(row[0]) for row in found]
        conn.executemany(
            "UPDATE loops SET status = ? WHERE id = ?",
            [(LoopStatus.NEEDS_INPUT.value, loop_id) for loop_id in ids],
        )
        conn.commit()
    finally:
        conn.close()
    now = time.time()
    for loop_id in ids:
        if not files.valid_loop_id(loop_id):
            continue
        folder = Path(home) / "loop" / loop_id
        atomic_json_write(
            folder / "status.json", {"status": LoopStatus.NEEDS_INPUT.value, "ts": now}
        )
        atomic_json_write(folder / "questions.json", {"question": RESTORED_WORKING, "ts": now})
    return ids


def _announce() -> None:
    """Tell every open dashboard the loop list changed: the gateway's `loops` refresh hint.

    Here, at the store's own writes (create, a status change, delete), because the surfaces that
    show loops (Home's work, the agent-activity feed, the rail badge) re-read on this hint and
    poll only as a slow safety net, and pause, stop, start and create sent none: a loop paused in
    one tab stayed "running" in another until its next poll. Best-effort, and a no-op headless.
    """
    try:
        from personalclaw.inbox_providers.native_source import get_dashboard_state

        state = get_dashboard_state()
        if state is not None:
            state.push_refresh("loops")
            # A loop waiting on you (its question, a plan to launch, a step to review) asks or
            # ends with its status: the list of what waits on you moved (`waiting`).
            from personalclaw import waiting

            waiting.changed(state)
    except Exception:
        logger.debug("loops: could not announce a change", exc_info=True)


def _say_phase(loop: Loop | None, *, deleted: str = "") -> None:
    """Say what *loop* is doing now, from the status it was written with: its ``work_phase``
    (``work_phases``); or, for the loop *deleted*, that it stopped, when it had not ended.
    Here, beside :func:`_announce`, because every status a loop moves to is written here.
    Best-effort, and a no-op headless."""
    try:
        from personalclaw.inbox_providers.native_source import get_dashboard_state

        state = get_dashboard_state()
        if state is None:
            return
        if loop is not None:
            state.say_loop(loop)
        else:
            state.say_loop_deleted(deleted)
    except Exception:
        logger.debug("loops: could not say a loop's phase", exc_info=True)


def _resolve_attention_rows(loop_id: str) -> int:
    """Close this loop's open inbox rows, because it has stopped waiting on the user.

    The loop half of what the workflow gate path has had all along
    (`workflows.attention.resolve_gate_item`). Measured on `origin/main`: a blocked loop raised
    a durable "Loop blocked — needs you" row, the user resumed it, and the row stayed open
    forever for a loop that was already `running` — the inbox demanding attention for something
    already handled (#335).

    Resolving also RE-ARMS the emitter, which is the half that makes the next real block
    reachable. `emit_attention_item` dedups on the loop's key and, while a row is open, returns
    it and fires no notification — so before this, one block per loop was all the user would
    ever hear about for the lifetime of the home. Both directions read
    `inbox.OPEN_STATUSES`, so "closed" and "no longer suppressing" cannot drift apart.

    Only fires on the ATTENTION → non-ATTENTION transition, so an ordinary status write costs
    nothing. Best-effort and swallowing: losing a loop transition to a bookkeeping failure is
    strictly worse than leaving a row open, which is the same rule every other attention writer
    follows.
    """
    try:
        from personalclaw.inbox import resolve_attention_items
        from personalclaw.inbox_providers.native_source import get_dashboard_state

        # The process-wide state when there is one — `live_store` needs it, because the running
        # service holds its items in MEMORY and a detached `InboxStore()` copy would be
        # overwritten by the service's next save (the bug `resolve_gate_item`'s docstring
        # records). None is the headless case (CLI, tests), where the disk-backed fallback is
        # both correct and the only option.
        return resolve_attention_items(get_dashboard_state(), {"loop": loop_id})
    except Exception:
        logger.debug("loop %s: could not resolve its attention rows", loop_id, exc_info=True)
        return 0


def _resolve_planning_pause(loop_id: str) -> None:
    """Close the Inbox item a paused planner raised (``loop.spend_cap``), because the loop has
    stopped planning: it was stopped, or its plan is done. Best-effort, as above."""
    try:
        from personalclaw.inbox_providers.native_source import get_dashboard_state
        from personalclaw.loop import spend_cap

        spend_cap.resolve_planning_item(get_dashboard_state(), loop_id)
    except Exception:
        logger.debug("loop %s: could not close its planning pause", loop_id, exc_info=True)


# Spec fields a pre-launch loop may edit (the rest are engine-managed).
_EDITABLE_SPEC_COLS = frozenset(
    {
        "name",
        "task",
        "summary",
        "intake_rigor",
        "plan",
        "execution",
        "agent",
        "model",
        "provider",
        "provider_agent",
        "reasoning_effort",
        "roster",
        "strategy_id",
        "strategy_config",
        "skill_ids",
        "workflow_ids",
        "workspace_dir",
        "attended",
        "report",
        "autopilot",
        "max_cycles",
        "idle_secs",
        "success_criteria",
        "kind_config",
    }
)


def edited_spec(loop: Loop) -> dict[str, Any]:
    """The part of ``loop`` an edit can replace — :data:`_EDITABLE_SPEC_COLS` — as the REDACTED
    view shows it.

    What every read's ``revision`` describes and what ``PUT /api/loops/{id}`` compares a
    whole-document edit's base against (``personalclaw/stale_write.py``), built one way for both.
    The redacted form because that is the copy a page holds and sends back, and a revision must
    never encode more than its reader could see. Run state (status, cycles, findings, spend) is
    left out: the engine moves it without anyone editing the spec, and no edit sends it.
    """
    view = _redact_loop(loop.to_dict())
    return {k: view[k] for k in _EDITABLE_SPEC_COLS if k in view}


def spec_revision(loop: Loop) -> str:
    """The revision a read of ``loop`` reports — the digest of :func:`edited_spec`."""
    from personalclaw.stale_write import revision_of

    return revision_of(edited_spec(loop))


def update_spec(loop_id: str, fields: dict) -> Loop | None:
    """Patch editable spec fields on a PRE-LAUNCH loop. Returns None if the loop
    is missing OR its spec is frozen (already started) — the caller routes a
    name-only patch to :func:`rename` instead.

    Refused, before anything is written, for the work of an Incognito or Temporary chat: the spec is
    what the loop's worker runs from, on a model of its own (:mod:`personalclaw.lasting_work`), and
    so are :func:`rebind_workspace` and :func:`rename`."""
    lasting_work.refuse(lasting_work.LOOP, lasting_work.CHANGE)
    loop = get(loop_id)
    if loop is None:
        return None
    if LoopStatus(loop.status) not in PRELAUNCH_STATUSES:
        return None
    patch = {k: v for k, v in fields.items() if k in _EDITABLE_SPEC_COLS}
    if not patch:
        return loop
    conn = _connect()
    try:
        sets, vals = [], []
        for key, value in patch.items():
            if key in _JSON_COLS:
                value = json.dumps(value)
            elif key in ("attended", "autopilot"):
                value = int(bool(value))
            sets.append(f"{key} = ?")
            vals.append(value)
        vals.append(loop_id)
        conn.execute(f"UPDATE loops SET {', '.join(sets)} WHERE id = ?", vals)
        conn.commit()
    finally:
        conn.close()
    return get(loop_id)


def rebind_workspace(loop_id: str, workspace_dir: str) -> Loop | None:
    """Re-bind the workspace dir on a NON-terminal loop whose spec is otherwise
    frozen — the recovery path when a brownfield workspace went missing mid-run and
    the loop paused to NEEDS_INPUT/BLOCKED (see launch_blocker / reaper / nudge guards).
    Allowed in any non-terminal state EXCEPT running (a live worker holds the cwd);
    returns None if missing, running, or terminal. Path-safety is the caller's gate."""
    lasting_work.refuse(lasting_work.LOOP, lasting_work.CHANGE)
    loop = get(loop_id)
    if loop is None:
        return None
    if LoopStatus(loop.status) in TERMINAL_STATUSES or loop.status == LoopStatus.RUNNING.value:
        return None
    _simple_set(loop_id, "workspace_dir", str(workspace_dir or "").strip())
    return get(loop_id)


def rename(loop_id: str, name: str) -> Loop | None:
    """Metadata-only rename, allowed in ANY state (the spec freeze doesn't cover
    the display name). Blank = no-op."""
    lasting_work.refuse(lasting_work.LOOP, lasting_work.CHANGE)
    name = (name or "").strip()[:200]
    if not name or not files.valid_loop_id(loop_id):
        return get(loop_id)
    conn = _connect()
    try:
        cur = conn.execute("UPDATE loops SET name = ? WHERE id = ?", (name, loop_id))
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return get(loop_id)


def set_report(loop_id: str, report: str) -> Loop | None:
    """How the loop reports (``Loop.report``), allowed in ANY state, as a rename is: the owner may
    change it from the loop's strip while it runs, and the watchdog reads it at the next cycle.
    A choice the record does not know is refused (``ValueError``)."""
    lasting_work.refuse(lasting_work.LOOP, lasting_work.CHANGE)
    if report not in REPORT_CHOICES:
        raise ValueError(f"report must be one of {', '.join(REPORT_CHOICES)}")
    if not files.valid_loop_id(loop_id) or get(loop_id) is None:
        return None
    _simple_set(loop_id, "report", report)
    return get(loop_id)


def set_project(loop_id: str, project_id: str) -> None:
    _simple_set(loop_id, "project_id", project_id)


def set_session_key(loop_id: str, session_key: str) -> None:
    _simple_set(loop_id, "session_key", session_key)


def set_autopilot(loop_id: str, on: bool) -> Loop | None:
    if get(loop_id) is None:
        return None
    _simple_set(loop_id, "autopilot", int(bool(on)))
    return get(loop_id)


def _simple_set(loop_id: str, col: str, value: Any) -> None:
    if not files.valid_loop_id(loop_id):
        return
    conn = _connect()
    try:
        conn.execute(f"UPDATE loops SET {col} = ? WHERE id = ?", (value, loop_id))
        conn.commit()
    finally:
        conn.close()


def set_phase_status(loop_id: str, phase_key: str, state: str) -> dict:
    """Set one phase's status in the phase_status map; returns the updated map."""
    loop = get(loop_id)
    if loop is None:
        return {}
    ps = dict(loop.phase_status or {})
    ps[phase_key] = state
    _simple_set(loop_id, "phase_status", json.dumps(ps))
    return ps


def merge_kind_config(loop_id: str, patch: dict) -> dict:
    """Deep-merge ``patch`` into the loop's kind_config (RUNTIME state, status-agnostic —
    unlike update_spec which freezes post-launch). The design worker writes token overrides
    while the loop RUNS, so this is the path that persists them. Returns the merged config."""
    loop = get(loop_id)
    if loop is None:
        return {}

    def _deep(base: dict, over: dict) -> dict:
        out = dict(base)
        for k, v in (over or {}).items():
            out[k] = _deep(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
        return out

    merged = _deep(dict(loop.kind_config or {}), patch or {})
    _simple_set(loop_id, "kind_config", json.dumps(merged))
    return merged


def set_tasks_links(
    loop_id: str, *, tasks_project_id: str = "", task_list_ids: dict | None = None
) -> Loop | None:
    loop = get(loop_id)
    if loop is None:
        return None
    conn = _connect()
    try:
        if tasks_project_id:
            conn.execute(
                "UPDATE loops SET tasks_project_id = ? WHERE id = ?", (tasks_project_id, loop_id)
            )
        if task_list_ids is not None:
            conn.execute(
                "UPDATE loops SET task_list_ids = ? WHERE id = ?",
                (json.dumps(task_list_ids), loop_id),
            )
        conn.commit()
    finally:
        conn.close()
    return get(loop_id)


def link_tasks(loop_id: str, task_ids: list[str]) -> list[str]:
    """Append decomposed task ids to linked_task_ids (deduped, order-stable)."""
    loop = get(loop_id)
    if loop is None:
        return []
    merged = list(dict.fromkeys([*(loop.linked_task_ids or []), *task_ids]))
    _simple_set(loop_id, "linked_task_ids", json.dumps(merged))
    return merged


def queue_tasks(loop_id: str, task_ids: list[str]) -> list[str]:
    """Append task ids to the code-kind queue (kind_config['queued_task_ids'])."""
    return _mutate_queue(loop_id, lambda q: list(dict.fromkeys([*q, *task_ids])))


def unqueue_tasks(loop_id: str, task_ids: list[str]) -> list[str]:
    drop = set(task_ids)
    return _mutate_queue(loop_id, lambda q: [t for t in q if t not in drop])


def clear_queue(loop_id: str) -> None:
    """Empty the code-kind queue: a loop that cannot be resumed runs nothing again."""
    _mutate_queue(loop_id, lambda q: [])


def _mutate_queue(loop_id: str, fn) -> list[str]:
    loop = get(loop_id)
    if loop is None:
        return []
    cfg = dict(loop.kind_config or {})
    cfg["queued_task_ids"] = fn(list(cfg.get("queued_task_ids", []) or []))
    _simple_set(loop_id, "kind_config", json.dumps(cfg))
    return cfg["queued_task_ids"]


def delete(loop_id: str) -> bool:
    if not files.valid_loop_id(loop_id):
        return False
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM loops WHERE id = ?", (loop_id,))
        conn.commit()
        deleted = cur.rowcount > 0
    finally:
        conn.close()
    d = files.safe_loop_dir(loop_id)
    if d is not None:
        import shutil

        from personalclaw.memory_locality import drop_partition

        shutil.rmtree(d, ignore_errors=True)
        # The memory a planner kept while it worked in the folder goes with it.
        drop_partition(str(d))
    # So does whether its owner let its agent CLI approve its own calls.
    from personalclaw.agent_cli_self_approval import forget_loop

    forget_loop(loop_id)
    if deleted:
        _announce()
        _say_phase(None, deleted=loop_id)
    return deleted


# ── redacted views ──


def get_redacted(loop_id: str) -> dict | None:
    loop = get(loop_id)
    if loop is None:
        return None
    view = _redact_loop(loop.to_dict())
    # The revision a whole-document edit of this spec names (`edited_spec`) — from the same
    # `loop` this view is built from, so it describes the spec beside it.
    view["revision"] = spec_revision(loop)
    # Whether this kind advances phase_status (#448) — declared by the kind strategy, so
    # the FE never re-enumerates the phase-tracking kinds itself.
    view["phase_tracked"] = _phase_tracked(loop.kind)
    view["findings"], view["last_cycle_at"] = files.findings_and_last_cycle(loop_id)
    # `total_cycles` is DERIVED here, not stored: it is the length of the
    # projection already in hand, so the API keeps the field every loop surface reads while the
    # SQLite column that used to cache it is gone. `len(findings)` rather than
    # `cycles_completed()` on purpose — the same number, without a second scan of the same file.
    view["total_cycles"] = len(view["findings"])
    view["nudges"] = files.get_nudges(loop_id)
    # Feedback producer meta (additive): findings are judged
    # per-kind (each kind carries its own brief/rubric), so the producer is
    # ("loop_judge", kind) — the FE thumbs attribute a verdict with no lookup.
    view["feedback_producer"] = {"producer_kind": "loop_judge", "producer_id": loop.kind}
    view["pending_question"] = files.pending_question(loop_id)
    # The cycles its owner ended with a Deny, which wrote no finding: the page says so after the
    # wait they began is over.
    view["declined"] = files.get_declined_cycles(loop_id)
    # What the loop's scheduler merged into the workspace's branch, by whom, oldest first: a code
    # loop's page says what landed on the owner's branch (its working tree is clean after a merge).
    view["merges"] = files.get_merges(loop_id)
    view["held"] = held_reason(loop.status)
    # The third-party judge's per-cycle verdicts + the marginal-value trail back the
    # cockpit's ROI rail / verdict nodes (open-ended goals). The FE reads these off
    # the redacted view for the INITIAL render — without them the rail paints empty
    # until a live cycle_verdict event happens to land. Ported from the legacy loops
    # redacted view; empty for kinds that write no verdict (verifiable/monitor/code).
    view["verdicts"] = files.get_verdicts(loop_id)
    view["marginal_scores"] = get_marginal_scores(loop_id)
    # The loop's own on-disk dir — where brief/findings live and where a worker writes
    # doc deliverables (REPORT.md/MONITOR_LOG.md, idea/design artifacts) when no
    # workspace is bound. The cockpit roots its file tree + embedded terminal here when
    # workspace_dir is empty, so those docs are viewable. NOT redacted (a server-local
    # path); reported even before the dir's first write (the file API tolerates a
    # not-yet-created dir). Ported from the legacy code redacted view.
    view["files_dir"] = str(files.loop_dir(loop_id) or "")
    # Where the worker's OWN files land — `effective_dir`, the one resolver the supervisor's
    # ground-truth checks read too. Not the same place as `files_dir` for a goal/general loop: its
    # deliverable goes to the bound workspace, the project's context dir or the workspace root, and
    # only the engine files live in the loop dir. A Goal loop wrote
    # `packing.md` there while its cockpit said "No outputs saved yet", because nothing on it named
    # that directory. Same posture as `files_dir` (a server-local path, not redacted).
    try:
        from personalclaw.loop.loop import effective_dir

        view["work_dir"] = str(effective_dir(loop) or "")
    except Exception:
        view["work_dir"] = ""
    return view


def read_deliverable(loop_id: str) -> str:
    """The loop's document deliverable (redacted), by the kind's declared name —
    falling back across the known deliverable docs + the FINDINGS.md log so the
    cockpit's report panel is never blank while a loop warms up. Kind-agnostic: the
    name comes from the strategy (goal → REPORT.md/MONITOR_LOG.md; others → none)."""
    d = files.safe_loop_dir(loop_id)
    if d is None:
        return ""
    loop = get(loop_id)
    candidates: list[str] = []
    if loop is not None:
        from personalclaw.loop import kinds

        kinds.ensure_loaded()
        strat = kinds.get_or_none(loop.kind)
        namer = getattr(strat, "deliverable_name", None) if strat else None
        name = (namer(loop) if namer else "") or ""
        if name:
            candidates.append(name)
    candidates += list(DELIVERABLE_FALLBACKS)
    seen: set[str] = set()
    for name in candidates:
        if name in seen:
            continue
        seen.add(name)
        p = d / name
        try:
            if p.exists():
                return redact_for_display(p.read_text())
        except OSError:
            continue
    return ""


def read_log(loop_id: str) -> str:
    """The worker's cumulative FINDINGS.md log (redacted; empty if none yet)."""
    d = files.safe_loop_dir(loop_id)
    if d is None:
        return ""
    p = d / LOG_NAME
    try:
        return redact_for_display(p.read_text()) if p.exists() else ""
    except OSError:
        return ""


def list_redacted(project_id: str = "", kind: str = "") -> list[dict]:
    """The list view: redacted rows (newest first), optionally filtered by project /
    kind. Attaches findings to each row so the per-card finding count + latest-insight
    preview match the detail view (the FE cards read ``findings.length`` + the last
    finding directly). Ported from both legacy engines. Unlike a per-row get_redacted it never
    CREATES anything per loop (no ``files_dir``, hence no ``loop_dir`` mkdir) — but it does READ
    one file per row: ``findings_and_last_cycle`` projects over ``<id>/events.jsonl``, so this
    path costs O(rows) ledger reads. Measured while retiring ``total_cycles``, and the reason
    the derived count below reuses the findings already in hand rather than asking for a second
    scan of the same file."""
    loops = list_for_project(project_id) if project_id else list_all()
    out: list[dict] = []
    for loop in loops:
        if kind and loop.kind != kind:
            continue
        d = _redact_loop(loop.to_dict())
        d["revision"] = spec_revision(loop)
        # Same declaration as the detail view (#448) — the list rows fold a run through the
        # SAME runFold, so withholding it here would make the cards disagree with the cockpit.
        d["phase_tracked"] = _phase_tracked(loop.kind)
        # When its newest cycle ran (`files.findings_and_last_cycle`), from the same read: the
        # sidebar places a loop among a project's threads by it.
        d["findings"], d["last_cycle_at"] = files.findings_and_last_cycle(loop.id)
        # Derived, same as the detail view — and free here, because the row
        # already carries the projection it counts.
        d["total_cycles"] = len(d["findings"])
        d["feedback_producer"] = {"producer_kind": "loop_judge", "producer_id": loop.kind}
        # Why a running loop is doing nothing, when incident mode is holding it (the same sentence
        # the detail view carries), so a list row does not read "Running" through the hold.
        d["held"] = held_reason(loop.status)
        # The dashboard ActiveWork widget renders the loop's question inline for
        # needs_input rows. Gate the per-row fs read on that status so the list
        # stays lean (a needs_input loop is the rare, blocked-on-you case).
        if loop.status == LoopStatus.NEEDS_INPUT.value:
            d["pending_question"] = files.pending_question(loop.id)
        out.append(d)
    broken = [_broken_row(b) for b in list_broken(project_id)]
    broken = [b for b in broken if not kind or b.get("kind") == kind]
    if broken:
        out = sorted([*out, *broken], key=lambda r: _epoch(r.get("created_at")), reverse=True)
    return out


def _broken_row(b: BrokenRow) -> dict:
    """A :func:`list_broken` row as the list view shows it: named, with its reason (``broken``),
    and ``failed``, so no surface counts it as work that runs and the lists offer Delete for it.
    Reads no file: a bad id names no folder of the store's."""
    try:
        d = _redact_loop(_row_to_loop(b.row).to_dict())
    except Exception:
        d = _redact_loop(
            {"id": b.id, "name": b.name, "kind": b.kind, "project_id": b.project_id, "task": ""}
        )
    d.update(
        id=b.id,
        status=LoopStatus.FAILED.value,
        broken=b.reason,
        findings=[],
        last_cycle_at=None,
        revision="",
        held=None,
        created_at=b.created_at,
    )
    d["total_cycles"] = len(d["findings"])
    d["phase_tracked"] = _phase_tracked(b.kind)
    return d


def set_kind_config_key(loop_id: str, key: str, value: Any) -> None:
    """Set a single key in a loop's kind_config (read-modify-write of the JSON blob).
    Used for small supervisor-owned flags (e.g. the judge canary's ``judge_calibrated``)
    that don't warrant their own column."""
    loop = get(loop_id)
    if loop is None:
        return
    cfg = dict(loop.kind_config or {})
    cfg[key] = value
    _simple_set(loop_id, "kind_config", json.dumps(cfg))


# Marginal-value trail (the open-ended returns-exhaustion signal) lives in
# kind_config so the lean schema needs no goal-specific column.
def record_marginal_score(loop_id: str, marginal: float) -> list[float]:
    """Append a cycle's judge marginal-value score to kind_config['marginal_scores'];
    return the full trail. The supervisor reads the last N vs the granularity dial."""
    loop = get(loop_id)
    if loop is None:
        return []
    cfg = dict(loop.kind_config or {})
    trail = list(cfg.get("marginal_scores", []) or [])
    trail.append(round(float(marginal), 2))
    cfg["marginal_scores"] = trail
    _simple_set(loop_id, "kind_config", json.dumps(cfg))
    return trail


def get_marginal_scores(loop_id: str) -> list[float]:
    loop = get(loop_id)
    return list((loop.kind_config or {}).get("marginal_scores", []) or []) if loop else []


# Quality-score trail — the absolute-quality signal (the ratchet guardrail), kept
# alongside the marginal trail so the calibrated returns-exhaustion band has a
# variance sample and the supervisor can reason about quality regressions over time.
def record_quality_score(loop_id: str, quality: float) -> list[float]:
    """Append a cycle's judge quality score to kind_config['quality_scores']; return
    the full trail. Mirrors :func:`record_marginal_score` (kind_config-backed, no
    goal-specific column)."""
    loop = get(loop_id)
    if loop is None:
        return []
    cfg = dict(loop.kind_config or {})
    trail = list(cfg.get("quality_scores", []) or [])
    trail.append(round(float(quality), 2))
    cfg["quality_scores"] = trail
    _simple_set(loop_id, "kind_config", json.dumps(cfg))
    return trail


def get_quality_scores(loop_id: str) -> list[float]:
    loop = get(loop_id)
    return list((loop.kind_config or {}).get("quality_scores", []) or []) if loop else []
