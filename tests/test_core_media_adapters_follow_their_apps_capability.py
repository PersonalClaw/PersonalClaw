"""The speech and image adapters core builds for an account follow its app's capability (#3843).

Core builds an OpenAI-compatible transcription, speech and image adapter for every configured
account of an OpenAI-family type (``use_cases.openai_family_providers``), and read every such
account's stored key to do it, whatever the app that provides the type had switched on. An
account's adapters for a kind are built only while its type's app capability serving that kind
runs (the model capabilities of that provider type, those declaring the kind when any do), and
an account so held is left out before its key is read: a capability that is off reads no
secret. An account of a type no app provides is built as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_an_apps_media_scanner_follows_its_capability import _Models
from test_each_capability_has_its_own_switch import _gateway

from personalclaw import app_code
from personalclaw.apps import app_manager, manager
from personalclaw.image_gen import registry as images
from personalclaw.providers import media_scanners
from personalclaw.providers import registry as registry_module
from personalclaw.providers import use_cases
from personalclaw.stt import registry as speech
from personalclaw.tts import registry as voices

pytestmark = [pytest.mark.security, pytest.mark.quick]

APP = "kit-family"
ACCOUNT = "my-kit"
CORE_ACCOUNT = "my-endpoint"

_PROVIDER_PY = """
from personalclaw.sdk.model import Capability, ProviderCapability, get_default_registry


def _factory(*, entry, session_key=None, **kwargs):
    return object()


get_default_registry().register_type(
    ProviderCapability(
        type="kit-family",
        capabilities=frozenset({Capability.CHAT}),
        supports_streaming=False,
        supports_tools=False,
        supports_embeddings=False,
        supports_vision=False,
        max_context_tokens=0,
    ),
    _factory,
)


def create(config):
    return None
"""


def _model(id_: str, label: str, kinds: list[str]) -> dict[str, Any]:
    return {
        "type": "model",
        "implementation": "provider:create",
        "id": id_,
        "label": label,
        "providerType": APP,
        "capabilities": kinds,
    }


CAPABILITIES = [
    _model("talk", "Talk with the model", ["chat"]),
    _model("voice", "Listen and speak", ["stt", "tts"]),
    _model("pictures", "Make pictures", ["image_gen"]),
]


@pytest.fixture
def kit(tmp_path, monkeypatch) -> Path:
    import personalclaw.config.loader as loader

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(manager, "config_dir", lambda: tmp_path)
    (tmp_path / "config.json").write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "name": ACCOUNT,
                        "type": APP,
                        "options": {"endpoint": "https://kit.example/v1", "api_key": "kit-key"},
                    },
                    {
                        "name": CORE_ACCOUNT,
                        "type": "openai_compatible",
                        "options": {"endpoint": "https://own.example/v1", "api_key": "own-key"},
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(loader, "config_path", lambda: tmp_path / "config.json")
    monkeypatch.setattr(use_cases, "OPENAI_FAMILY_TYPES", (*use_cases.OPENAI_FAMILY_TYPES, APP))
    reg = registry_module.ProviderRegistry()
    reg.register_type_handler("model", _Models())  # type: ignore[arg-type]
    monkeypatch.setattr(registry_module, "_registry", reg)
    monkeypatch.setattr(media_scanners, "_scanners", {})
    for module in (speech, voices):
        monkeypatch.setattr(module, "_providers", {})
        monkeypatch.setattr(module, "_remote_names", set())
        monkeypatch.setattr(module, "_scanned_names", set())
    monkeypatch.setattr(images, "_providers", {})
    monkeypatch.setattr(images, "_scanner_names", set())
    monkeypatch.setattr(images, "_auto_registered", False)
    monkeypatch.setattr(images, "_family_names", set(), raising=False)
    monkeypatch.setattr(images, "_family_seen", -1, raising=False)
    yield tmp_path
    app_code.release(APP)


def _install(root: Path) -> None:
    d = root / "bundle" / APP
    d.mkdir(parents=True)
    manifest = {
        "name": APP,
        "version": "1.0.0",
        "displayName": "Kit Family",
        "description": "A demo OpenAI-compatible model app with chat, voice and pictures.",
        "providers": CAPABILITIES,
    }
    (d / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    (d / "provider.py").write_text(_PROVIDER_PY, encoding="utf-8")
    res = app_manager.install(d, confirm=True)
    assert res.ok, res.error


def test_core_speech_adapters_leave_with_the_apps_voice_capability(kit) -> None:
    _install(kit)
    assert speech.provider_named(ACCOUNT) is not None
    assert voices.provider_named(ACCOUNT) is not None
    registry_module.get_provider_registry().disable(APP, "voice")
    assert speech.provider_named(ACCOUNT) is None, "voice is off: no transcription for its account"
    assert voices.provider_named(ACCOUNT) is None
    assert speech.provider_named(CORE_ACCOUNT) is not None, "a type no app provides is built"
    registry_module.get_provider_registry().enable(APP, "voice")
    assert speech.provider_named(ACCOUNT) is not None
    assert voices.provider_named(ACCOUNT) is not None


@pytest.mark.asyncio
async def test_core_image_adapter_follows_the_pictures_capability(kit) -> None:
    _install(kit)
    assert images.provider_named(ACCOUNT) is not None
    async with TestClient(TestServer(_gateway())) as client:
        resp = await client.post(f"/api/apps/{APP}/capabilities/pictures/off")
        assert resp.status == 200, await resp.text()
        assert images.provider_named(ACCOUNT) is None
        assert speech.provider_named(ACCOUNT) is not None, "voice still runs"
        resp = await client.post(f"/api/apps/{APP}/capabilities/pictures/on")
        assert resp.status == 200, await resp.text()
        assert images.provider_named(ACCOUNT) is not None


def test_a_torn_down_pictures_capability_drops_the_image_adapter_already_built(kit) -> None:
    """The image registry builds its family adapters once; a capability state change is what
    makes it build them again, so one built before the teardown does not stay."""
    _install(kit)
    assert images.provider_named(ACCOUNT) is not None
    registry_module.get_provider_registry().disable(APP, "pictures")
    assert images.provider_named(ACCOUNT) is None
    registry_module.get_provider_registry().enable(APP, "pictures")
    assert images.provider_named(ACCOUNT) is not None


def test_a_held_accounts_key_is_never_read(kit, monkeypatch) -> None:
    from personalclaw.config import secret_refs

    _install(kit)
    read: list[str] = []
    real = secret_refs.resolve_provider_records

    def counting(records: Any) -> list[dict[str, Any]]:
        read.extend(str(r.get("name", "")) for r in records if isinstance(r, dict))
        return real(records)

    monkeypatch.setattr(secret_refs, "resolve_provider_records", counting)
    registry_module.get_provider_registry().disable(APP, "voice")
    names = {p["name"] for p in use_cases.openai_family_providers(kind="stt")}
    assert ACCOUNT not in names and CORE_ACCOUNT in names
    assert ACCOUNT not in read, "an account its app's capability holds has its key left unread"
    read.clear()
    registry_module.get_provider_registry().enable(APP, "voice")
    assert ACCOUNT in {p["name"] for p in use_cases.openai_family_providers(kind="stt")}
    assert ACCOUNT in read


def test_asked_with_no_kind_every_account_is_listed(kit) -> None:
    """A caller that wants every account's name (the image registry's refresh drops them all)
    asks with no kind and holds none back."""
    _install(kit)
    registry_module.get_provider_registry().disable(APP)
    assert {p["name"] for p in use_cases.openai_family_providers()} == {ACCOUNT, CORE_ACCOUNT}
