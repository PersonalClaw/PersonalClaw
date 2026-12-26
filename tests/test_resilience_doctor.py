"""Doctor framework doctrine + probe tests.

The doctrine is the whole point of the tier ladder, so it is pinned here as
executable invariants:

* a tier-3 capability failure degrades ONLY that capability — never ``core_ok``,
  never ``restart_suggested``;
* a tier-2 (cheap-RPC) failure short-circuits the tier-3 packs and IS the only
  failure that suggests a restart;
* a probe that raises becomes an ``ok=False`` row, never a 500 (the probe
  framework's invariant);
* secrets are masked out of ``detail``/``evidence`` before they leave a probe.

The headline case (gateway healthy, a capability dead → core OK, that
capability failed at tier 3, no restart) is asserted directly.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from table_rows import row

from personalclaw.resilience import doctor
from personalclaw.resilience.doctor import (
    DoctorContext,
    Probe,
    ProbeResult,
    Tier,
    run_capability,
    run_doctor,
)

# ── probe builders (tiny injected probes; the framework is tested in isolation) ──


def _ok(cap: str, tier: Tier, detail: str = "ok") -> Probe:
    async def _run(ctx: DoctorContext) -> ProbeResult:
        return ProbeResult(ok=True, detail=detail)

    return Probe(f"{cap}.ok.{int(tier)}", cap, tier, _run, f"{cap} ok")


def _fail(cap: str, tier: Tier, detail: str = "boom") -> Probe:
    async def _run(ctx: DoctorContext) -> ProbeResult:
        return ProbeResult(ok=False, detail=detail)

    return Probe(f"{cap}.fail.{int(tier)}", cap, tier, _run, f"{cap} fail")


def _raiser(cap: str, tier: Tier, exc: Exception) -> Probe:
    async def _run(ctx: DoctorContext) -> ProbeResult:
        raise exc

    return Probe(f"{cap}.raise.{int(tier)}", cap, tier, _run, f"{cap} raise")


# ── the doctrine ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_capability_failure_never_marks_core_or_suggests_restart():
    """A tier-3 capability failure degrades ONLY that capability's row.

    The headline case: gateway healthy (core tiers pass) but a capability dead →
    core_ok stays True, restart is NOT suggested, only that capability is 'worst'.
    """
    probes = [
        _ok("core", Tier.PROCESS),
        _ok("core", Tier.SOCKET),
        _ok("core", Tier.CHEAP_RPC),
        _fail("local-models", Tier.CAPABILITY, "ollama dead; HF cache wiped"),
        _ok("memory", Tier.CAPABILITY),
    ]
    rep = await run_doctor(DoctorContext(), probes=probes)

    assert rep["core_ok"] is True  # doctrine: capability failure ≠ core failure
    assert rep["restart_suggested"] is False  # a capability never justifies restart
    assert rep["ok"] is False  # overall not-ok (a capability is down)...
    assert rep["worst"] == "local-models"  # ...and it's named
    assert rep["capabilities"]["local-models"]["ok"] is False
    assert rep["capabilities"]["memory"]["ok"] is True
    assert rep["skipped_capabilities"] == []  # core healthy → nothing skipped


@pytest.mark.asyncio
async def test_cheap_rpc_failure_short_circuits_and_suggests_restart():
    """A tier-2 failure is a CORE failure: tier-3 packs are skipped and restart is
    the (only) suggested remedy."""
    probes = [
        _ok("core", Tier.PROCESS),
        _ok("core", Tier.SOCKET),
        _fail("core", Tier.CHEAP_RPC, "status snapshot unreadable"),
        _ok("memory", Tier.CAPABILITY),  # must NOT run
        _fail("local-models", Tier.CAPABILITY),  # must NOT run
    ]
    rep = await run_doctor(DoctorContext(), probes=probes)

    assert rep["core_ok"] is False
    assert rep["restart_suggested"] is True  # cheap-RPC failure is the restart trigger
    # tier-3 packs were skipped, not run:
    assert "memory" not in rep["capabilities"]
    assert "local-models" not in rep["capabilities"]
    assert set(rep["skipped_capabilities"]) == {"memory", "local-models"}


@pytest.mark.asyncio
async def test_socket_failure_short_circuits_without_restart_flag():
    """A tier-1 (socket) failure is a core failure and short-circuits, but only the
    cheap-RPC tier sets restart_suggested — a socket failure does not."""
    probes = [
        _ok("core", Tier.PROCESS),
        _fail("core", Tier.SOCKET, "port not connectable"),
        _ok("core", Tier.CHEAP_RPC),  # not reached
        _ok("memory", Tier.CAPABILITY),  # skipped
    ]
    rep = await run_doctor(DoctorContext(), probes=probes)

    assert rep["core_ok"] is False
    assert rep["restart_suggested"] is False  # only cheap-RPC failure flags restart
    assert rep["skipped_capabilities"] == ["memory"]


@pytest.mark.asyncio
async def test_probe_that_raises_becomes_ok_false_never_propagates():
    """The probe framework's invariant: a probe exception is an ok=False row, not a
    raised error — run_doctor must never propagate a probe's bug."""
    probes = [
        _ok("core", Tier.PROCESS),
        _ok("core", Tier.SOCKET),
        _ok("core", Tier.CHEAP_RPC),
        _raiser("memory", Tier.CAPABILITY, RuntimeError("db handle exploded")),
    ]
    rep = await run_doctor(DoctorContext(), probes=probes)  # must not raise

    row = rep["capabilities"]["memory"]["probes"][0]
    assert row["ok"] is False
    assert "RuntimeError" in row["detail"]
    assert rep["core_ok"] is True  # a capability probe raising still isn't core


