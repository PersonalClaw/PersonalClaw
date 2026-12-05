"""An install's scan leaves the gateway answering, and the pack writes still run one at a time.

Installing a skill from a marketplace, or a pack from a one-link document, reads every file of it
with the install scanner, and a scan of a large file takes seconds. The two routes ran it in their
handler, on the event loop, so for as long as the scan took the gateway answered no other request:
no chat, no approval, no API call. Each runs it on a worker thread, as an app's install already
does, and another request is answered while it scans.

On the loop, the pack routes' writes could never overlap. On worker threads they could: the
installed-pack ledger is read, changed and written back whole, so a setup answer saved while
another pack's import writes the ledger would drop the import's record, or the import would drop
the answer. Every pack route that writes takes one lock, so a setup answer waits for the import,
and both land.

Test list first: the closest tests are ``test_skill_install_guarded.py::test_clean_skill_commits``,
which installs a skill from a fake marketplace through ``install_guarded`` itself, and
``test_packs_kinds.py::test_one_link_imports_through_the_same_pipeline``, which imports a one-link
document through ``import_onelink``. Neither can take these rows: both call the install directly,
with no route and no event loop to stay free, and the first is a quick module, which may not wait
on a scan held for seconds. For the ledger row, the closest is
``test_packs_kinds.py::test_bundled_install_route_drives_the_whole_flow``, which saves a setup
answer through its route after a bundled install; it calls each route alone, one after another, so
no two writes ever overlap there.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from personalclaw import atomic_write as atomic_write_module
from personalclaw import supply_chain
from personalclaw.dashboard.handlers import packs as pack_routes
from personalclaw.dashboard.handlers import skills as skill_routes
from personalclaw.packs import bundled as pack_bundled
from personalclaw.packs import onelink
from personalclaw.packs.import_ import import_pack
from personalclaw.packs.installed import LEDGER_FILE, load_installed
from personalclaw.skills import marketplace
from personalclaw.skills.marketplace import SkillDetail, SkillsMarketplace, SkillsRegistry

pytestmark = [pytest.mark.security, pytest.mark.deep]

#: How long a planted hold lasts, at most, when the test never lets it go. A run that works lets
#: it go itself, so only a run that holds the event loop waits this long.
_HOLD = 15.0


class _Market(SkillsMarketplace):
    """A marketplace offering one clean skill."""

    def search(self, query, limit=20):
        return []

    def fetch(self, skill_id):
        body = f"---\nname: {skill_id}\ndescription: A benign helper.\n---\n\n# {skill_id}\n"
        return SkillDetail(
            id=skill_id, name=skill_id, files=[{"path": "SKILL.md", "contents": body}]
        )

    @property
    def marketplace_type(self):
        return "fake"

    @property
    def trust_tier(self):
        return "community"


class _HeldScan:
    """The scanner's own scan, held at its first call until the test lets it go."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def __call__(self, scanner: Any, *args: Any, **kwargs: Any) -> Any:
        first = not self.started.is_set()
        self.started.set()
        if first:
            self.release.wait(_HOLD)
        try:
            return self.real(scanner, *args, **kwargs)
        finally:
            if first:
                self.finished.set()


@pytest.fixture
def held_scan(monkeypatch, tmp_path) -> _HeldScan:
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path / "home"))
    held = _HeldScan(supply_chain.SkillScanner.scan)

    def scan(scanner: Any, *args: Any, **kwargs: Any) -> Any:
        return held(scanner, *args, **kwargs)

    monkeypatch.setattr(supply_chain.SkillScanner, "scan", scan)
    # A skill's install scans through the shared `default_scanner`. A test that patched that
    # instance's own `scan` leaves the real method on it when its patch is undone, which would
    # hide the class's held scan from it, so this test reads the class's for as long as it runs.
    if "scan" in vars(supply_chain.default_scanner):
        monkeypatch.delattr(supply_chain.default_scanner, "scan")
    return held


def _skill_install(monkeypatch, tmp_path: Path) -> tuple[str, Any, dict[str, Any], int]:
    registry = SkillsRegistry()
    registry.register("fake", _Market())
    monkeypatch.setattr(marketplace, "get_default_skills_registry", lambda: registry)
    body = {"id": "helper", "marketplace": "fake"}
    return "/api/skills/install", skill_routes.api_skills_install, body, 201


def _one_link(monkeypatch, tmp_path: Path) -> tuple[str, Any, dict[str, Any], int]:
    doc = onelink.to_onelink(pack_bundled.build_bundled("health-os", tmp_path / "h.pclaw"))
    source = pack_bundled.get_bundled("health-os")
    assert source is not None
    declared = json.loads((source.source / "connectors.json").read_text(encoding="utf-8"))
    skip = {str(row["name"]): {"mode": "skip"} for row in declared}
    body = {"link": doc, "connector_choices": skip}
    return "/api/packs/one-link", pack_routes.api_pack_one_link, body, 200


