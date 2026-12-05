"""An install's scan leaves the gateway answering.

Installing a skill from a marketplace, or a pack from a one-link document, reads every file of it
with the install scanner, and a scan of a large file takes seconds. The two routes ran it in their
handler, on the event loop, so for as long as the scan took the gateway answered no other request:
no chat, no approval, no API call. Each runs it on a worker thread, as an app's install already
does, and another request is answered while it scans.

Test list first: the closest tests are ``test_skill_install_guarded.py::test_clean_skill_commits``,
which installs a skill from a fake marketplace through ``install_guarded`` itself, and
``test_packs_kinds.py::test_one_link_imports_through_the_same_pipeline``, which imports a one-link
document through ``import_onelink``. Neither can take this row: both call the install directly,
with no route and no event loop to stay free, and the first is a quick module, which may not wait
on a scan held for seconds.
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

from personalclaw import supply_chain
from personalclaw.dashboard.handlers import packs as pack_routes
from personalclaw.dashboard.handlers import skills as skill_routes
from personalclaw.packs import bundled as pack_bundled
from personalclaw.packs import onelink
from personalclaw.skills import marketplace
from personalclaw.skills.marketplace import SkillDetail, SkillsMarketplace, SkillsRegistry

pytestmark = [pytest.mark.security, pytest.mark.deep]

#: How long the planted scan is held, at most, when the test never lets it go.
_HOLD = 3.0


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
        assert await asyncio.to_thread(held_scan.started.wait, _HOLD), "the install never scanned"
        ping = await client.get("/ping")
        answered_while_scanning = ping.status == 200 and not held_scan.finished.is_set()
        held_scan.release.set()
        response = await install
        assert answered_while_scanning, "the gateway answered nothing while the install scanned"
        assert response.status == created, await response.text()
