"""Tests for GET /api/config/schema endpoint.

Includes property-based tests (Properties 7, 8, 13) and unit tests for the
schema API endpoint covering filtering, content-type, and sensitive masking.
"""

import asyncio
import dataclasses
import json
import sys
import tempfile
import unittest.mock
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from hypothesis import given, settings
from hypothesis import strategies as st

from personalclaw.config.schema import SCHEMA_REGISTRY

pytestmark = pytest.mark.deep


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_app() -> web.Application:
    """Minimal aiohttp app with the schema endpoint."""
    from personalclaw.dashboard.handlers import api_config_schema

    app = web.Application()
    app.router.add_get("/api/config/schema", api_config_schema)
    return app


def _answer(registry: list, query: str = "") -> list[dict]:
    """The schema handler's entries for ``query``, read over ``registry`` in place of the
    shipped one."""
    from personalclaw.dashboard.handlers import api_config_schema

    module = sys.modules[api_config_schema.__module__]
    request = make_mocked_request("GET", f"/api/config/schema{query}")
    loop = asyncio.new_event_loop()
    try:
        with unittest.mock.patch.object(module, "SCHEMA_REGISTRY", registry):
            response = loop.run_until_complete(api_config_schema(request))
    finally:
        loop.close()
    return json.loads(response.body)["entries"]


_TAGS = ("alpha", "beta", "gamma")


@st.composite
def _registries(draw: st.DrawFn) -> list:
    """Planted registries, copies of a real entry with their tags and flags drawn. The shipped
    registry carries no tag at all, so a filter read over it could only ever answer "none"."""
    base = SCHEMA_REGISTRY[0]
    return [
        dataclasses.replace(
            base,
            path=f"planted.e{n}",
            tags=sorted(draw(st.sets(st.sampled_from(_TAGS)))),
            deprecated=draw(st.booleans()),
            sensitive=draw(st.booleans()),
            default_value="planted-default",
        )
        for n in range(draw(st.integers(min_value=1, max_value=6)))
    ]


# ---------------------------------------------------------------------------
# Property-based tests
# ---------------------------------------------------------------------------


class TestConfigApiProperties:
    """Property-based tests of the handler's filtering and masking, over planted registries.

    Each reads the handler's answer, never a filter the test writes itself: a property that
    filters the registry with an expression and then checks that same expression cannot fail.
    """

    # Property: Tag filtering returns exactly the entries whose tags meet the request
    @settings(deadline=None)
    @given(registry=_registries(), requested=st.sets(st.sampled_from(_TAGS), min_size=1))
    def test_tag_filtering_returns_only_matching_entries(
        self, registry: list, requested: set[str]
    ) -> None:
        answered = {e["path"] for e in _answer(registry, f"?tags={','.join(sorted(requested))}")}
        assert answered == {e.path for e in registry if set(e.tags) & requested}

    # Property: Deprecated filtering excludes exactly the deprecated entries
    @settings(deadline=None)
    @given(registry=_registries())
    def test_deprecated_filtering_excludes_deprecated(self, registry: list) -> None:
        answered = {e["path"] for e in _answer(registry, "?deprecated=false")}
        assert answered == {e.path for e in registry if not e.deprecated}
        assert {e["path"] for e in _answer(registry)} == {e.path for e in registry}

    # Property: A sensitive entry's default never leaves the handler; any other's does
    @settings(deadline=None)
    @given(registry=_registries())
    def test_sensitive_entries_have_null_default_in_api(self, registry: list) -> None:
        sensitive = {e.path for e in registry if e.sensitive}
        for entry in _answer(registry):
            expected = None if entry["path"] in sensitive else "planted-default"
            assert entry["defaultValue"] == expected, entry["path"]


# ---------------------------------------------------------------------------
# Unit tests for schema API endpoint
# ---------------------------------------------------------------------------


