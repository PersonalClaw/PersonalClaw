"""A model app's type and catalogs, registered at import, act while its capability runs (#3843).

A multi-instance model app builds nothing in its capability's factory: its chat type, its
discovery catalog and its media catalogs register when its module is imported (Amazon Bedrock's
``register_type`` and ``register_catalog``, OpenAI's image catalog), so they answered whatever its
switches said, and an instance of that type kept chatting with the capability switched off.

Each is the app's capabilities' whose provider type it is (``providerType``, the rule the
Add-instance form reads, ``model_provider_type``). The chat type and its discovery catalog act
while one of those that declares ``chat`` is running; a media catalog while one that declares its
kind is. A build that is held says which capability holds it and why. A type core registers acts
always.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_an_apps_media_scanner_follows_its_capability import _Models
from test_each_capability_has_its_own_switch import _gateway

from personalclaw import app_code, media_catalogs
from personalclaw.apps import app_manager, manager
from personalclaw.llm.capabilities import Capability, ProviderCapability
from personalclaw.llm.registry import ProviderEntry, ProviderResolutionError, get_default_registry
from personalclaw.providers import registry as registry_module

pytestmark = [pytest.mark.security, pytest.mark.quick]

APP = "chat-kit"
INSTANCE = "my-chat-kit"

_PROVIDER_PY = """
from personalclaw.sdk.model import (
    Capability,
    MediaCatalog,
    MediaModel,
    ProviderCapability,
    get_default_registry,
    register_media_catalog,
)


class _Chat:
    pass


class _Catalog:
    pass


def _factory(*, entry, session_key=None, **kwargs):
    return _Chat()


def _catalog(options, model=""):
    return _Catalog()


get_default_registry().register_type(
    ProviderCapability(
        type="chat-kit",
        capabilities=frozenset({Capability.CHAT}),
        supports_streaming=False,
        supports_tools=False,
        supports_embeddings=False,
        supports_vision=False,
        max_context_tokens=0,
    ),
    _factory,
)
get_default_registry().register_catalog("chat-kit", _catalog)
register_media_catalog("image_gen", "chat-kit", MediaCatalog(models=(MediaModel(name="kit-1"),)))


def create(config):
    return None