@pytest.mark.asyncio
async def test_secrets_masked_in_detail_and_evidence():
    """A credential in a probe's human output is run through ``redact()`` before it
    leaves the probe. Uses an AWS-key-shaped token — a pattern ``redact()``
    genuinely masks — to prove the masking is actually wired (not that redact()
    covers every shape; that's security.py's contract, not the Doctor's)."""

    async def _leaky(ctx: DoctorContext) -> ProbeResult:
        secret = "AKIA" + "B" * 16  # AWS access-key shape → redact() masks it
        return ProbeResult(ok=False, detail=f"auth failed with {secret}")

    probes = [
        _ok("core", Tier.PROCESS),
        _ok("core", Tier.SOCKET),
        _ok("core", Tier.CHEAP_RPC),
        Probe("model-providers.leak", "model-providers", Tier.CAPABILITY, _leaky, "leaky"),
    ]
    rep = await run_doctor(DoctorContext(), probes=probes)
    detail = rep["capabilities"]["model-providers"]["probes"][0]["detail"]
    assert "fake-aws-key-id-1" not in detail  # the raw credential must be gone
    assert "REDACTED" in detail  # ...replaced by the redaction marker


@pytest.mark.asyncio
async def test_all_healthy_report_is_ok():
    probes = [
        _ok("core", Tier.PROCESS),
        _ok("core", Tier.SOCKET),
        _ok("core", Tier.CHEAP_RPC),
        _ok("memory", Tier.CAPABILITY),
    ]
    rep = await run_doctor(DoctorContext(), probes=probes)
    assert rep["ok"] is True and rep["core_ok"] is True
    assert rep["worst"] == "" and rep["restart_suggested"] is False


# ── run_capability (the single-card re-probe) ────────────────────────────────


@pytest.mark.asyncio
async def test_run_capability_unknown_is_flagged():
    result = await run_capability("nope", DoctorContext())
    assert result["unknown"] is True and result["ok"] is True and result["probes"] == []


def test_doctor_error_codes_ride_the_registry():
    """The doctor's wire errors are registry-governed, not hand-built dicts.

    ``unknown_capability`` and ``doctor_disabled`` used to be literal
    ``{"error": {...}}`` payloads — codes the append-only rail could not see, so
    nothing protected them from being reworded or dropped. Both must be
    registered, and the handlers must emit them via ``json_error`` (asserted
    by every door, in the test below).
    """
    import json

    from personalclaw.http_errors import HTTP_ERROR_CODES, json_error

    assert "doctor_disabled" in HTTP_ERROR_CODES
    assert "unknown_capability" in HTTP_ERROR_CODES

    # The wire shape both handlers now produce.
    resp = json_error("unknown_capability", message="No such capability: nope.", status=404)
    body = json.loads(resp.body)
    assert resp.status == 404
    assert body["error"]["code"] == "unknown_capability"
    assert body["error"]["message"] == "No such capability: nope."