async def _ping(request: web.Request) -> web.Response:
    return web.Response(text="pong")


async def _until(event: threading.Event, request: asyncio.Task[Any], what: str) -> None:
    """Wait for *event*, failing with the route's own answer if it answered first.

    Polled in short steps on the loop, so a route that holds the loop still sets the event before
    this reads it again, and one that answers without reaching the hold is named by its answer.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _HOLD
    while not event.is_set():
        if request.done():
            answer = request.result()
            text = await answer.text()
            raise AssertionError(f"{what}: the route answered {answer.status} first: {text}")
        assert loop.time() < deadline, what
        await asyncio.sleep(0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [_skill_install, _one_link], ids=["a-skill", "a-one-link-pack"])
async def test_another_request_is_answered_while_an_install_scans(
    route, held_scan: _HeldScan, monkeypatch, tmp_path
) -> None:
    path, handler, body, created = route(monkeypatch, tmp_path)
    app = web.Application()
    app.router.add_post(path, handler)
    app.router.add_get("/ping", _ping)
    async with TestClient(TestServer(app)) as client:
        install = asyncio.create_task(client.post(path, json=body))
        await _until(held_scan.started, install, "the install never scanned")
        ping = await client.get("/ping")
        answered_while_scanning = ping.status == 200 and not held_scan.finished.is_set()
        held_scan.release.set()
        response = await install
        assert answered_while_scanning, "the gateway answered nothing while the install scanned"
        assert response.status == created, await response.text()


class _HeldLedgerWrite:
    """The pack ledger's first write, held until the test lets it go: the import has read the
    ledger and not yet written it back."""

    def __init__(self, real: Any) -> None:
        self.real = real
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def __call__(self, path: Path | str, *args: Any, **kwargs: Any) -> Any:
        first = Path(path).name == LEDGER_FILE and not self.started.is_set()
        if first:
            self.started.set()
            self.release.wait(_HOLD)
        try:
            return self.real(path, *args, **kwargs)
        finally:
            if first:
                self.finished.set()


class _WatchedLock:
    """The pack-write lock, telling the test when a second writer has to wait for it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.waited = threading.Event()

    def __enter__(self) -> _WatchedLock:
        if not self.lock.acquire(blocking=False):
            self.waited.set()
            self.lock.acquire()
        return self

    def __exit__(self, *exc: object) -> None:
        self.lock.release()


def _skip_connectors(pack_name: str) -> dict[str, dict[str, str]]:
    source = pack_bundled.get_bundled(pack_name)
    assert source is not None
    declared = json.loads((source.source / "connectors.json").read_text(encoding="utf-8"))
    return {str(row["name"]): {"mode": "skip"} for row in declared}


@pytest.mark.asyncio
async def test_a_setup_answer_waits_for_a_pack_import_writing_the_ledger(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv("PERSONALCLAW_HOME", str(tmp_path / "home"))
    import_pack(
        pack_bundled.build_bundled("personal-cfo", tmp_path / "cfo.pclaw"),
        connector_choices=_skip_connectors("personal-cfo"),
    )
    folder = tmp_path / "statements"
    folder.mkdir()
    held = _HeldLedgerWrite(atomic_write_module.atomic_write)
    monkeypatch.setattr(atomic_write_module, "atomic_write", held)
    writes = _WatchedLock()
    monkeypatch.setattr(pack_routes, "_PACK_WRITES", writes)
    app = web.Application()
    app.router.add_post("/api/packs/bundled/{name}/install", pack_routes.api_pack_bundled_install)
    app.router.add_post("/api/packs/{name}/bindings", pack_routes.api_pack_bindings)
    async with TestClient(TestServer(app)) as client:
        install = asyncio.create_task(
            client.post(
                "/api/packs/bundled/health-os/install",
                json={"connector_choices": _skip_connectors("health-os")},
            )
        )
        await _until(held.started, install, "the import never wrote the ledger")
        answer = asyncio.create_task(
            client.post(
                "/api/packs/personal-cfo/bindings",
                json={"key": "finance_folder", "value": str(folder)},
            )
        )
        # The answer either waits for the lock the import holds, or is written meanwhile.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _HOLD
        while not (writes.waited.is_set() or answer.done()):
            assert loop.time() < deadline, "the setup answer neither waited nor answered"
            await asyncio.sleep(0.05)
        answered_mid_write = answer.done() and not held.finished.is_set()
        held.release.set()
        installed, bound = await install, await answer
        assert installed.status == 200, await installed.text()
        assert bound.status == 200, await bound.text()
    records = {pack.name: pack for pack in load_installed()}
    assert not answered_mid_write, "the setup answer was written while the import wrote the ledger"
    assert set(records) == {"personal-cfo", "health-os"}, "a pack's record was dropped"
    assert records["personal-cfo"].bound == {"finance_folder": str(folder.resolve())}