"""


def _model(id_: str, label: str, kinds: list[str], provider_type: str = APP) -> dict[str, Any]:
    return {
        "type": "model",
        "implementation": "provider:create",
        "id": id_,
        "label": label,
        "providerType": provider_type,
        "capabilities": kinds,
    }


CAPABILITIES = [
    _model("talk", "Talk with the model", ["chat"]),
    _model("pictures", "Make pictures", ["image_gen"]),
]


@pytest.fixture
def kit(tmp_path, monkeypatch) -> Path:
    import personalclaw.config.loader as loader

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(manager, "config_dir", lambda: tmp_path)
    reg = registry_module.ProviderRegistry()
    reg.register_type_handler("model", _Models())  # type: ignore[arg-type]
    monkeypatch.setattr(registry_module, "_registry", reg)
    get_default_registry().register_entry(ProviderEntry(name=INSTANCE, type=APP, model="kit-chat"))
    yield tmp_path
    get_default_registry().unregister_entry(INSTANCE)
    app_code.release(APP)


def _install(root: Path, providers: list[dict[str, Any]] | None = None) -> None:
    d = root / "bundle" / APP
    d.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Chat Kit",
        "description": "A demo model app with chat and pictures.",
        "providers": providers or CAPABILITIES,
    }
    (d / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "provider.py").write_text(_PROVIDER_PY, encoding="utf-8")
    res = app_manager.install(d, confirm=True)
    assert res.ok, res.error


async def _switch(client: TestClient, capability: str, to: str) -> None:
    resp = await client.post(f"/api/apps/{APP}/capabilities/{capability}/{to}")
    assert resp.status == 200, await resp.text()


def _builds() -> bool:
    try:
        get_default_registry().build(INSTANCE)
    except ProviderResolutionError:
        return False
    return True


@pytest.mark.asyncio
async def test_an_instance_builds_only_while_the_chat_capability_of_its_type_runs(kit) -> None:
    _install(kit)
    assert _builds()
    async with TestClient(TestServer(_gateway())) as client:
        await _switch(client, "talk", "off")
        with pytest.raises(ProviderResolutionError) as held:
            get_default_registry().build(INSTANCE)
        assert "Chat Kit's Talk with the model is switched off" in str(held.value), held.value
        assert INSTANCE in str(held.value) and "'chat-kit'" in str(held.value)
        await _switch(client, "talk", "on")
        assert _builds()


@pytest.mark.asyncio
async def test_the_discovery_catalog_follows_the_chat_capability(kit) -> None:
    _install(kit)
    entry = get_default_registry().get_entry(INSTANCE)
    assert get_default_registry().catalog_of(APP) is not None
    assert get_default_registry().build_catalog(entry) is not None
    async with TestClient(TestServer(_gateway())) as client:
        await _switch(client, "talk", "off")
        assert get_default_registry().catalog_of(APP) is None
        assert get_default_registry().build_catalog(entry) is None, "no discovery while it is off"
        await _switch(client, "pictures", "off")
        await _switch(client, "pictures", "on")
        assert get_default_registry().catalog_of(APP) is None, "pictures does not serve chat"


@pytest.mark.asyncio
async def test_a_media_catalog_follows_the_capability_that_declares_its_kind(kit) -> None:
    _install(kit)
    assert media_catalogs.get_media_catalog("image_gen", APP) is not None
    async with TestClient(TestServer(_gateway())) as client:
        await _switch(client, "pictures", "off")
        assert media_catalogs.get_media_catalog("image_gen", APP) is None
        assert _builds(), "the chat capability still runs"
        await _switch(client, "pictures", "on")
        assert media_catalogs.get_media_catalog("image_gen", APP) is not None


def test_a_failed_chat_capability_holds_its_type_and_says_why(kit, monkeypatch) -> None:
    handler = registry_module.get_provider_registry()._type_handlers["model"]  # noqa: SLF001
    handler.fail["talk"] = "the endpoint refused the key"
    _install(kit)
    with pytest.raises(ProviderResolutionError) as held:
        get_default_registry().build(INSTANCE)
    said = str(held.value)
    assert "Chat Kit's Talk with the model failed: the endpoint refused the key." in said, said
    assert "switched off" not in said, "a failed capability is not said to be off"


def test_a_state_that_cannot_be_read_holds_the_type(kit, monkeypatch) -> None:
    from personalclaw.apps import capability_switches

    _install(kit)

    def unreadable(*_: Any, **__: Any) -> str:
        raise OSError("installed.json could not be read")

    monkeypatch.setattr(capability_switches, "registration_refusal", unreadable)
    assert not _builds()
    assert get_default_registry().catalog_of(APP) is None


def test_a_type_core_registers_builds_whatever_the_switches_say(kit) -> None:
    def factory(*, entry: ProviderEntry, session_key: str | None = None, **_: Any) -> object:
        return object()

    reg = get_default_registry()
    reg.register_type(
        ProviderCapability(
            type="core-kit",
            capabilities=frozenset({Capability.CHAT}),
            supports_streaming=False,
            supports_tools=False,
            supports_embeddings=False,
            supports_vision=False,
            max_context_tokens=0,
        ),
        factory,
    )
    reg.register_entry(ProviderEntry(name="core-instance", type="core-kit", model="m"))
    try:
        assert reg.build("core-instance") is not None
    finally:
        reg.unregister_entry("core-instance")
        reg._forget_type("core-kit", factory)  # noqa: SLF001 — the type this test registered


@pytest.mark.asyncio
async def test_a_type_core_registers_after_an_apps_is_dropped_is_cores(kit) -> None:
    """A reset that drops the registry's tables by hand leaves no owner behind for the next
    registration of the type: core's registration of it acts with the app's capability off."""

    def factory(*, entry: ProviderEntry, session_key: str | None = None, **_: Any) -> object:
        return object()

    _install(kit)
    reg = get_default_registry()
    async with TestClient(TestServer(_gateway())) as client:
        await _switch(client, "talk", "off")
    for table in (reg._factories, reg._capabilities):  # noqa: SLF001 — what a reset drops
        table.pop(APP, None)
    reg.register_type(
        ProviderCapability(
            type=APP,
            capabilities=frozenset({Capability.CHAT}),
            supports_streaming=False,
            supports_tools=False,
            supports_embeddings=False,
            supports_vision=False,
            max_context_tokens=0,
        ),
        factory,
    )
    try:
        assert _builds(), "core's type, so no capability holds it"
    finally:
        reg._forget_type(APP, factory)  # noqa: SLF001 — the type this test registered


#: Two model capabilities of the app's type, neither declaring chat, so the type belongs to both,
#: and one of another type.
SHARED = [
    _model("talk", "Talk with the model", ["vision"]),
    _model("pictures", "Make pictures", ["image_gen"]),
    _model("elsewhere", "Listen elsewhere", ["stt"], provider_type="other-kit"),
]


def test_a_type_two_capabilities_serve_builds_while_either_runs(kit) -> None:
    _install(kit, SHARED)
    registry_module.get_provider_registry().disable(APP, "talk")
    assert _builds(), "pictures serves the type too, and it runs"


def test_another_types_capability_running_does_not_serve_this_type(kit) -> None:
    _install(kit, SHARED)
    registry_module.get_provider_registry().disable(APP, "talk")
    registry_module.get_provider_registry().disable(APP, "pictures")
    with pytest.raises(ProviderResolutionError):
        get_default_registry().build(INSTANCE)  # "elsewhere" runs, but it is another type's


def test_an_app_with_no_installed_record_registers_as_before_the_switches(kit) -> None:
    """Its code loaded with no installed record to switch it by (a CLI process, a harness that
    loads an app's module by hand), an app's type builds whatever its capabilities' records
    say, and leaves with its code."""
    from personalclaw.apps import manager as apps_manager

    _install(kit)
    registry_module.get_provider_registry().disable(APP, "talk")
    assert not _builds()
    assert apps_manager._read_installed(APP) is not None
    for path in kit.rglob("installed.json"):
        if APP in path.parts:
            path.unlink()
    assert apps_manager._read_installed(APP) is None
    assert _builds(), "no record to switch it by: it acts"


def test_an_installed_record_that_cannot_be_read_holds_the_type(kit) -> None:
    """Only a missing record lets an app's registrations act as before the switches: one that is
    there but cannot be read holds them, as switches that cannot be read run nothing."""
    from personalclaw.apps import manager as apps_manager

    _install(kit)
    registry_module.get_provider_registry().disable(APP, "talk")
    records = [p for p in kit.rglob("installed.json") if APP in p.parts]
    assert records
    for path in records:
        path.write_text("{ not json", encoding="utf-8")
    assert apps_manager._read_installed(APP) is None, "it cannot be read"
    with pytest.raises(ProviderResolutionError):
        get_default_registry().build(INSTANCE)


def _a_directory(path: Path) -> None:
    path.mkdir()


def _a_dangling_link(path: Path) -> None:
    path.symlink_to(path.with_name("gone.json"))


def _a_pipe(path: Path) -> None:
    os.mkfifo(path)


def _under_a_file(path: Path) -> None:
    shutil.rmtree(path.parent)
    path.parent.write_text("", encoding="utf-8")


@pytest.mark.parametrize("plant", [_a_directory, _a_dangling_link, _a_pipe, _under_a_file])
def test_something_at_the_record_path_that_is_no_record_holds_the_type(kit, plant) -> None:
    """Only a missing path is no record: a directory, a dangling link or a pipe where the
    installed record goes, or a file where the app's folder goes, is there but cannot be read
    as one, so it holds the type."""
    from personalclaw.apps import manager as apps_manager

    _install(kit)
    registry_module.get_provider_registry().disable(APP, "talk")
    records = [p for p in kit.rglob("installed.json") if APP in p.parts]
    assert records
    for path in records:
        path.unlink()
        plant(path)
    assert apps_manager._read_installed(APP) is None, "it cannot be read"
    with pytest.raises(ProviderResolutionError):
        get_default_registry().build(INSTANCE)