#: Every refusal a Doctor door answers: (method, path, body, doctor on, the code, the status).
_DOCTOR_REFUSALS = (
    ("GET", "/api/doctor/memory", None, False, "doctor_disabled", 404),
    ("POST", "/api/doctor/fix/x", {"confirm": True}, False, "doctor_disabled", 404),
    ("POST", "/api/doctor/simulate/surfacing", {"text": "x"}, False, "doctor_disabled", 404),
    ("POST", "/api/doctor/simulate/automation", {"trigger_id": "t"}, False, "doctor_disabled", 404),
    ("POST", "/api/doctor/remediation/run", {"confirm": True}, False, "doctor_disabled", 404),
    ("GET", "/api/doctor/crash/x.json", None, False, "doctor_disabled", 404),
    ("GET", "/api/doctor/nope", None, True, "unknown_capability", 404),
    ("POST", "/api/doctor/fix/x", {}, True, "confirm_required", 400),
    ("POST", "/api/doctor/fix/nope", {"confirm": True}, True, "unknown_fix", 404),
    ("POST", "/api/doctor/simulate/surfacing", {}, True, "text_required", 400),
    ("POST", "/api/doctor/simulate/automation", {}, True, "trigger_id_required", 400),
    (
        "POST",
        "/api/doctor/simulate/automation",
        {"trigger_id": "nope"},
        True,
        "unknown_trigger",
        404,
    ),
    ("POST", "/api/doctor/remediation/run", {}, True, "confirm_required", 400),
    ("GET", "/api/doctor/crash/nope.json", None, True, "not_found", 404),
)


@pytest.mark.asyncio
async def test_every_doctor_refusal_is_built_by_the_registry(monkeypatch, subtests):
    """Each Doctor door's refusal, driven through the handler the gateway's route table runs for
    it, with ``json_error`` replaced under every name that holds it by a stand-in that records
    the code it is asked for and builds the same response. Every refusal is the stand-in's: a
    door that built its own ``{"error": {...}}`` answers on the wire without asking it, so the
    append-only rail could not see its code."""
    from types import SimpleNamespace

    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
    from every_name import put_in_every_name
    from gateway_routes_shared import gateway_app

    import personalclaw.dashboard.handlers.doctor as doctor_handlers
    from personalclaw import http_errors

    original = http_errors.json_error
    asked: list[str] = []

    def _registry(code, *args, **kwargs):
        asked.append(code)
        return original(code, *args, **kwargs)

    put_in_every_name(monkeypatch, original, _registry)
    on = SimpleNamespace(doctor_enabled=True)
    off = SimpleNamespace(doctor_enabled=False)
    assert len(_DOCTOR_REFUSALS) == 14, "a refusal was dropped from the table"
    for method, path, body, enabled, code, status in _DOCTOR_REFUSALS:
        with row(subtests, method=method, path=path, enabled=enabled, code=code):
            gateway = gateway_app()
            match = await gateway.router.resolve(make_mocked_request(method, path, app=gateway))
            assert match.http_exception is None, f"the gateway serves no {method} {path}"
            app = web.Application()
            app.router.add_route(method, match.route.resource.canonical, match.handler)
            monkeypatch.setattr(doctor_handlers, "_resilience_cfg", lambda: on if enabled else off)
            asked.clear()
            async with TestClient(TestServer(app)) as client:
                answer = await client.request(method, path, json=body)
                said = await answer.json()
            assert answer.status == status, (answer.status, said)
            assert said["error"]["code"] == code, said
            assert asked == [code], f"the refusal was built without the registry: {asked}"


@pytest.mark.asyncio
async def test_run_capability_runs_only_that_capability(monkeypatch):
    monkeypatch.setattr(
        doctor,
        "_PROBES",
        [_ok("memory", Tier.CAPABILITY), _fail("channels", Tier.CAPABILITY)],
    )
    result = await run_capability("channels", DoctorContext())
    assert result["capability"] == "channels" and result["ok"] is False
    assert [p["capability"] for p in result["probes"]] == ["channels"]


# ── the real probe packs (against an isolated tmp home) ──────────────────────


