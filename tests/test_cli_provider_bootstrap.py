"""A standalone (non-gateway) process must bootstrap app-contributed providers.

The gap this closes: the gateway imports every enabled provider app's module at boot
(``providers.loader.load_all_extensions``), which is what runs the app's module-level
``register_type`` / ``register_scanner`` / ``register_catalog`` and makes its provider
resolvable. A CLI command (``personalclaw retrieval-eval`` and the rest of the eval
family) runs in its OWN process that never did that, so its provider registry was empty
— an app-provided embedding provider (Bedrock) was invisible and the retrieval bench built
its knowledge retriever with no embedder at all, so the vector arm could not run even
though the user had bound an embedding model.

These tests assert the reusable registration path (:func:`register_extension_providers`)
imports an enabled installed provider app's module in this process, skips a disabled
one, that the CLI wrapper (:func:`bootstrap_cli_providers`) runs it plus the config sync
the gateway runs, and that the gateway's own ``load_all_extensions`` walks the same apps
through the full load (``app_runtime.start_installed``) AND keeps starting the watchdogs.

Home isolation: ``conftest``'s autouse fixture re-points ``config_dir`` (and thus
``apps_dir``) under a tmp home, so the fake app is written + discovered there.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from personalclaw.apps.manager import apps_dir
from personalclaw.apps.native_contract import namespaced_module_name
from personalclaw.providers import loader
from personalclaw.providers.registry import get_provider_registry, reset_provider_registry

pytestmark = pytest.mark.quick


_APP = "bootstrap-probe-app"

# A second probe app whose provider.py registers a REAL embedding scanner on import —
# the exact seam bedrock-models uses. Its provider is named + typed so an active
# ``embedding`` binding resolves to it end to end (registry → get_active_embed_fn →
# get_knowledge_embedder → the retrieval bench's vector arm).
_EMBED_APP = "bootstrap-embed-probe"
_EMBED_PROVIDER = "bootstrap-embed-app"
_EMBED_TYPE = "bootstrap-embed"
_EMBED_MODEL = "bootstrap-embed-model"
_EMBED_VECTOR = [0.11, 0.22, 0.33, 0.44]


def _install_provider_app(*, enabled: bool, receipt: Path) -> None:
    """Write an installed model-provider app whose ``provider.py`` records the fact
    that it was imported by touching ``receipt`` at module load — exactly the seam a
    real app (bedrock-models) uses to register its scanners on import."""
    app_root = apps_dir() / _APP
    app_root.mkdir(parents=True, exist_ok=True)
    (app_root / "app.json").write_text(
        json.dumps(
            {
                "name": _APP,
                "version": "1.0.0",
                "displayName": "Bootstrap Probe",
                "description": "test-only provider app",
                "provider": {
                    "type": "model",
                    "providerType": "bootstrap-probe",
                    "implementation": "provider:create_provider",
                    "capabilities": ["embedding"],
                },
            }
        ),
        encoding="utf-8",
    )
    (app_root / "installed.json").write_text(
        json.dumps(
            {
                "name": _APP,
                "version": "1.0.0",
                "enabled": enabled,
                "origin": "local",
                "lifecycle": "gateway",
                "resources": "gateway",
            }
        ),
        encoding="utf-8",
    )
    (app_root / "provider.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(receipt)!r}).write_text('imported', encoding='utf-8')\n\n\n"
        "def create_provider(config=None):\n"
        "    return object()\n",
        encoding="utf-8",
    )


@pytest.fixture()
def _only_the_probe_app(monkeypatch):
    """Neutralise the native-app seeding so the registration pass processes ONLY the fake
    installed app under test — fast + hermetic. Restores the process-global provider
    registry and drops the fake module afterwards."""
    monkeypatch.setattr("personalclaw.apps.app_manager.seed_builtin_apps", lambda: [])
    try:
        yield
    finally:
        get_provider_registry().deregister(_APP)
        reset_provider_registry()
        sys.modules.pop(namespaced_module_name(_APP, "provider"), None)


def test_register_extension_providers_imports_an_enabled_installed_app(
    tmp_path, _only_the_probe_app
):
    receipt = tmp_path / "imported.flag"
    _install_provider_app(enabled=True, receipt=receipt)

    # A standalone process that has NOT bootstrapped has not imported the app.
    assert not receipt.exists()

    loader.register_extension_providers()

    assert receipt.read_text(encoding="utf-8") == "imported", (
        "an enabled installed provider app's module must be imported by the CLI "
        "registration path (this is what registers an app's provider/scanner)"
    )
    assert get_provider_registry().get(_APP) is not None


def test_register_extension_providers_skips_a_disabled_installed_app(tmp_path, _only_the_probe_app):
    receipt = tmp_path / "imported.flag"
    _install_provider_app(enabled=False, receipt=receipt)

    loader.register_extension_providers()

    assert not receipt.exists(), "a DISABLED app's module must not be imported"


def test_bootstrap_cli_providers_registers_then_syncs_config(monkeypatch):
    """The CLI wrapper mirrors the gateway's provider-init order: register the
    extension providers, migrate legacy bindings, then replay config.json entries into
    the LLM registry — so config-defined providers resolve in the CLI process too."""
    order: list[str] = []
    monkeypatch.setattr(loader, "register_extension_providers", lambda: order.append("register"))
    monkeypatch.setattr(
        "personalclaw.providers.use_cases.migrate_legacy_bindings",
        lambda: order.append("migrate") or True,
    )
    monkeypatch.setattr(
        "personalclaw.llm.registry.sync_entries_from_config",
        lambda: order.append("sync") or 0,
    )

    loader.bootstrap_cli_providers()

    assert order == ["register", "migrate", "sync"]


def test_load_all_extensions_loads_through_the_one_path_and_keeps_the_gateway_tail(monkeypatch):
    """Neither half may be lost: ``load_all_extensions`` walks the installed apps through the
    FULL load — the gateway's (``gateway=True``: each app's servers and processes too, which a
    plain CLI bootstrap deliberately does not start) — AND still starts the watchdogs."""
    calls: list[str] = []
    monkeypatch.setattr(
        "personalclaw.apps.app_manager.recover_interrupted_updates",
        lambda: calls.append("recover") or [],
    )
    monkeypatch.setattr("personalclaw.apps.app_manager.seed_builtin_apps", lambda: [])
    monkeypatch.setattr(
        "personalclaw.apps.app_runtime.start_installed",
        lambda *, gateway=True: calls.append(f"start_installed(gateway={gateway})") or [],
    )
    monkeypatch.setattr(
        "personalclaw.apps.backend_runtime.start_backend_watchdog",
        lambda: calls.append("backend_watchdog"),
    )
    monkeypatch.setattr(
        "personalclaw.apps.worker_runtime.start_worker_watchdog",
        lambda: calls.append("worker_watchdog"),
    )
    monkeypatch.setattr(
        "personalclaw.local_models.sidecar.start_sidecar_watchdog",
        lambda: calls.append("sidecar_watchdog"),
    )
    # The tail also launches a package repair on a thread of its own. Left real, it ran on after
    # this test, against whichever test's home was current by then.
    monkeypatch.setattr("personalclaw.apps.app_manager.repair_app_packages", lambda: [])

    loader.load_all_extensions()

    assert calls[:2] == ["recover", "start_installed(gateway=True)"], calls
    for expected in ("backend_watchdog", "worker_watchdog", "sidecar_watchdog"):
        assert expected in calls, f"the gateway tail lost its {expected!r} launch"


def test_register_extension_providers_starts_no_app_process(monkeypatch):
    """The CLI walk is the same walk at the in-process depth: ``gateway=False``."""
    seen: list[bool] = []
    monkeypatch.setattr("personalclaw.apps.app_manager.seed_builtin_apps", lambda: [])
    monkeypatch.setattr(
        "personalclaw.apps.app_runtime.start_installed",
        lambda *, gateway=True: seen.append(gateway) or [],
    )

    loader.register_extension_providers()

    assert seen == [False]


# ── The end-to-end target of #2912 ───────────────────────────────────────────────────
#
# The tests above prove the app MODULE is imported + its provider lands in the provider
# registry. That is necessary but not the thing the issue is about: an app-registered
# EMBEDDER must resolve through the SAME path production uses
# (``get_active_embed_fn`` → ``get_knowledge_embedder``), so the retrieval bench's vector
# arm — dead in a bare CLI process whose registry is empty — actually RUNS. The test below
# binds a real embedding provider contributed by an installed app (the bedrock-models
# shape: a scanner registered at module import that adapts a config.json entry) and drives
# the resolution end to end, before and after the CLI bootstrap.


def _install_embedding_provider_app(*, enabled: bool) -> None:
    """Write an installed model-provider app whose ``provider.py`` registers an EMBEDDING
    media-scanner at import — exactly the seam bedrock-models uses. The scanner adapts the
    app's own config.json entry (``type == _EMBED_TYPE``) into an :class:`EmbeddingProvider`
    named ``_EMBED_PROVIDER`` that embeds to a fixed vector (no network)."""
    app_root = apps_dir() / _EMBED_APP
    app_root.mkdir(parents=True, exist_ok=True)
    (app_root / "app.json").write_text(
        json.dumps(
            {
                "name": _EMBED_APP,
                "version": "1.0.0",
                "displayName": "Embedding Probe",
                "description": "test-only embedding-provider app",
                "provider": {
                    "type": "model",
                    "providerType": _EMBED_TYPE,
                    "implementation": "provider:create_provider",
                    "capabilities": ["embedding"],
                },
            }
        ),
        encoding="utf-8",
    )
    (app_root / "installed.json").write_text(
        json.dumps(
            {
                "name": _EMBED_APP,
                "version": "1.0.0",
                "enabled": enabled,
                "origin": "local",
                "lifecycle": "gateway",
                "resources": "gateway",
            }
        ),
        encoding="utf-8",
    )
    (app_root / "provider.py").write_text(
        "from personalclaw.embedding_providers.base import EmbeddingProvider\n"
        "from personalclaw.providers.media_scanners import register_scanner\n\n"
        f"_VECTOR = {_EMBED_VECTOR!r}\n\n\n"
        "class _Es3EmbeddingProvider(EmbeddingProvider):\n"
        "    @property\n"
        "    def name(self):\n"
        f"        return {_EMBED_PROVIDER!r}\n\n"
        "    @property\n"
        "    def display_name(self):\n"
        '        return "Embedding Probe"\n\n'
        "    async def is_available(self):\n"
        "        return True\n\n"
        '    async def embed(self, text, model=""):\n'
        "        return list(_VECTOR)\n\n"
        '    async def embed_batch(self, texts, model=""):\n'
        "        return [list(_VECTOR) for _ in texts]\n\n\n"
        "def _scan_embedding(entries):\n"
        f"    return [_Es3EmbeddingProvider() for e in entries if e.get('type') == {_EMBED_TYPE!r}]\n\n\n"  # noqa: E501
        f"register_scanner('embedding', _scan_embedding)\n\n\n"
        "def create_provider(config=None):\n"
        "    return _Es3EmbeddingProvider()\n",
        encoding="utf-8",
    )


def _bind_embedding_selection() -> None:
    """Make ``_EMBED_PROVIDER`` the active ``embedding`` model, and give it a config.json
    provider entry so (a) the scanner has an entry to adapt and (b) the active ref survives
    ``load_active_models``'s removed-provider pruning."""
    import json as _json

    from personalclaw.config.loader import config_path
    from personalclaw.providers.use_cases import save_active_models

    cfg_path = config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = _json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {}
    providers = cfg.get("providers")
    if not isinstance(providers, list):
        providers = []
    providers = [p for p in providers if p.get("name") != _EMBED_PROVIDER]
    providers.append({"name": _EMBED_PROVIDER, "type": _EMBED_TYPE, "options": {}})
    cfg["providers"] = providers
    cfg_path.write_text(_json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    save_active_models({"embedding": [f"{_EMBED_PROVIDER}:{_EMBED_MODEL}"]})


@pytest.fixture()
def _embedding_app_env(monkeypatch):
    """Isolate the process-global state the embedding-resolution path touches so this test
    is hermetic and leaks nothing: neutralise native-app seeding, snapshot/restore the
    media-scanner registry and the process-wide knowledge embedder cache, and drop the
    directly-registered embedding provider + the fake module + the extension registration
    afterwards."""
    import personalclaw.knowledge as _knowledge
    from personalclaw.embedding_providers import registry as _emb_registry
    from personalclaw.providers import media_scanners as _scanners

    monkeypatch.setattr("personalclaw.apps.app_manager.seed_builtin_apps", lambda: [])

    scanners_before = {cap: list(fns) for cap, fns in _scanners._scanners.items()}
    # The knowledge embedder is cached process-wide keyed on the ACTIVE selection, not on
    # provider registration — so a prior resolution under this binding must not mask the
    # rebind. Reset it so this test starts from a cold cache (production is cold too: the
    # CLI bootstraps providers BEFORE it ever resolves an embedder).
    monkeypatch.setattr(_knowledge, "_embedder", None, raising=False)
    monkeypatch.setattr(_knowledge, "_embedder_basis", False, raising=False)
    try:
        yield
    finally:
        _emb_registry.unregister_provider(_EMBED_PROVIDER)
        _scanners._scanners.clear()
        _scanners._scanners.update(scanners_before)
        get_provider_registry().deregister(_EMBED_APP)
        reset_provider_registry()
        sys.modules.pop(namespaced_module_name(_EMBED_APP, "provider"), None)


def test_bootstrap_makes_app_embedder_resolvable_and_revives_the_vector_arm(
    _embedding_app_env, monkeypatch
):
    """#2912: a standalone process resolves an app-contributed embedder only AFTER the CLI
    bootstrap, and the retrieval bench binds THAT embedder into its knowledge retriever."""
    from personalclaw.embedding_providers import registry as emb_registry
    from personalclaw.evals import retrieval_bench
    from personalclaw.knowledge import get_knowledge_embedder
    from personalclaw.knowledge import retrieval as knowledge_retrieval
    from personalclaw.knowledge.store import KnowledgeStore

    _install_embedding_provider_app(enabled=True)
    _bind_embedding_selection()

    # BEFORE bootstrap: the app module was never imported, so its scanner is unregistered,
    # the embedding registry cannot see the provider, and the active binding resolves to
    # nothing — the empty-registry state #2912 describes.
    assert emb_registry.get_provider(_EMBED_PROVIDER) is None
    assert (
        emb_registry.get_active_embed_fn() is None
    ), "an app-contributed embedder must NOT resolve before the CLI registers app providers"

    # The CLI does exactly this for the eval command family before resolving any provider.
    loader.bootstrap_cli_providers()

    # AFTER bootstrap: the app's scanner is registered, so the bound embedder resolves
    # through the SAME path production uses, and actually embeds.
    assert emb_registry.get_provider(_EMBED_PROVIDER) is not None
    embed_fn = emb_registry.get_active_embed_fn()
    assert embed_fn is not None, "the app embedder must resolve after bootstrap"
    assert embed_fn("hello") == _EMBED_VECTOR

    unified = get_knowledge_embedder()
    assert unified is not None and unified.is_available()
    assert unified.embed("hello") == _EMBED_VECTOR

    # The retrieval bench binds the SAME embedder into the retriever it will search with —
    # no longer the embedder-less dead arm of a bare CLI process. Asserted by CALLING what
    # was bound, not merely by its presence: `arm_executors` deliberately no longer answers
    # from a component, because a bound-but-failing embedder is present and retrieves
    # nothing, so only a run's own output can say the arm ran.
    bound: dict[str, object] = {}
    real_init = knowledge_retrieval.HybridRetriever.__init__

    def _capture_embedder(self, *args, **kwargs):
        bound["embedder"] = kwargs.get("embedder")
        real_init(self, *args, **kwargs)

    monkeypatch.setattr(knowledge_retrieval.HybridRetriever, "__init__", _capture_embedder)
    store = KnowledgeStore(retrieval_bench.knowledge_db_path())
    try:
        retrieval_bench.knowledge_retriever(store)
        embedder = bound.get("embedder")
        assert embedder is not None, "the bench built a retriever with no embedder"
        assert embedder("hello") == _EMBED_VECTOR, "the bench bound an embedder that cannot embed"
    finally:
        store.close()