class TestSchemaApiEndpoint:
    """Unit tests for GET /api/config/schema."""

    @pytest.mark.asyncio
    async def test_returns_200_with_json_content_type(self) -> None:
        """GET /api/config/schema returns 200 with Content-Type: application/json."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema")
            body = await resp.text()
            assert resp.status == 200, f"Expected 200, got {resp.status}: {body}"
            assert "application/json" in resp.headers.get("Content-Type", "")
            data = await resp.json()
            assert "entries" in data
            assert isinstance(data["entries"], list)
            assert len(data["entries"]) > 0

    @pytest.mark.asyncio
    async def test_tags_query_param_filtering(self, monkeypatch) -> None:
        """tags query param keeps the entries that carry any requested tag.

        The shipped registry carries no tag, so this reads planted entries: read over the
        shipped one it skipped on every run."""
        from personalclaw.dashboard.handlers import api_config_schema

        base = SCHEMA_REGISTRY[0]
        planted = [
            dataclasses.replace(base, path="planted.a", tags=["alpha"]),
            dataclasses.replace(base, path="planted.ab", tags=["alpha", "beta"]),
            dataclasses.replace(base, path="planted.none", tags=[]),
        ]
        monkeypatch.setattr(sys.modules[api_config_schema.__module__], "SCHEMA_REGISTRY", planted)
        async with TestClient(TestServer(_make_app())) as client:
            for query, expected in (
                ("alpha", ["planted.a", "planted.ab"]),
                ("beta", ["planted.ab"]),
                ("beta,gamma", ["planted.ab"]),
                ("gamma", []),
            ):
                resp = await client.get(f"/api/config/schema?tags={query}")
                assert resp.status == 200
                data = await resp.json()
                assert sorted(e["path"] for e in data["entries"]) == expected, query

    @pytest.mark.asyncio
    async def test_tags_nonexistent_returns_empty(self) -> None:
        """tags query param with nonexistent tag returns empty entries."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema?tags=zzz_nonexistent_tag")
            assert resp.status == 200
            data = await resp.json()
            assert data["entries"] == []

    @pytest.mark.asyncio
    async def test_deprecated_false_excludes_deprecated(self) -> None:
        """deprecated=false query param excludes deprecated entries."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema?deprecated=false")
            assert resp.status == 200
            data = await resp.json()

            for entry_dict in data["entries"]:
                assert (
                    entry_dict["deprecated"] is False
                ), f"Entry {entry_dict['path']!r} is deprecated but was not excluded"

    @pytest.mark.asyncio
    async def test_sensitive_entries_have_null_default_value(self) -> None:
        """Sensitive entries in API response have defaultValue set to null."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema")
            assert resp.status == 200
            data = await resp.json()

            sensitive_entries = [e for e in data["entries"] if e["sensitive"]]
            for entry_dict in sensitive_entries:
                assert entry_dict["defaultValue"] is None, (
                    f"Sensitive entry {entry_dict['path']!r} should have "
                    f"null defaultValue but got {entry_dict['defaultValue']!r}"
                )

    @pytest.mark.asyncio
    async def test_unfiltered_returns_all_entries(self) -> None:
        """Without query params, returns all registry entries."""
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.get("/api/config/schema")
            assert resp.status == 200
            data = await resp.json()
            assert len(data["entries"]) == len(SCHEMA_REGISTRY)


# ---------------------------------------------------------------------------
# PersonalClaw Agent CRUD API tests (Tasks 5.3 + 5.4)
# ---------------------------------------------------------------------------


def _make_crud_app() -> web.Application:
    """Minimal aiohttp app with PersonalClaw Agent CRUD endpoints."""
    from personalclaw.dashboard.handlers import (
        api_personalclaw_agent_delete,
        api_personalclaw_agent_update,
        api_personalclaw_agents,
        api_personalclaw_agents_create,
    )

    app = web.Application()
    app.router.add_get("/api/agents", api_personalclaw_agents)
    app.router.add_post("/api/agents", api_personalclaw_agents_create)
    app.router.add_put("/api/agents/{name}", api_personalclaw_agent_update)
    app.router.add_delete("/api/agents/{name}", api_personalclaw_agent_delete)
    return app