@pytest.mark.asyncio
async def test_builtin_probes_registered():
    ids = {p.id for p in doctor.all_probes()}
    assert {
        "gateway.process",
        "gateway.socket",
        "gateway.status",
        "memory.store",
        "channels.transports",
        "local-models.providers",
        "apps.backends",
        "serving-fs.dist",
        "model-providers.health",
    } <= ids


@pytest.mark.asyncio
async def test_socket_probe_skips_when_no_port():
    """A standalone doctor run with no bound port is not a socket failure."""
    res = await doctor._probe_gateway_socket(DoctorContext(port=0))
    assert res.ok is True and "no gateway port" in res.detail


@pytest.mark.asyncio
async def test_memory_probe_fresh_home_is_ok(tmp_path, monkeypatch):
    """No memory.db yet (fresh install) → ok with a 'fresh install' note, not a fail."""
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    res = await doctor._probe_memory(DoctorContext(home=tmp_path))
    assert res.ok is True
    assert res.evidence["db_present"] is False


@pytest.mark.asyncio
async def test_memory_probe_detects_faiss_desync(tmp_path, monkeypatch):
    """An embedded row the index does not hold → a failed row that offers the rebuild Fix."""
    import json
    import sqlite3

    from personalclaw import vector_memory

    # The measurement, not faiss itself: with no live store the probe reads the sidecar.
    monkeypatch.setattr(vector_memory, "faiss_available", lambda: True)
    db = tmp_path / "memory.db"
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(
        "CREATE TABLE episodic_memories "
        "(id TEXT, is_deleted INTEGER, embedding BLOB, created_at TEXT)"
    )
    # two embedded, non-deleted rows at one width (two float32s each)
    conn.execute("INSERT INTO episodic_memories VALUES ('a', 0, zeroblob(8), '2026-09-01')")
    conn.execute("INSERT INTO episodic_memories VALUES ('b', 0, zeroblob(8), '2026-09-02')")
    conn.commit()
    conn.close()
    # faiss sidecar claims only ONE indexed id → desync
    (tmp_path / "memory.ids.json").write_text(json.dumps(["a"]), encoding="utf-8")

    res = await doctor._probe_memory(DoctorContext(home=tmp_path))
    assert res.ok is False
    assert res.detail == "faiss index desync: 1 of 2 embedded episodes indexed"
    assert res.evidence["embedded_episodes"] == 2 and res.evidence["indexed_episodes"] == 1
    assert res.evidence["missing"] == 1 and res.evidence["other_model"] == 0
    assert res.fix_id == doctor.MEMORY_INDEX_FIX


def _fake_pkg(root: Path, *, with_web_build: bool) -> Path:
    """A fake package tree at ``<root>/src/personalclaw`` with a real-directory static/dist.

    ``with_web_build`` decides which of the two layouts this is, and it is the ONLY
    difference between them:

    * ``True``  — a dev checkout: ``<root>/web/dist/index.html`` exists, so ``static/dist``
      is a directory standing where a symlink belongs. That IS the stale-SPA bug-class.
    * ``False`` — an installed wheel: there is no ``web/`` at all, so a real directory is
      exactly what was shipped and there is no symlink for it to shadow.

    The path is ``src/personalclaw`` and not ``pkg`` because ``resolve_website_dist``
    reads the repo root as two levels up from the package dir — the layout this project
    actually ships. The old fixture used ``<tmp>/pkg``, which made ``<tmp>`` look like a
    repo root with no ``web/``: an installed layout, asserted to be a defect.
    """
    pkg = root / "src" / "personalclaw"
    (pkg / "static" / "dist").mkdir(parents=True)
    (pkg / "static" / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    if with_web_build:
        (root / "web" / "dist").mkdir(parents=True)
        (root / "web" / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    return pkg


@pytest.mark.asyncio
async def test_serving_fs_probe_flags_copy_shadowing_symlink(tmp_path, monkeypatch):
    """A real-directory static/dist standing where a symlink belongs — a web/dist build
    exists to point at — is the stale-SPA bug-class and must be flagged."""
    import personalclaw

    pkg = _fake_pkg(tmp_path, with_web_build=True)
    monkeypatch.setattr(personalclaw, "__file__", str(pkg / "__init__.py"))

    res = await doctor._probe_serving_fs(DoctorContext(home=tmp_path))
    assert res.ok is False
    assert res.evidence["dist"]["kind"] == "copy"
    assert "stale SPA" in res.detail


@pytest.mark.asyncio
async def test_serving_fs_probe_does_not_call_an_installed_wheel_a_stale_spa(tmp_path, monkeypatch):
    """🔴 THE DEFECT: every pip-installed instance reported a permanent serving-fs fault.

    ``static/dist`` was classified ``copy`` on the mere fact of being a directory, and
    ``copy`` is rendered as "a COPY shadowing the runtime symlink (serves a stale SPA)".
    In a wheel a real directory is *what ships* — measured on a fresh container (0.1.3
    wheel, nothing configured): ``static/dist`` a real directory holding the very
    ``index.html`` whose ``/assets/index-*.js`` the gateway had just served 200, no
    ``web/`` anywhere in the image, and ``/api/doctor`` reporting ``serving-fs`` not ok.
    That put a degraded badge on a new user's home screen for a fault that cannot exist
    there, and the only remediation offered (``serving-fs.symlink-repair``) refuses on
    that layout with "no web/dist build found to link".

    🔑 The freshness half of this same probe already answers this correctly —
    ``spa_dist_freshness`` returns ``no-sources`` and documents it as "an installed wheel.
    Not checkable, never a fault." One half of the probe had the distinction; the other
    did not.

    🪤 The fixture differs from the arm above by ONE THING: whether ``web/dist`` exists.
    That is the whole discriminator, so a fix that hard-coded "a directory is fine" would
    pass this and break the arm above.
    """
    import personalclaw

    pkg = _fake_pkg(tmp_path, with_web_build=False)
    monkeypatch.setattr(personalclaw, "__file__", str(pkg / "__init__.py"))

    res = await doctor._probe_serving_fs(DoctorContext(home=tmp_path))
    assert res.evidence["dist"]["kind"] == "packaged"
    assert res.ok is True, res.detail
    assert "stale SPA" not in res.detail
    assert "shadowing" not in res.detail


@pytest.mark.asyncio
async def test_serving_fs_probe_still_fails_a_packaged_dist_with_no_index(tmp_path, monkeypatch):
    """🪤 VACUITY FLOOR. "An installed layout is never a fault" must not become "an
    installed layout is never CHECKED": a wheel built without the SPA serves the
    deliberate "Build the dashboard" placeholder behind a 200, which is the exact trap
    ``scripts/verify_wheel.py`` exists for. ``target_ok`` still has to bite.
    """
    import personalclaw

    pkg = _fake_pkg(tmp_path, with_web_build=False)
    (pkg / "static" / "dist" / "index.html").unlink()
    monkeypatch.setattr(personalclaw, "__file__", str(pkg / "__init__.py"))

    res = await doctor._probe_serving_fs(DoctorContext(home=tmp_path))
    assert res.ok is False
    assert "not resolvable" in res.detail


@pytest.mark.asyncio
async def test_serving_fs_probe_counts_pid_rows_by_their_pid_not_their_start(tmp_path, monkeypatch):
    """A pid-file row may end with when its process started, a number no pid can be: the probe
    counts each row by its own pid (the last of its first two fields), as it did before rows
    carried a start."""
    import os

    import personalclaw

    pkg = _fake_pkg(tmp_path, with_web_build=False)
    monkeypatch.setattr(personalclaw, "__file__", str(pkg / "__init__.py"))
    alive, gone = os.getpid(), 7_000_001  # this test's own pid, and one above any system's
    (tmp_path / "session_pids.txt").write_text(
        f"{alive}:{alive}:1734000000123456\n{alive}:{gone}:1734000000123457\n{gone}\n",
        encoding="utf-8",
    )
    (tmp_path / "agent_pids.txt").write_text(
        f"{gone}:{alive}:1734000000123458\n{alive}:{gone}\n", encoding="utf-8"
    )

    res = await doctor._probe_serving_fs(DoctorContext(home=tmp_path))
    assert res.evidence["dead_pids"] == 3


# ── 🔴 the state-inventory guard now has a runtime caller ──


@pytest.mark.asyncio
async def test_the_inventory_probe_reports_unclaimed_state(tmp_path):
    """🔴 THE DEFECT this probe closes. `durability.inventory.audit_home()` is the guard that "keeps
    the manifest honest … which is precisely how nine directories silently escaped backup before the
    inventory existed" — and it had **no runtime caller**. Its only invocations were in
    `test_durability_inventory.py`, against a hand-built eight-path fixture, so a store added after
    the manifest was written could not fail it.

    Pointed at a real home it reported 10 unclaimed paths and 5482 undeclared databases, including
    `learning.db` — verified absent from a real archive. A guard that only ever runs against its own
    fixture is testing the fixture.
    """
    import sqlite3

    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    (home / "brand_new_store").mkdir()
    (home / "brand_new_store" / "x.json").write_text("{}", encoding="utf-8")
    sqlite3.connect(str(home / "undeclared.db")).close()

    res = await doctor._probe_state_inventory(DoctorContext(home=home))

    assert res.ok is False
    assert "brand_new_store/" in res.evidence["unclaimed"]
    assert "undeclared.db" in res.evidence["undeclared_dbs"]
    assert "NO snapshot" in res.detail


@pytest.mark.asyncio
async def test_the_inventory_probe_passes_a_fully_claimed_home(tmp_path):
    """A home whose every path is declared must pass — otherwise the probe is noise the user learns
    to ignore, and a real gap arrives to an audience that has stopped reading."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    (home / "tasks").mkdir()
    (home / "gateway.log").write_text("noise", encoding="utf-8")  # ignored pattern

    res = await doctor._probe_state_inventory(DoctorContext(home=home))

    assert res.ok is True, res.detail
    assert res.evidence["unclaimed_count"] == 0


@pytest.mark.asyncio
async def test_the_inventory_probe_is_registered_as_a_CAPABILITY_probe(tmp_path):
    """Registered, not merely defined — the whole finding was a guard nobody called. `CAPABILITY`
    tier because unclaimed state is a coverage gap to surface, not a reason to call the gateway
    down:
    a lower tier would short-circuit the capability packs over an unrelated new file."""
    ids = {p.id: p for p in doctor.all_probes()}
    assert "durability.inventory" in ids, "the probe must be registered, not just defined"
    probe = ids["durability.inventory"]
    assert probe.tier is Tier.CAPABILITY
    assert probe.capability == "durability"


@pytest.mark.asyncio
async def test_the_inventory_probe_CAPS_its_evidence(tmp_path):
    """A `db_container` regression once produced 5478 rows. An unreadable evidence blob is the same
    failure as no evidence, so both lists are capped while the COUNTS stay exact."""
    import sqlite3

    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text("{}", encoding="utf-8")
    for i in range(30):
        sqlite3.connect(str(home / f"db{i:02d}.db")).close()

    res = await doctor._probe_state_inventory(DoctorContext(home=home))

    assert len(res.evidence["undeclared_dbs"]) == 20
    assert res.evidence["undeclared_db_count"] == 30


# ── memory-pipeline: the FLUSH_OK-streak alarm over REAL staging records ──
#
# The probe used to report structural presence and never alarm, on the stated grounds that
# "the richer FLUSH_OK-streak WARN arrives with the flywheel's records". The records exist
# now, so these tests are written against real ones: a `StagingStore` under `tmp_path`, its
# own `record_flush`/`stage` writers, and the REGISTERED row (`run_capability`) rather than
# the probe function alone — a probe that computes a WARN nothing surfaces is not a WARN.


def _staging(home):
    from personalclaw.learning.staging import StagingStore

    return StagingStore(home)


def _flush(store, outcome: str, *, cadence: str = "per_turn", cost: float = 0.0) -> None:
    from personalclaw.learning.staging import FlushOutcome

    store.record_flush(cadence=cadence, outcome=FlushOutcome(outcome), cost_usd=cost)


async def _memory_row(home):
    """The registered `memory-pipeline` capability row, exactly as the Doctor reports it."""
    report = await doctor.run_capability("memory-pipeline", DoctorContext(home=home))
    assert report["probes"], "the memory-pipeline row must have at least one registered probe"
    return report["probes"][0]


@pytest.mark.asyncio
async def test_memory_pipeline_warns_on_a_flush_ok_streak_with_nothing_produced(tmp_path):
    """The dead-read signature: passes completing, over and over, producing nothing.

    Written from real `flush_records` rows, and asserted through the registered capability
    row so the WARN is one a user can actually see.
    """
    store = _staging(tmp_path)
    for _ in range(12):
        _flush(store, "flush_ok", cost=0.001)
    store.close()

    row = await _memory_row(tmp_path)

    assert row["ok"] is False, row["detail"]
    assert "consecutive flush_ok" in row["detail"]
    assert row["evidence"]["all_ok_streak"] == 12
    assert row["evidence"]["produced"] == 0


@pytest.mark.asyncio
async def test_memory_pipeline_stays_ok_when_a_pass_actually_produced(tmp_path):
    """VACUITY. The same twelve OK passes must NOT warn once production is real —
    otherwise the streak rule is a clock, not a signal, and would light on every home."""
    store = _staging(tmp_path)
    for _ in range(12):
        _flush(store, "flush_ok")
    _flush(store, "flush_produced")  # most recent → the streak is broken
    store.close()

    row = await _memory_row(tmp_path)

    assert row["ok"] is True, row["detail"]
    assert row["evidence"]["all_ok_streak"] == 0
    assert row["evidence"]["produced"] == 1


@pytest.mark.asyncio
async def test_memory_pipeline_stays_ok_over_a_short_quiet_window(tmp_path):
    """VACUITY. A handful of turns that taught nothing is the NORMAL case — the threshold
    is what separates a quiet week from a dead reader, so a run under it must pass."""
    store = _staging(tmp_path)
    for _ in range(3):
        _flush(store, "flush_ok")
    store.close()

    row = await _memory_row(tmp_path)

    assert row["ok"] is True, row["detail"]
    assert row["evidence"]["all_ok_streak"] == 3


@pytest.mark.asyncio
async def test_memory_pipeline_warns_on_an_unconsumed_staging_backlog(tmp_path):
    """Capture works, the drain does not: the staging backlog.

    Uses the real `stage` writer, so the count is the store's own unconsumed-entry count
    rather than a number this test invented.
    """
    store = _staging(tmp_path)
    for i in range(doctor._MEMORY_BACKLOG_WARN + 5):
        store.stage(cadence="per_turn", kind="lesson", content=f"staged lesson {i}")
    _flush(store, "flush_produced")  # production is real, so ONLY the backlog can warn
    store.close()

    row = await _memory_row(tmp_path)

    assert row["ok"] is False, row["detail"]
    assert "unconsumed" in row["detail"]
    assert row["evidence"]["staging_backlog"] == doctor._MEMORY_BACKLOG_WARN + 5


@pytest.mark.asyncio
async def test_memory_pipeline_warns_on_a_flush_error(tmp_path):
    """A pass that RAISED used to vanish into a debug log. It is a first-class WARN now."""
    store = _staging(tmp_path)
    _flush(store, "flush_error")
    _flush(store, "flush_produced")
    store.close()

    row = await _memory_row(tmp_path)

    assert row["ok"] is False, row["detail"]
    assert "flush error" in row["detail"]
    assert row["evidence"]["errors"] == 1


@pytest.mark.asyncio
async def test_memory_pipeline_reports_the_per_op_cost_split(tmp_path):
    """ "Was it expensive" is one number; "expensive at WHAT" is the question that leads to a
    change. So the cadence split rides along as evidence, dearest
    first."""
    store = _staging(tmp_path)
    _flush(store, "flush_produced", cadence="per_turn", cost=0.02)
    _flush(store, "flush_produced", cadence="session_end", cost=0.50)
    store.close()

    row = await _memory_row(tmp_path)

    by_op = row["evidence"]["cost_by_op"]
    assert [entry["op"] for entry in by_op] == ["session_end", "per_turn"]  # dearest first
    assert by_op[0]["cost_usd"] == 0.5
    assert row["evidence"]["cost_usd"] == 0.52


@pytest.mark.asyncio
async def test_memory_pipeline_never_CREATES_the_staging_log(tmp_path):
    """Read-only by contract, in the strict sense. `StagingStore` writes its schema on the
    first cursor, so a probe that "just reads" would materialise `learning.db` in the home
    on every Doctor run — a write from the one module that promises never to make one."""
    from personalclaw.learning.staging import DB_FILE

    row = await _memory_row(tmp_path)

    assert row["ok"] is True, row["detail"]
    assert row["evidence"] == {"staging_log": False}
    assert not (tmp_path / DB_FILE).exists(), "the probe opened (and so created) the staging log"