def _write_config(data: dict, path: Path) -> None:
    """Write a config dict to a JSON file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _seed_config() -> dict:
    """Return a minimal config dict with a default agent."""
    return {
        "agents": {
            "default": {
                "provider_agent": "personalclaw",
                "default_dir": "",
                "memory_store": "default",
            },
        },
        "default_agent": "default",
    }


# ---------------------------------------------------------------------------
# Property-based tests
# ---------------------------------------------------------------------------


# Names `AppConfig.load()` injects itself, regardless of what the config file says
# (loader.py seeds the built-in native/loop/coder/planner/lite agents add-if-missing).
# A property test that draws a free-form agent name WILL eventually draw one of these,
# and the create endpoint then correctly answers 409 — which looked like a flaky test but
# was the strategy generating a name the API legitimately reserves. Derived from the
# source constants, not copy-pasted, so adding a built-in can't silently re-break this.
def _reserved_agent_names() -> frozenset[str]:
    from personalclaw.agents import defaults as _d

    names = {
        _d.DEFAULT_NATIVE_AGENT_NAME,
        _d.LOOP_WORKER_AGENT_NAME,
        _d.LOOP_PLANNER_AGENT_NAME,
        _d.CODER_AGENT_NAME,
        _d.CODE_PLANNER_AGENT_NAME,
        _d.LITE_AGENT_NAME,
        "default",
    }
    # Compare case-insensitively: the API's uniqueness check is on the exact key, but
    # `PersonalClaw` vs `personalclaw` differing only by case is a collision waiting to
    # be drawn, and excluding both costs nothing.
    return frozenset(n.lower() for n in names)


RESERVED_AGENT_NAMES = _reserved_agent_names()


class TestAgentCrudProperties:
    """Property-based tests for PersonalClaw Agent CRUD round-trips."""

    # Property: CRUD create round-trip
    @settings(deadline=None)
    @given(
        # The API validates names against ^[a-zA-Z0-9_-]{1,64}$ (ASCII only),
        # so the strategy must draw from that same alphabet.
        name=st.text(
            alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-",
            min_size=1,
            max_size=30,
        ).filter(lambda s: s[0].isalnum()),
        provider_agent=st.sampled_from(["personalclaw", "oncall", "research", "coding"]),
        default_dir=st.sampled_from(["default", "oncall", "research"]),
        memory_store=st.sampled_from(["default", "oncall-kb", "research-mem"]),
    )
    @pytest.mark.asyncio
    async def test_crud_create_round_trip(
        self,
        name: str,
        provider_agent: str,
        default_dir: str,
        memory_store: str,
    ) -> None:
        """Creating an agent via POST and listing via GET returns the agent."""
        name = name.strip()
        if not name or name.lower() in RESERVED_AGENT_NAMES:
            return  # a name the loader injects itself — 409 is the CORRECT answer

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    # Create
                    resp = await client.post(
                        "/api/agents",
                        json={
                            "name": name,
                            "provider_agent": provider_agent,
                            "default_dir": default_dir,
                            "memory_store": memory_store,
                        },
                    )
                    assert resp.status == 200

                    # List and verify
                    resp = await client.get("/api/agents")
                    assert resp.status == 200
                    data = await resp.json()
                    agents_by_name = {a["name"]: a for a in data["agents"]}
                    name_key = name.lower()
                    assert name_key in agents_by_name
                    created = agents_by_name[name_key]
                    assert created["provider_agent"] == provider_agent
                    assert created["default_dir"] == default_dir
                    assert created["memory_store"] == memory_store
        finally:
            tmp.unlink(missing_ok=True)

    # Property: CRUD update round-trip
    # deadline disabled — CRUD tests spin up aiohttp TestServer per example,
    # timing varies with xdist parallelism and platform (aarch64 vs x86)
    @settings(deadline=None)
    @given(
        data=st.data(),
    )
    @pytest.mark.asyncio
    async def test_crud_update_round_trip(self, data: st.DataObject) -> None:
        """Updating an agent's fields via PUT and listing returns updated values."""
        # Draw which fields to update
        update_provider = data.draw(st.booleans())
        update_ws = data.draw(st.booleans())
        update_ms = data.draw(st.booleans())
        if not (update_provider or update_ws or update_ms):
            update_provider = True  # ensure at least one field updated

        new_provider = data.draw(st.sampled_from(["personalclaw", "oncall", "research"]))
        new_ws = data.draw(st.sampled_from(["default", "oncall"]))
        new_ms = data.draw(st.sampled_from(["default", "oncall-kb"]))

        seed = _seed_config()
        seed["agents"]["test-agent"] = {
            "provider_agent": "personalclaw",
            "default_dir": "default",
            "memory_store": "default",
        }

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(seed, f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    body: dict = {}
                    if update_provider:
                        body["provider_agent"] = new_provider
                    if update_ws:
                        body["default_dir"] = new_ws
                    if update_ms:
                        body["memory_store"] = new_ms

                    # Several fields at once is a record write: it names the revision the list
                    # reported for the agent, as the editor does (`personalclaw/stale_write.py`).
                    listed = (await (await client.get("/api/agents")).json())["agents"]
                    base = next(a for a in listed if a["name"] == "test-agent")["revision"]
                    resp = await client.put(
                        "/api/agents/test-agent", json=body, headers={"If-Match": f'"{base}"'}
                    )
                    assert resp.status == 200

                    resp = await client.get("/api/agents")
                    data_resp = await resp.json()
                    agents_by_name = {a["name"]: a for a in data_resp["agents"]}
                    agent = agents_by_name["test-agent"]

                    if update_provider:
                        assert agent["provider_agent"] == new_provider
                    else:
                        assert agent["provider_agent"] == "personalclaw"
                    if update_ws:
                        assert agent["default_dir"] == new_ws
                    else:
                        assert agent["default_dir"] == "default"
                    if update_ms:
                        assert agent["memory_store"] == new_ms
                    else:
                        assert agent["memory_store"] == "default"
        finally:
            tmp.unlink(missing_ok=True)

    # Property: CRUD delete round-trip
    @settings(deadline=None)
    @given(
        # API name contract: ^[a-zA-Z0-9_-]{1,64}$ (ASCII only).
        name=st.text(
            alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-",
            min_size=1,
            max_size=30,
        ).filter(lambda s: s[0].isalnum()),
    )
    @pytest.mark.asyncio
    async def test_crud_delete_round_trip(self, name: str) -> None:
        """Deleting a non-default agent via DELETE removes it from the list."""
        name = name.strip()
        if not name or name.lower() in RESERVED_AGENT_NAMES:
            return  # a name the loader injects itself — see RESERVED_AGENT_NAMES

        seed = _seed_config()
        seed["agents"][name] = {
            "provider_agent": "personalclaw",
            "default_dir": "default",
            "memory_store": "default",
        }

        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(seed, f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.delete(f"/api/agents/{name}")
                    assert resp.status == 200

                    resp = await client.get("/api/agents")
                    data_resp = await resp.json()
                    agent_names = [a["name"] for a in data_resp["agents"]]
                    assert name.lower() not in agent_names
        finally:
            tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Unit tests for CRUD edge cases (Task 5.4)
# ---------------------------------------------------------------------------


class TestAgentCrudEdgeCases:
    """Unit tests for PersonalClaw Agent CRUD error handling."""

    @pytest.mark.asyncio
    async def test_create_duplicate_returns_409(self) -> None:
        """POST /api/agents with existing name returns 409."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.post(
                        "/api/agents",
                        json={"name": "default", "provider_agent": "personalclaw"},
                    )
                    assert resp.status == 409
                    data = await resp.json()
                    assert "already exists" in data["error"]
        finally:
            tmp.unlink(missing_ok=True)

    @pytest.mark.asyncio
    async def test_update_nonexistent_returns_404(self) -> None:
        """PUT /api/agents/{name} with non-existent name returns 404."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.put(
                        "/api/agents/nonexistent",
                        json={"provider_agent": "test"},
                    )
                    assert resp.status == 404
                    data = await resp.json()
                    assert "not found" in data["error"]
        finally:
            tmp.unlink(missing_ok=True)

    @pytest.mark.asyncio
    async def test_delete_default_agent_returns_409(self) -> None:
        """DELETE /api/agents/{name} targeting default_agent returns 409."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.delete("/api/agents/default")
                    assert resp.status == 409
                    data = await resp.json()
                    assert "Cannot delete default agent" in data["error"]
        finally:
            tmp.unlink(missing_ok=True)

    @pytest.mark.asyncio
    async def test_delete_nonexistent_returns_404(self) -> None:
        """DELETE /api/agents/{name} with non-existent name returns 404."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.delete("/api/agents/nonexistent")
                    assert resp.status == 404
                    data = await resp.json()
                    assert "not found" in data["error"]
        finally:
            tmp.unlink(missing_ok=True)

    @pytest.mark.asyncio
    async def test_create_empty_name_returns_400(self) -> None:
        """POST /api/agents with empty name returns 400."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.post(
                        "/api/agents",
                        json={"name": "", "provider_agent": "personalclaw"},
                    )
                    assert resp.status == 400
                    data = await resp.json()
                    assert "required" in data["error"].lower()
        finally:
            tmp.unlink(missing_ok=True)

    @pytest.mark.asyncio
    async def test_create_whitespace_name_returns_400(self) -> None:
        """POST /api/agents with whitespace-only name returns 400."""
        with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
            json.dump(_seed_config(), f)
            tmp = Path(f.name)

        try:
            with unittest.mock.patch("personalclaw.config.loader.config_path", return_value=tmp):
                async with TestClient(TestServer(_make_crud_app())) as client:
                    resp = await client.post(
                        "/api/agents",
                        json={"name": "   ", "provider_agent": "personalclaw"},
                    )
                    assert resp.status == 400
        finally:
            tmp.unlink(missing_ok=True)
