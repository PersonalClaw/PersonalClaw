"""Extension Registry — unified facade over per-type provider registries.

Maps extension names to their provider instances and bridges the app system
(enable/disable) with the domain-specific registries (embedding, STT, task, etc.).

The registry does NOT own provider instances; it delegates to the appropriate
per-type registry for actual provider storage and lookup.  This means existing
code paths (e.g. ``embedding_providers.registry.get_active_embed_fn()``) continue
to work unchanged.
"""

import logging
from collections import Counter
from dataclasses import dataclass
from typing import Any

from personalclaw import app_code
from personalclaw.apps.capability_ids import derived_capability_id
from personalclaw.apps.manifest import AppManifest, ProviderConfig

logger = logging.getLogger(__name__)


@dataclass
class RegisteredProvider:
    """Runtime state for ONE capability an app contributes: one provider of its manifest.

    Each is its own record, kept under its key ``<app>/<capability>`` (#3841), so one capability
    is listed, enabled, disabled and rebuilt without the others, and an app may contribute two
    providers of one type. All of an app's records share its ``name`` and ``manifest``; they
    differ in ``capability`` and ``provider_config``."""

    name: str
    manifest: AppManifest
    provider_config: ProviderConfig
    provider_instance: Any = None
    enabled: bool = False
    error: str = ""
    #: The capability's id within the app: declared, or derived from its type
    #: (:meth:`AppManifest.capability_ids`).
    capability: str = ""
    #: The name a flat per-type registry keeps the instance under when the instance names none:
    #: the app's, as it always was, unless the app declares this type more than once, then the
    #: record's key. So a name a setting or an automation already uses stays as it was.
    registry_name: str = ""
    #: Whether its last enable was held because an account field it requires is empty (#3842):
    #: ``error`` then says which, and its status reads ``needs_setup``, not ``failed``.
    needs_setup: bool = False
    #: Why this capability, switched on, is not built: a capability it ``needs`` is not running
    #: (#3843). Built once its needs run; ``""`` while it runs or is off.
    blocked: str = ""

    def __post_init__(self) -> None:
        if not self.capability:
            self.capability = self.provider_config.id or derived_capability_id(
                self.provider_config.type
            )
        if not self.registry_name:
            self.registry_name = self.name

    @property
    def key(self) -> str:
        """``<app>/<capability>``: what the registry keeps this record under."""
        return f"{self.name}/{self.capability}"


#: Types whose records keep the app's name however many the app declares. A trigger source's name
#: is the namespace of its events, ``app:<app>:<event>``, which automations match; a model's is the
#: provider half of every ``provider:model`` binding and the local-model registry's key.
_NAMED_BY_THE_APP = frozenset({"model", "trigger_source"})


def _flat_name(ext: Any) -> str:
    """The name a flat per-type registry keeps *ext*'s instance under when the instance names
    none: its record's ``registry_name``. A first-party app's own tests drive a handler with a
    stand-in record that carries only ``name``, or with ``None``; those keep their name, or none.
    """
    if ext is None:
        return ""
    return getattr(ext, "registry_name", "") or getattr(ext, "name", "")


class ProviderRegistry:
    """Central registry tracking every capability that apps contribute.

    Lifecycle:
    1. ``register()`` — Records each of an app's capabilities (called during startup scan)
    2. ``enable()`` — Loads a capability's implementation and registers it with its per-type
       registry: one capability, or every capability of the app
    3. ``disable()`` — Deregisters from the per-type registry and drops the instance
    """

    def __init__(self) -> None:
        # Keyed by ``<app>/<capability>``, in registration order (an app's capabilities together).
        self._extensions: dict[str, RegisteredProvider] = {}
        self._type_handlers: dict[str, "_TypeHandler"] = {}

    def register_type_handler(self, provider_type: str, handler: "_TypeHandler") -> None:
        self._type_handlers[provider_type] = handler

    def register(self, manifest: AppManifest, *, enabled: bool = False) -> None:
        """Record one capability per provider *manifest* declares, replacing what the app had.

        A manifest whose capabilities cannot be told apart (two providers of one type with no
        ids) registers none, and says why in the log: an update to one leaves none of the app's
        earlier records behind."""
        provider_configs = manifest.all_providers()
        if not provider_configs:
            return
        try:
            ids = manifest.capability_ids()
        except ValueError as exc:
            logger.warning("app %s registers no providers: %s", manifest.name, exc)
            self._put(manifest.name, [])
            return
        per_type = Counter(cfg.type for cfg in provider_configs)
        records = [
            RegisteredProvider(
                name=manifest.name,
                manifest=manifest,
                provider_config=cfg,
                enabled=False,
                capability=cid,
                registry_name=(
                    f"{manifest.name}/{cid}"
                    if per_type[cfg.type] > 1 and cfg.type not in _NAMED_BY_THE_APP
                    else manifest.name
                ),
            )
            for cfg, cid in zip(provider_configs, ids)
        ]
        self._put(manifest.name, records)
        if enabled:
            self.enable(manifest.name)

    def _put(self, app: str, records: list[RegisteredProvider]) -> None:
        """Replace *app*'s records with *records*, where its records were (or at the end)."""
        out: dict[str, RegisteredProvider] = {}
        placed = False
        for key, rec in self._extensions.items():
            if rec.name == app:
                if not placed:
                    out.update((r.key, r) for r in records)
                    placed = True
                continue
            out[key] = rec
        if not placed:
            out.update((r.key, r) for r in records)
        self._extensions = out

    def _selected(self, app: str, capability: str | None) -> list[RegisteredProvider]:
        if capability is None:
            return self.list_for_app(app)
        rec = self._extensions.get(f"{app}/{capability}")
        return [rec] if rec is not None else []

    def _enable_one(self, ext: RegisteredProvider) -> bool:
        """Enable a single capability's record."""
        if ext.enabled:
            return True
        if _measured_unavailable(ext):
            # The board measured it unable to run here: it is not built, so nothing of it can be
            # called, and it reads `unavailable` with its repair until the board says otherwise
            # (`availability_follow` builds it then).
            ext.error, ext.blocked, ext.needs_setup = "", "", False
            logger.info("Not enabling %s: measured unavailable on this machine", ext.key)
            return False
        ext.needs_setup = False
        ext.blocked = self._unmet_need(ext)
        if ext.enabled:
            # Its need was a connection that started just now, and building what waited for it
            # built this one too (``_start_waiting``): built once, not over itself.
            return True
        if ext.blocked:
            ext.error = ""
            logger.info("Not enabling %s: %s", ext.key, ext.blocked)
            return False
        handler = self._type_handlers.get(ext.provider_config.type)
        if not handler:
            ext.error = f"No type handler for provider type: {ext.provider_config.type}"
            logger.warning(ext.error)
            return False
        missing = _needs_setup(ext)
        if missing:
            ext.needs_setup = True
            ext.error = missing
            logger.info("Not enabling %s: %s", ext.key, missing)
            return False
        try:
            # Cleared before the attempt, not after it: a handler that registers some of an
            # app's providers and has others refused reports those in `error` as it goes.
            ext.error = ""
            # What the app's code registers while its factory runs is this capability's, and
            # leaves with it (``app_code.release_capability``): an agent runtime's entry, say.
            with app_code.building(ext.name, ext.capability or ""):
                instance = handler.create(ext)
                if instance is not None:
                    handler.register(ext, instance)
            ext.provider_instance = instance
            ext.enabled = True
            _changed()
            logger.info("Enabled extension %s (type=%s)", ext.key, ext.provider_config.type)
            self._start_waiting(ext)
            return True
        except Exception as exc:
            ext.error = str(exc)
            _changed()
            # A capability that failed part way does not half run: what it registered goes.
            app_code.release_capability(ext.name, ext.capability or "")
            logger.exception("Failed to enable extension %s", ext.key)
            return False

    def enable(self, name: str, capability: str | None = None) -> bool:
        """Enable one capability of app *name*, or every one when *capability* is ``None``."""
        records = self._selected(name, capability)
        if not records:
            logger.warning("Cannot enable unknown extension: %s", name)
            return False
        # Attempt ALL (one failing must not skip the rest); success = all enabled. Materialize
        # before reducing so short-circuit can't drop an enable.
        results = [self._enable_one(rec) for rec in records]
        return all(results)

    def _unmet_need(self, ext: RegisteredProvider) -> str:
        """Why *ext* cannot be built yet: the first capability it ``needs`` that is not running,
        or ``""``."""
        for need in ext.provider_config.needs:
            rec = self._extensions.get(f"{ext.name}/{need}")
            if rec is not None and not rec.enabled and _runs_on_demand(rec):
                self._enable_one(rec)  # an account's connection starts for the first that needs it
            if rec is None or not rec.enabled:
                return _needs_sentence(rec, need)
        return ""

    def _block_dependents(self, ext: RegisteredProvider) -> None:
        """Tear down the running capabilities of *ext*'s app that need it, and block them until
        it runs again: whatever takes *ext* down (a teardown, or a tool provider refused after it
        registered) takes them down first (#3843)."""
        for rec in self.list_for_app(ext.name):
            if rec.enabled and ext.capability and ext.capability in rec.provider_config.needs:
                self._disable_one(rec)
                rec.blocked = _needs_sentence(ext, ext.capability)

    def withdrawn(self, ext: RegisteredProvider) -> None:
        """*ext* stopped running without a teardown (its tool provider was refused after it
        registered): what needs it goes down and is blocked, a connection nothing else needs
        stops, and the state counts as changed."""
        self._block_dependents(ext)
        _changed()
        self._stop_unneeded(ext)

    def _stop_unneeded(self, ext: RegisteredProvider) -> None:
        """Stop each connection *ext* needed that nothing running of its app needs any more: the
        last one out stops it (#3843)."""
        for need in ext.provider_config.needs:
            rec = self._extensions.get(f"{ext.name}/{need}")
            if rec is None or not rec.enabled or not _runs_on_demand(rec):
                continue
            if not any(
                other.enabled and need in other.provider_config.needs
                for other in self.list_for_app(ext.name)
            ):
                self._disable_one(rec)

    def _start_waiting(self, ext: RegisteredProvider) -> None:
        """Build the capabilities of *ext*'s app that were blocked waiting for it."""
        for rec in self.list_for_app(ext.name):
            if rec.blocked and ext.capability in rec.provider_config.needs:
                self._enable_one(rec)

    def _disable_one(self, ext: RegisteredProvider) -> None:
        """Tear down a single capability's live instance, after the capabilities of its app that
        need it, which are then blocked until it runs again."""
        if not ext.enabled:
            return
        self._block_dependents(ext)
        handler = self._type_handlers.get(ext.provider_config.type)
        if handler and ext.provider_instance:
            try:
                handler.deregister(ext, ext.provider_instance)
            except Exception:
                logger.exception("Error deregistering extension %s", ext.key)
        # Off means deregistered, a factory that built no instance included (#3843).
        app_code.release_capability(ext.name, ext.capability or "")
        ext.provider_instance = None
        ext.enabled = False
        _changed()
        self._stop_unneeded(ext)
        logger.info("Disabled extension %s (type=%s)", ext.key, ext.provider_config.type)

    def disable(self, name: str, capability: str | None = None) -> bool:
        """Disable one capability of app *name*, or every one when *capability* is ``None``. A
        capability disabled is off, not blocked: it is not built when its needs come back."""
        for rec in self._selected(name, capability):
            self._disable_one(rec)
            rec.blocked = ""
        return True

    def rebuild(self, name: str, capability: str | None = None) -> None:
        """Re-create an enabled app's live provider instances from its CURRENT settings: one
        capability, or every one when *capability* is ``None``.

        An instance is built from its settings once, at enable, and cached here, so a saved
        setting (a new API key, a new bot token) reaches nothing until the instance is rebuilt.
        What an instance runs follows it: a channel's receiver moves to the rebuilt transport
        because the transport registry's change reconciles the receivers
        (``channel_transports.reconcile_inbound``). A disabled or unknown app has nothing live
        to rebuild, and neither has a capability switched off: only the ones running are rebuilt.
        """
        # All off before any comes back, as it always was: an app's capability may find another
        # of its own at create (a trigger source finding the app's transport).
        running = [rec for rec in self._selected(name, capability) if rec.enabled]
        for rec in running:
            self._disable_one(rec)
        for rec in running:
            self._enable_one(rec)

    def deregister(self, name: str) -> bool:
        """Disable AND forget every capability of an app (for uninstall).

        ``disable`` only tears down the live instances but keeps the registration
        so it can be re-enabled; an uninstalled app must vanish from the registry
        completely, else it lingers as a disabled ghost in the providers list
        until the next gateway restart. Returns True if it was present."""
        records = self.list_for_app(name)
        if not records:
            return False
        self.disable(name)
        for rec in records:
            del self._extensions[rec.key]
        logger.info("Deregistered extension %s", name)
        return True

    def get(self, name: str, capability: str | None = None) -> RegisteredProvider | None:
        """One capability's record of app *name*; with no *capability*, the app's first."""
        records = self._selected(name, capability)
        return records[0] if records else None

    def list_for_app(self, name: str) -> list[RegisteredProvider]:
        """Every capability app *name* contributes, in its manifest's order."""
        return [rec for rec in self._extensions.values() if rec.name == name]

    def list_extensions(self) -> list[RegisteredProvider]:
        """Every registered capability, one entry each."""
        return list(self._extensions.values())

    def list_by_type(self, provider_type: str) -> list[RegisteredProvider]:
        return [ext for ext in self.list_extensions() if ext.provider_config.type == provider_type]


#: How many times a capability was built, failed to build, or was torn down, in this process:
#: what a reader that keeps what it built from a capability's registrations reads to know which
#: of them act may have changed (``media_scanners.generation``). Module-wide, so a registry a
#: test swaps in never sets it back.
_state_changes = 0


def state_changes() -> int:
    """How many times any capability's state changed (:data:`_state_changes`)."""
    return _state_changes


def _changed() -> None:
    global _state_changes  # noqa: PLW0603 — one counter for the process
    _state_changes += 1


def _measured_unavailable(rec: RegisteredProvider) -> bool:
    """Whether the availability board's last answer for *rec* is that it cannot run here. Read as
    measured: this schedules no check."""
    from personalclaw.providers.availability import UNAVAILABLE, get_availability_board

    answer = get_availability_board().peek(rec.name, rec.provider_config.implementation)
    return answer is not None and answer.state == UNAVAILABLE


def _runs_on_demand(rec: RegisteredProvider) -> bool:
    """Whether *rec* has no switch and runs for what needs it (an account's connection)."""
    from personalclaw.apps.provider_config import NO_SWITCH_TYPES

    return rec.provider_config.type in NO_SWITCH_TYPES


def _needs_sentence(need: RegisteredProvider | None, capability: str) -> str:
    """What a capability blocked on *need* (its record, or ``None`` when its app has none) says."""
    label = (need.provider_config.label if need is not None else "") or capability
    return f"It needs {label}, which is not running."


def _needs_setup(ext: RegisteredProvider) -> str:
    """Why *ext* is not built yet, or ``""``: an account field its capability requires
    (``requiresAccountFields``) is empty, and it says which. The app's other capabilities are
    built as before (#3842)."""
    from personalclaw.apps.account_settings import missing_account_fields, needs_setup_sentence

    if not ext.capability or not ext.provider_config.requiresAccountFields:
        return ""
    try:
        missing = missing_account_fields(ext.name, ext.capability, manifest=ext.manifest)
    except (OSError, ValueError):
        logger.warning("Could not read %s's account settings", ext.key, exc_info=True)
        return ""
    return needs_setup_sentence(ext.manifest, missing) if missing else ""


def _settings_of(ext: Any) -> dict[str, Any]:
    """What a capability's factory is built from: the app's account settings merged with that
    capability's own (#3842). A stand-in record with no capability reads the app's whole settings,
    as every record did before settings had two parts."""
    from personalclaw.providers.settings import ProviderSettings

    return ProviderSettings.load(ext.name, getattr(ext, "capability", "") or None)


def model_provider_type(ext: RegisteredProvider) -> str:
    """The CONCRETE provider type a model app registers into the LLM registry.

    ``providerType`` — not ``provider_config.type``, which is the entity CLASS ``"model"`` —
    falling back to the app-name stem only when the manifest does not declare it. One
    definition, because two consumers must agree on which app owns a type: the
    Add-instance form (``/api/model-provider-types``) and the lookup of that type's
    declared-sensitive fields (``config.secret_refs``).
    """
    return ext.provider_config.providerType or ext.manifest.name.replace("-models", "")


class _TypeHandler:
    """Interface for per-type provider registration handlers.

    Each provider type (embedding, STT, task, etc.) implements this to bridge
    between the extension system and its domain-specific registry.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        raise NotImplementedError

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        raise NotImplementedError

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        raise NotImplementedError


# Type handlers for each provider type


class TaskTypeHandler(_TypeHandler):
    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.tasks.registry import register_provider

        register_provider(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.tasks.registry import unregister_provider

        unregister_provider(instance.name)


class WorkflowTypeHandler(_TypeHandler):
    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        # Repointed from the deleted `workflows.registry` to the v2 def-provider
        # registry. This handler must stay live: `PROVIDER_TYPES`
        # and the runtime handler set have to be equal, or installing/reinstalling any
        # app declaring a workflow provider is refused.
        from personalclaw.workflows.defs import register_provider

        register_provider(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.workflows.defs import unregister_provider

        unregister_provider(instance.name)


class ToolTypeHandler(_TypeHandler):
    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory
        from personalclaw.providers.mcp_instances import MCP_TOOLS_EXTENSION

        factory = load_factory(ext)
        # The MCP Tool Servers app is multiInstance for its SETTINGS card, whose instances are the
        # servers in `mcp.json` (`providers/mcp_instances`), not this generic instance store. Its
        # ONE provider serves every configured server over the shared client registry, re-reading
        # `mcp.json` on each listing, so it is built once and a server added later needs no
        # rebuild. Built per instance from the generic store, which that card never writes, it
        # was never built at all: no agent could call an external MCP server's tool, and neither
        # could "Try it".
        if ext.provider_config.multiInstance and ext.name != MCP_TOOLS_EXTENSION:
            # A multiInstance tool app (e.g. openai-tools) builds ONE provider per
            # configured instance — the app-level singleton config is empty, so the
            # single-config path would yield a hollow provider that surfaces no tools.
            # Mirror ModelTypeHandler: iterate the enabled instances, build+tag each,
            # and return the LIST (register/deregister below normalize a list). Without
            # this, instances added via "Add instance" never become live tool providers.
            from personalclaw.providers.instances import list_instances, resolved_config

            enabled = [i for i in list_instances(ext.name) if i.enabled]
            if not enabled:
                logger.info("Tool extension %s has no enabled instances", ext.name)
                return None
            providers: list[Any] = []
            for inst in enabled:
                try:
                    # Resolved per instance, inside the guard: one whose settings name another
                    # owner's credential is refused, and costs only itself.
                    provider = factory(resolved_config(inst))
                    if not hasattr(provider, "name"):
                        provider.name = f"{ext.name}:{inst.id}"
                    if not hasattr(provider, "instance_id"):
                        provider.instance_id = inst.id
                    if not hasattr(provider, "display_name"):
                        provider.display_name = inst.display_name or inst.id
                    providers.append(provider)
                except Exception:
                    logger.warning(
                        "Failed to create instance %s of %s", inst.id, ext.name, exc_info=True
                    )
            return providers or None

        config = _settings_of(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        """Register each of the app's tool providers, under the one-name-one-provider rule
        (``tool_providers.registry``).

        One refused at registration raises when it is the app's only provider, so the enable
        fails with the sentence as its error. Of several (one per instance), the refused ones
        leave *instance* and ``error`` names them, and the rest serve. One refused later, when its
        tool names are read, is withdrawn by :func:`_withdraw_tool_provider`.
        """
        from functools import partial

        from personalclaw.tool_providers.registry import (
            ToolRegistrationRefused,
            register_provider,
        )

        providers = instance if isinstance(instance, list) else [instance]
        core = _ships_with_core(ext.name)
        refused: list[str] = []
        for provider in list(providers):
            try:
                # The app is named here because this is the only place it is known — the tool
                # seam names it when one of its tools has a schema no model request can carry.
                register_provider(
                    provider,
                    app=ext.name,
                    core=core,
                    on_refused=partial(_withdraw_tool_provider, ext, provider),
                )
            except ToolRegistrationRefused as exc:
                refused.append(str(exc))
                if isinstance(instance, list):
                    instance[:] = [p for p in instance if p is not provider]
        if refused and not (isinstance(instance, list) and instance):
            raise ToolRegistrationRefused(" ".join(refused))
        if refused:
            ext.error = " ".join(refused)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.tool_providers.registry import unregister_provider

        providers = instance if isinstance(instance, list) else [instance]
        for provider in providers:
            unregister_provider(provider)


def _ships_with_core(app: str) -> bool:
    """Whether *app* is one core ships (the ``builtin`` trust tier core records when it seeds it).

    The recorded tier, not the manifest's ``native`` flag: a bundle can declare that about itself,
    and this decides whose tool keeps a contested name.
    """
    from personalclaw.apps.app_manager import trust_tier_of
    from personalclaw.supply_chain import TrustTier

    try:
        return trust_tier_of(app) == TrustTier.BUILTIN.value
    except Exception:  # noqa: BLE001 - unknown provenance is an app's standing, never core's
        logger.debug("could not read the trust tier of %s", app, exc_info=True)
        return False


def _withdraw_tool_provider(ext: RegisteredProvider, provider: Any, sentence: str) -> None:
    """Take a tool provider the registry refused after it registered off *ext*'s record.

    The registry has already taken it off the surface. The record follows, so the card reads off
    with the sentence under it rather than on beside a provider that serves nothing, and a later
    disable does not reach for a provider that is gone.
    """
    instance = ext.provider_instance
    if isinstance(instance, list):
        instance[:] = [p for p in instance if p is not provider]
        remaining = bool(instance)
    else:
        remaining = instance is not None and instance is not provider
    if not remaining:
        ext.provider_instance = None
        ext.enabled = False
        get_provider_registry().withdrawn(ext)
    ext.error = sentence


class SearchTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'search'`` extensions (the Search entity).

    Builds a SearchProvider via the manifest factory and registers it in the
    ``search_providers`` registry so ``web_search`` / ``web_fetch`` + the research
    loop can resolve it by use-case. One source of truth: enabling a search
    extension registers its provider; disabling it unregisters.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.search_providers.registry import register_provider

        # The app is named because this is where it is known: Settings → Providers puts the
        # provider's measured state (its Test) on this app's card.
        register_provider(instance, app=ext.name)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.search_providers.registry import unregister_provider

        unregister_provider(getattr(instance, "name", _flat_name(ext)))


def _app_action_type_key(app_name: str, action_name: str) -> str:
    """The action-type key for an app-contributed action."""
    return f"app:{app_name}.{action_name}"


def _register_app_action_type(ext: RegisteredProvider, instance: Any) -> None:
    """Declare an app-contributed action's rung bounds from its manifest.

    The app supplies ``floor``/``ceiling``; CORE supplies ``leaves_machine``, derived from
    the app's own ``permissions.network`` declaration. An app cannot self-certify that its
    effect stays on this machine — that claim is what gates the top of the ladder, so it is
    not the app's to make. The ceiling an app asks for is then clamped (loudly, with a SEL
    row) when the action reaches the network.

    No ``autonomy`` block → no declaration → the action keeps exactly its pre-ladder
    behaviour. That is the additive property the manifest change promises.
    """
    from personalclaw.guardrails.autonomy import (
        RUNG_DRAFT_ONLY,
        RUNG_ONE_TAP,
        ActionTypeSpec,
        clamp_untrusted_ceiling,
        register_action_type,
        rung_rank,
    )

    declared = ext.provider_config.autonomy
    action = str(getattr(instance, "name", "") or "")
    if not action or (not declared.floor and not declared.ceiling):
        return
    key = _app_action_type_key(ext.name, action)
    leaves_machine = bool(ext.manifest.permissions.network)
    ceiling = clamp_untrusted_ceiling(
        key, declared.ceiling or RUNG_ONE_TAP, leaves_machine=leaves_machine
    )
    floor = declared.floor or RUNG_DRAFT_ONLY
    if rung_rank(floor) > rung_rank(ceiling):
        # The clamp already said why the ceiling moved; a floor left above it would be a
        # declaration that cannot be satisfied, and `_clamp` would silently resolve it here
        # anyway. Store the honest spec instead so the ladder panel shows what applies.
        floor = ceiling
    register_action_type(
        ActionTypeSpec(
            key=key,
            floor=floor,
            ceiling=ceiling,
            leaves_machine=leaves_machine,
            providers=(action,),
        )
    )
    logger.info(
        "autonomy: %s declared floor=%s ceiling=%s (leaves_machine=%s)",
        key,
        floor,
        ceiling,
        leaves_machine,
    )


class ActionTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'action'`` extensions.

    Builds an ActionProvider via the manifest factory, then registers it in
    the action_providers registry so triggers can dispatch to it by name.

    Registration and DEclaration move together: the app's
    ``autonomy`` block becomes an ``ActionTypeSpec`` keyed ``app:<app>.<action>`` here, and
    disabling the app drops both. A declaration outliving its provider would keep claiming a
    dispatch name a different app could later take — which is how one app would inherit
    another's earned rung.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.action_providers.registry import register_action_provider

        register_action_provider(
            instance, app=ext.name, app_label=ext.manifest.displayName or ext.name
        )
        _register_app_action_type(ext, instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.action_providers.registry import _providers
        from personalclaw.guardrails.autonomy import unregister_action_type

        name = getattr(instance, "name", "")
        _providers.pop(name, None)
        if name:
            unregister_action_type(_app_action_type_key(ext.name, str(name)))


class ConnectionTypeHandler(_TypeHandler):
    """An account's connection (#3843): its factory starts the shared runtime (a socket, receiver
    or poller) and returns it, and the app's capabilities that ``needs`` it reach it through the
    app's own code, which core starts first and stops last. Nothing is registered anywhere. On
    teardown its ``stop()`` (or ``close()``) is called when it has one."""

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        return load_factory(ext)(_settings_of(ext))

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        return None

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        stop = getattr(instance, "stop", None) or getattr(instance, "close", None)
        if callable(stop):
            stop()


class DutyGateTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'duty_gate'`` extensions.

    A duty gate answers "is the user on duty right now" so a trigger can hold its fire outside
    working hours — the canonical supplier is a future calendar app. Registered in the
    ``triggers.calendar`` flat registry, matching the ``action_providers`` shape rather than
    inventing a second registry idiom.

    Lands in the SAME commit as its ``PROVIDER_TYPES`` entry: a manifest type with no
    runtime handler installs successfully and then does nothing, which is the failure
    ``test_manifest_types_match_handlers`` exists to prevent.

    Deregistration matters more here than for most types: the gate is consulted on every fire, and
    ``evaluate_duty`` treats an unregistered name as fail-OPEN. So uninstalling the app that
    supplied
    a gate makes its triggers run unfiltered rather than stopping them — deliberate, and what
    ``automation doctor``'s ``unknown_duty_gate`` finding exists to surface.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.triggers.calendar import DutyGateProvider, register_duty_gate

        name = getattr(instance, "name", "") or _flat_name(ext)
        if not isinstance(instance, DutyGateProvider):
            raise ValueError(
                f"duty-gate provider {name!r} must be a personalclaw.sdk.duty_gate."
                "DutyGateProvider, with an async on_duty(now, ctx) -> DutyVerdict"
            )
        # The app's display name, so a fire the gate held says whose gate it was; the gate is
        # registered under the app's identity, so it never takes core's name or another app's.
        manifest = getattr(ext, "manifest", None)
        app = str(getattr(manifest, "displayName", "") or getattr(ext, "name", "") or "")
        register_duty_gate(
            _gate_key(ext, instance), instance.on_duty, app=app, owner=_capability_key(ext)
        )

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.triggers.calendar import unregister_duty_gate

        unregister_duty_gate(_gate_key(ext, instance), owner=_capability_key(ext))


class CalendarTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'calendar'`` extensions (#3860).

    Calendars an app supplies, registered in ``calendar_providers``' flat registry, which the
    ``calendar_events`` tool reads beside the owner's shared ``.ics`` files. The capability starts
    switched off, and a switched-off capability is never built, so an app's calendar reaches the
    agent only once the owner turns it on.

    Lands in the SAME commit as its ``PROVIDER_TYPES`` entry, as every type handler does.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        return load_factory(ext)(_settings_of(ext))

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.calendar_providers import CalendarProvider, register_calendar_provider

        if not isinstance(instance, CalendarProvider):
            raise ValueError(
                f"calendar provider {_flat_name(ext)!r} must be a personalclaw.sdk.calendar."
                "CalendarProvider"
            )
        if not instance.name:
            raise ValueError(f"calendar provider {_flat_name(ext)!r} must name itself")
        # The app's display name, so an answer says which app a calendar comes from; registered
        # under the app's identity, so another app's provider of the same name never meets it.
        manifest = getattr(ext, "manifest", None)
        app = str(getattr(manifest, "displayName", "") or getattr(ext, "name", "") or "")
        register_calendar_provider(
            instance, name=_app_scoped(ext, instance.name), app=app, owner=_capability_key(ext)
        )

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.calendar_providers import unregister_calendar_provider

        name = getattr(instance, "name", "") or _flat_name(ext)
        unregister_calendar_provider(_app_scoped(ext, name), owner=_capability_key(ext))


def _app_scoped(ext: RegisteredProvider | None, name: str) -> str:
    """*name* under its app's identity, ``<app-id>/<name>``: what a calendar or a duty gate an
    app supplies is registered as, so the name is the app's and never its own claim alone."""
    app = str(getattr(ext, "name", "") or "")
    return f"{app}/{name}" if app else name


def _gate_key(ext: RegisteredProvider | None, instance: Any) -> str:
    """The name a duty gate is registered as: its own name under its app's identity, or, for a
    gate that names none, its record's name as it always was (that is the app's already)."""
    own = getattr(instance, "name", "") or ""
    return _app_scoped(ext, own) if own else _flat_name(ext)


def _capability_key(ext: RegisteredProvider | None) -> str:
    """The key of the capability that registers a provider, ``<app-id>/<capability>``: the
    owner a flat registry refuses another registration of the same name from."""
    app = str(getattr(ext, "name", "") or "")
    capability = str(getattr(ext, "capability", "") or "")
    return f"{app}/{capability}" if capability else app


class ChannelTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'channel'`` extensions (comms transports).

    Builds a ChannelTransportProvider via the manifest factory and registers it
    in the ``channel_transports`` registry so the Channels page + comms manager
    can list/manage it. Enabling ``slack-channel`` registers the Slack
    transport; disabling it unregisters it — one source of truth, no parallel
    startup path. Its inbound receiver follows the same registry: each change
    reconciles the receivers, so enabling starts one and disabling stops it.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.channel_transports import register_transport

        register_transport(instance, app=ext.name)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.channel_transports import unregister_transport

        unregister_transport(getattr(instance, "name", _flat_name(ext)))


class SyncTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'sync'`` extensions (durability sync transports).

    Builds a ``SyncTransportProvider`` via the manifest factory and registers it in the
    ``sync_transports`` registry so the sync cycle can resolve the configured back-end by
    name. Enabling ``git-sync`` registers the git transport; disabling it unregisters it —
    the same one-source-of-truth lifecycle the channel transports follow. Lands in the same
    commit as the ``sync`` entry in ``PROVIDER_TYPES``.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.sync_transports import register_transport

        register_transport(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.sync_transports import unregister_transport

        # Fallback computed without a getattr default so ``ext`` is not dereferenced
        # when the instance already carries a name (ext may be absent in tests).
        name = getattr(instance, "name", None) or _flat_name(ext)
        if name:
            unregister_transport(name)


class TriggerSourceTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'trigger_source'`` extensions.

    An app-contributed ORIGIN of trigger events: the app observes something core knows nothing
    about and pushes typed events onto the ONE event bus under a namespaced source
    (``app:<name>:<event>``), which ``kind: event`` triggers match with the existing
    ``{source, pattern}`` spec. Registered in the ``trigger_sources`` flat registry, matching the
    ``sync_transports`` / ``sandbox_providers`` shape rather than inventing a fourth idiom.

    Lands in the SAME commit as its ``PROVIDER_TYPES`` entry: a manifest type with no
    runtime handler installs successfully and then does nothing, which is the failure
    ``test_manifest_types_match_handlers`` exists to prevent.

    **Deregistration PARKS, it does not silently drop** — the difference from every other type
    handler here: triggers bound to a vanished source park with a typed reason, never silently
    die. Contrast ``DutyGateTypeHandler``, whose gate fails
    OPEN on deregistration: a duty gate only ever REFINES when a trigger fires, so losing it means
    running unfiltered; a trigger SOURCE is the reason the fire happens at all, so losing it means
    nothing fires and a user must be able to see why. `trigger_sources.parking` reuses
    ``autopause.evaluate(TRANSPORT_UNAVAILABLE)`` for the state/reason/cooldown, so this handler
    decides only WHEN, never what parking means.

    Re-enabling the app un-parks them: the app being back is the proof the outage ended, so the
    round trip is symmetric and a user who toggles an app off for an afternoon does not have to
    hunt down each trigger it fed.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.trigger_sources import register_source
        from personalclaw.trigger_sources.parking import _default_store, unpark_for_app

        name = getattr(instance, "name", "") or _flat_name(ext)
        # Contract validated at REGISTER time, naming what is missing — the `DutyGateTypeHandler`
        # precedent. A source registered without a usable `start` would sit in the registry looking
        # live and emit nothing, so the app would appear installed-and-working while producing no
        # events at all.
        for attr in ("start", "stop"):
            if not callable(getattr(instance, attr, None)):
                raise ValueError(
                    f"trigger-source provider {name!r} must expose an async {attr}() — "
                    "see personalclaw.sdk.trigger_source.TriggerSourceProvider"
                )
        register_source(instance)
        self._start(instance, name)
        try:
            unpark_for_app(_default_store(), name)
        except Exception:  # noqa: BLE001 - a store fault must not block the app enable
            logger.debug("could not un-park triggers for %s", name, exc_info=True)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.trigger_sources import unregister_source
        from personalclaw.trigger_sources.parking import _default_store, park_for_app

        # Fallback computed without a getattr default so ``ext`` is not dereferenced
        # when the instance already carries a name (ext may be absent in tests).
        name = getattr(instance, "name", None) or _flat_name(ext)
        if not name:
            return
        self._stop(instance, name)
        # Unregistered BEFORE parking, and the order matters: `trigger_sources.emit` drops events
        # from an unregistered source, so this closes the ingestion door first. Parking after would
        # otherwise leave a window where the app's last in-flight event revives nothing but still
        # fires a trigger that is about to be parked.
        unregister_source(name)
        try:
            park_for_app(_default_store(), name)
        except Exception:  # noqa: BLE001 - a store fault must not block the app disable
            logger.debug("could not park triggers for %s", name, exc_info=True)

    def _start(self, instance: Any, name: str) -> None:
        """Kick off the source's watch, on the running loop when there is one.

        A source is a PUSH origin, so `start` is what makes it live. Scheduled as a task rather than
        awaited: `register` is called synchronously from the app-enable path, and awaiting a watch
        loop there would stall the enable (and, for a long-lived watcher, never return).

        With NO running loop (a CLI enable, a test) the source is registered but not started, and
        that is logged rather than raised: the registration is still correct, the gateway's own boot
        enable runs on a loop, and refusing the enable would make `personalclaw` app commands unable
        to install a source app at all.
        """
        import asyncio

        from personalclaw.trigger_sources import SourceEvent, emit

        def _emit(event: SourceEvent) -> None:
            emit(name, event)

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.info(
                "trigger source %r registered without a running event loop; it will start with "
                "the gateway",
                name,
            )
            return
        loop.create_task(self._run_start(instance, name, _emit))

    @staticmethod
    async def _run_start(instance: Any, name: str, emit_fn: Any) -> None:
        """Await the source's `start`, logging a raise legibly.

        Fire-and-forget has no result surface, so the log line IS the report — a source whose watch
        cannot start must not fail as an unretrieved-task warning nobody reads.
        """
        try:
            await instance.start(emit_fn)
        except Exception:  # noqa: BLE001 - one app's broken watch must not break the gateway
            logger.warning("trigger source %r failed to start", name, exc_info=True)

    def _stop(self, instance: Any, name: str) -> None:
        """Ask the source to stop. Never raises — see the class docstring.

        A provider that cannot be stopped cleanly must not be able to hold its registration
        hostage: the caller unregisters and parks regardless, because the user asked for the app to
        be off and a stuck watcher is not a reason to keep firing their automations.
        """
        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("no running loop to stop trigger source %s on", name)
            return
        loop.create_task(self._run_stop(instance, name))

    @staticmethod
    async def _run_stop(instance: Any, name: str) -> None:
        try:
            await instance.stop()
        except Exception:  # noqa: BLE001
            logger.warning("trigger source %r raised on stop", name, exc_info=True)


class TriggerTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'trigger'`` extensions.

    An app-contributed STORE of trigger ROWS: a shared or team trigger backend whose rows appear on
    the Automations page beside the local ones. Registered in the ``triggers.registry`` flat
    registry, matching the ``trigger_sources`` / ``sync_transports`` / ``sandbox_providers`` shape
    rather than inventing a fourth idiom.

    **``trigger`` is NOT ``trigger_source``** — they are adjacent in ``PROVIDER_TYPES`` and a reader
    will eventually try to merge them. ``trigger_source`` contributes the STIMULUS: a live observer
    with ``start``/``stop`` that pushes typed events onto the bus, which the owner's own
    ``kind: event`` rows match. This type contributes the RULE: a passive store of trigger
    DEFINITIONS. Push vs pull, events vs rows, machinery-with-a-lifecycle vs persistence-with-a-
    change-notification. One app may register as both, and a provider-served row may be bound to a
    provider-emitted event — which is exactly what collapsing the two types would make unsayable.
    See ``personalclaw.triggers.provider`` for the long form.

    Lands in the SAME commit as its ``PROVIDER_TYPES`` entry: a manifest type with no
    runtime handler installs successfully and then does nothing, which is the failure
    ``test_manifest_types_match_handlers`` exists to prevent.

    **Rows only, never execution.** The provider is asked for rows and is never handed a fire, a
    payload, a run or a credential — the local ``TriggerService`` does all firing, under every local
    gate (capability allowlist, budget, quiet hours, kill switch, injection screen), and only for
    rows whose ``author`` is the owner (``triggers.ownership``). So there is no ``_start``/``_stop``
    here and nothing to park on deregistration: unlike a vanished trigger SOURCE — which is the
    reason a fire happens at all, so its loss must be visible — a vanished trigger STORE simply
    stops contributing rows, and rows that are gone from the page are self-explanatory.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.triggers.registry import register_trigger_store

        name = getattr(instance, "name", "") or _flat_name(ext)
        # Contract validated at REGISTER time, naming what is missing — the `DutyGateTypeHandler`
        # precedent. `load` is the ONE method the read path calls, so a store without it would sit
        # in the registry looking live while every list and every arm pass silently skipped it: the
        # app would appear installed-and-working and contribute nothing.
        if not callable(getattr(instance, "load", None)):
            raise ValueError(
                f"trigger provider {name!r} must expose load() returning rows with a "
                "`.trigger` — see personalclaw.sdk.triggers.TriggerStoreProvider"
            )
        register_trigger_store(name, instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.triggers.registry import unregister_trigger_store

        # Fallback computed without a getattr default so ``ext`` is not dereferenced when the
        # instance already carries a name (ext may be absent in tests) — the
        # `TriggerSourceTypeHandler` precedent.
        name = getattr(instance, "name", None) or _flat_name(ext)
        if not name:
            return
        unregister_trigger_store(name)


class SandboxTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'sandbox'`` extensions.

    Builds a ``SandboxProvider`` via the manifest factory and registers it in the
    ``sandbox_providers`` registry so a spawn site can resolve the configured isolation backend
    by name. Enabling a container-tier app registers it; disabling it unregisters it — the same
    one-source-of-truth lifecycle the sync + channel transports follow. The ``none`` provider is
    a core builtin (self-registered on import), not an app. Lands in the same commit as the
    ``sandbox`` entry in ``PROVIDER_TYPES``.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.sandbox_providers import register_provider

        register_provider(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.sandbox_providers import unregister_provider

        # Fallback computed without a getattr default so ``ext`` is not dereferenced
        # when the instance already carries a name (ext may be absent in tests).
        name = getattr(instance, "name", None) or _flat_name(ext)
        if name:
            unregister_provider(name)


class OcrTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'ocr'`` extensions.

    Builds an ``OcrProvider`` via the manifest factory and registers it in the ``ocr``
    registry so the ingestion graph's engine-backed OCR node can resolve an engine with NO
    model bound. Enabling an OCR app registers it; disabling it unregisters — so a user with
    no OCR app sees exactly the pre-seam behaviour (the node finds no runnable backend and is
    skipped). There is no in-core builtin: core ships no engine. Lands in the same commit as
    the ``ocr`` entry in ``PROVIDER_TYPES``.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.ocr.registry import register_provider

        register_provider(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.ocr.registry import unregister_provider

        # Name computed without a getattr default so ``ext`` is not dereferenced when the
        # instance already carries one (ext may be absent in tests) — mirrors SandboxTypeHandler.
        name = getattr(instance, "name", None) or _flat_name(ext)
        if name:
            unregister_provider(name)


class PromptTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'prompt'`` extensions.

    Builds a PromptProvider via the manifest factory and registers it in
    the prompt_providers registry so the dashboard handlers + chat runner
    can dispatch to it by name.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.prompt_providers.registry import register_prompt_provider

        register_prompt_provider(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.prompt_providers.registry import _providers

        _providers.pop(getattr(instance, "name", ""), None)


class MemoryTypeHandler(_TypeHandler):
    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.memory_providers.registry import register_provider

        provider_name = getattr(instance, "name", _flat_name(ext))
        register_provider(provider_name, instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.memory_providers.registry import unregister_provider

        provider_name = getattr(instance, "name", _flat_name(ext))
        unregister_provider(provider_name)


class VectorStoreTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'vector_store'`` extensions.

    Builds a :class:`~personalclaw.vector_stores.base.VectorStoreProvider` from the app's
    own settings and registers it, which IS the binding: ``HybridRetriever``'s chunk arm
    asks ``vector_stores.registry.active_provider()`` and uses the bundled
    ``sqlite-vec``/``vec0`` index when that returns None. There is no second config field
    naming the backend, so enabling the app and "knowledge searches that store" cannot
    disagree.

    Lands in the SAME commit as its ``PROVIDER_TYPES`` entry.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.vector_stores.registry import register_provider

        register_provider(getattr(instance, "name", "") or _flat_name(ext), instance)
        self._backfill_corpus()

    @staticmethod
    def _backfill_corpus() -> None:
        """Synchronise the EXISTING corpus into the store that was just bound (#3139).

        Registration is the binding, and the per-item write-through only fires on the next
        write — so a user who enables a backend over a library they already built got an
        empty index, an empty index is REACHABLE, and the fail-soft WARNING therefore never
        fired. The chunk arm just answered nothing, indistinguishable from "no matches".

        Cheap on every boot: the backfill compares the backend's own ``describe().count``
        against the local embedded-chunk count and returns without walking when they agree.

        Guarded, because ``_enable_one`` turns any exception here into "this app failed to
        enable". A store that cannot be filled yet is still bound and still searchable once
        reachable; marking the app broken over it would be a worse answer than a WARNING.
        """
        try:
            from personalclaw.knowledge import get_knowledge_store

            result = get_knowledge_store().reindex_external_vector_store()
        except Exception as exc:  # noqa: BLE001 - a backfill must never fail an enable
            logger.warning("external vector store: corpus backfill failed: %s", exc)
            return
        if result.get("chunks"):
            logger.info(
                "external vector store: backfilled %d chunk(s) across %d item(s)",
                result["chunks"],
                result["items"],
            )

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.vector_stores.registry import unregister_provider

        unregister_provider(getattr(instance, "name", "") or _flat_name(ext))


class KnowledgeTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'knowledge'`` extensions.

    Builds a :class:`~personalclaw.knowledge_providers.base.KnowledgeProvider` via
    the manifest factory and registers it in ``knowledge_providers.registry`` so
    ``list_provider_info`` surfaces it as ``kind:external`` and ``search_all`` can
    fan queries to it. This graduates ``knowledge`` from an :class:`EntitySeamHandler`
    no-op to a real handler now that the registry has a consumer (the knowledge
    handlers + the watched-sources engine).

    The bundled native provider's manifest factory returns ``None`` (its instance
    needs the ``DashboardState`` store, so it self-registers via
    ``state.knowledge_provider()`` — the single source of truth); ``_enable_one``
    skips ``register`` for a ``None`` instance, so enabling ``native-knowledge`` is a
    clean no-op here rather than a second registration. An EXTERNAL app whose
    factory returns a real provider IS registered — that is the point.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.knowledge_providers.registry import register_provider

        register_provider(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.knowledge_providers.registry import unregister_provider

        # Prefer the provider's own name; fall back to the extension name. Computed
        # without a getattr default so ``ext`` is not dereferenced when the instance
        # already carries a name (ext may be absent in direct handler tests).
        name = getattr(instance, "name", None) or _flat_name(ext)
        if name:
            unregister_provider(name)


class InboxTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'inbox'`` extensions.

    Builds a :class:`~personalclaw.inbox_providers.base.MessageSourceProvider` via
    the manifest factory and registers it in ``inbox_providers.registry``, which is
    what the inbox polls (``inbox_providers.source_catalog``) and what a reply to one of
    the source's rows goes back to — the same ``load_factory`` + ``ProviderSettings``
    path every other app provider type uses. This graduates ``inbox`` from an
    :class:`EntitySeamHandler` no-op to
    a real handler, exactly as ``knowledge`` and ``channel`` graduated before it:
    the seam now has a consumer, so the instance must be kept, not dropped.

    Before this handler the type was declarable-but-dead — the factory ran at
    enable-time and its result was discarded, so an app's source could never be
    resolved (resolution read only the ``personalclaw.message_source_providers``
    entry-point group, which an installed app cannot contribute to). That is the
    bug class the manifest-vs-handler guard exists to prevent.

    **Deregistration is load-bearing.** An unregistered source is a PHANTOM: a
    disabled or uninstalled app whose ``source_name`` is still in the inbox's poll
    catalog, so the inbox goes on polling a source that is gone
    (compare ``DutyGateTypeHandler``, where the analogous failure is a gate that
    fails open). ``deregister`` therefore removes it by the same key ``register``
    used — the provider's own ``source_name``.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.inbox_providers.registry import register_source

        # Kept with the app it came from, whose settings are where an instruction the source
        # hands over with a message must be held (`inbox_service.admitted_instruction`).
        register_source(instance, app=ext.name)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.inbox_providers.registry import unregister_source

        # Key by the provider's own source_name (what register_source used), falling
        # back to the extension name. Computed without a getattr default so ``ext`` is
        # not dereferenced when the instance already carries a name (ext may be absent
        # in direct handler tests) — the KnowledgeTypeHandler pattern.
        name = getattr(instance, "source_name", None) or _flat_name(ext)
        if name:
            unregister_source(str(name))


class NotificationTypeHandler(_TypeHandler):
    """Handler for ``provider.type == 'notification'`` extensions.

    Builds a
    :class:`~personalclaw.notification_providers.base.NotificationDeliveryProvider` via the
    manifest factory and registers it in ``notification_providers.registry`` so
    ``deliver_to_addressee`` can route a foreign-addressed note to whoever it is actually for
    — the same ``load_factory`` + ``ProviderSettings`` path every other app provider type uses.

    This graduates ``notification`` from an :class:`EntitySeamHandler` no-op to a real handler,
    exactly as ``inbox``, ``knowledge`` and ``channel`` graduated before it. The seam it
    replaced said out loud that it was empty — *"No provider declares type=notification;
    pluggable delivery backends remain a future design"* — and that made the type
    declarable-but-dead: the factory ran at enable-time and its result was discarded, so an
    app's backend could never be reached. That is the bug class the manifest-vs-handler guard
    exists to prevent.

    **Deregistration is load-bearing, and more so here than for a source.** A phantom inbox
    source makes the inbox appear to poll something that is gone; a phantom *delivery* backend
    makes a note record ``routed_to: <uninstalled app>``, which reads as delivered when
    nothing was. ``deregister`` therefore removes it by the same key ``register`` used — the
    provider's own ``delivery_name``.
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.notification_providers.registry import register_provider

        register_provider(instance)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        from personalclaw.notification_providers.registry import unregister_provider

        # Key by the provider's own delivery_name (what register_provider used), falling back
        # to the extension name. Computed without a getattr default so ``ext`` is not
        # dereferenced when the instance already carries a name (ext may be absent in direct
        # handler tests) — the InboxTypeHandler pattern.
        name = getattr(instance, "delivery_name", None) or _flat_name(ext)
        if name:
            unregister_provider(str(name))


class EntitySeamHandler(_TypeHandler):
    """Handler for provider types that are *enable/disable + Settings* seams only.

    For these types the extension system owns visibility and on/off state, but
    the real entity is owned by a separate subsystem — named in
    ``source_of_truth`` at each registration — that manages its own lifecycle
    via import-time self-registration and/or entry-point discovery, NOT through
    this seam. ``create()`` still runs the manifest factory (several return
    ``None`` by design; :meth:`ProviderRegistry.enable` only calls
    ``register()`` for non-None instances), so enable/disable + error surfacing
    behave exactly as for the real handlers above.

    ``register()``/``deregister()`` are *intentional* no-ops, and that is the
    honest design — not a stub. Every domain registry these types could target
    is either (a) consumed by no one (``knowledge_providers.registry``),
    or (b) populated by the code that owns the entity: on import, by entry point, or from
    an app's own code, which that registry takes back with the app (``app_code``).
    Wiring an instance in here would manufacture a SECOND
    source of truth that nothing reads — the exact split this project removed
    for Bedrock. Where a type has a factory↔registry *contract mismatch*
    (noted in ``source_of_truth``), that is flagged for the owning feature to
    reconcile the contract — do NOT paper it over with a no-op that pretends
    the instance was registered.
    """

    def __init__(self, *, source_of_truth: str) -> None:
        # Human-readable name of where this entity actually lives + is consumed
        # (and, for a contract mismatch, which feature owns reconciling it).
        # Introspectable so a test/debug surface can assert the seam is honest.
        self.source_of_truth = source_of_truth

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        config = _settings_of(ext)
        factory = load_factory(ext)
        return factory(config)

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        # Intentional no-op — the real entity lives in ``self.source_of_truth``,
        # which owns its own registration. See the class docstring.
        return None

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        return None


# ── Module-level singleton ────────────────────────────────────────────────

_registry: ProviderRegistry | None = None


class ModelTypeHandler(_TypeHandler):
    """Handler for model-type extensions (LLM, embedding, STT, TTS).

    Model extensions may provide multiple capabilities. The handler inspects
    ``capabilities`` to determine which sub-registries to populate.

    A SINGLETON extension is one provider, built from the extension's config. A
    MULTI-INSTANCE extension contributes no provider of its own: its instances are
    ``config.json`` ``providers[]`` entries — the one store chat, discovery and Settings →
    Providers read — built by the LLM registry through the type its module registered on
    import. (It used to also build one provider per record in the generic instance store,
    a second copy of an instance's settings that nothing in the product wrote and chat could
    not resolve, whose instances appeared on the Providers page with no Test, Edit or Remove.)
    """

    def create(self, ext: RegisteredProvider) -> Any:
        from personalclaw.providers.loader import load_factory

        # Imports the app's module — which registers its provider type and catalog — and
        # resolves its declared entry point, for both kinds of app.
        factory = load_factory(ext)
        if ext.provider_config.multiInstance:
            return None
        config = _settings_of(ext)
        return factory(config)

    @staticmethod
    def _register_local(ext: RegisteredProvider, providers: list[Any], caps: list[str]) -> None:
        """Put the app's local-model entry in place (a no-op for a non-local provider).

        A factory may return several providers for several capabilities (a multi-usecase
        Bedrock instance → ``[chat, embedding, image, video, stt]``); those are facets of
        the SAME instance, so one entry is correct and the last is as good as the first.
        """
        from personalclaw.local_models.registry import is_local_model_provider
        from personalclaw.local_models.registry import register_provider as reg_local

        locals_ = [p for p in providers if is_local_model_provider(p, capabilities=caps)]
        if locals_:
            # Keyed by the app, so an app has one local-model capability: the registry refuses a
            # second, naming both (a stand-in record without a capability names none).
            owner = getattr(ext, "capability", "")
            reg_local(locals_[-1], capabilities=caps, name=ext.name, owner=owner)

    @staticmethod
    def _deregister_local(ext: RegisteredProvider) -> None:
        from personalclaw.local_models.registry import unregister_provider as unreg_local

        unreg_local(ext.name, owner=getattr(ext, "capability", ""))

    def register(self, ext: RegisteredProvider, instance: Any) -> None:
        caps = ext.provider_config.capabilities
        providers = instance if isinstance(instance, list) else [instance]
        # Management axis (uniform): any model provider that owns local downloadable
        # models joins the one local-model registry that drives the download surface
        # + availability. Duck-typed — core knows no concrete provider. Orthogonal to
        # the per-capability inference registration below. Keyed by the app name: it is
        # a path segment on the ``/api/models/local/{provider}/…`` routes and the
        # provider half of every ``provider:model`` binding ref.
        self._register_local(ext, providers, list(caps))
        for provider in providers:
            # Each capability registers ONLY the provider that implements its
            # interface. An app whose factory returns SEVERAL providers (e.g. a
            # multi-usecase Bedrock instance → [chat, embedding, image, video, stt])
            # must not cross-register — the chat provider is not an embedding
            # provider, etc. Every branch is isinstance-guarded against its base.
            if "embedding" in caps:
                from personalclaw.embedding_providers.base import EmbeddingProvider as _EMB

                if isinstance(provider, _EMB):
                    from personalclaw.embedding_providers.registry import (
                        register_provider as reg_emb,
                    )

                    reg_emb(provider)
            if "stt" in caps:
                from personalclaw.stt.provider import SttProvider as _STT

                if isinstance(provider, _STT):
                    from personalclaw.stt.registry import register_provider as reg_stt

                    reg_stt(provider)
            if "tts" in caps:
                from personalclaw.tts.provider import TtsProvider as _TTS

                if isinstance(provider, _TTS):
                    from personalclaw.tts.registry import register_provider as reg_tts

                    reg_tts(provider)
            if "diarization" in caps:
                from personalclaw.diarization.provider import DiarizationProvider as _DIA

                if isinstance(provider, _DIA):
                    from personalclaw.diarization.registry import register_provider as reg_diar

                    reg_diar(provider)
            if "image_gen" in caps:
                from personalclaw.image_gen.provider import ImageGenProvider as _IGP

                if isinstance(provider, _IGP):
                    from personalclaw.image_gen.registry import register_provider as reg_img

                    reg_img(provider)
            if "video_gen" in caps:
                from personalclaw.video_gen.provider import VideoGenProvider as _VGP

                if isinstance(provider, _VGP):
                    from personalclaw.video_gen.registry import register_provider as reg_vid

                    reg_vid(provider)

    def deregister(self, ext: RegisteredProvider, instance: Any) -> None:
        caps = ext.provider_config.capabilities
        providers = instance if isinstance(instance, list) else [instance]
        # Local-model registry is keyed by the APP name (see register()).
        self._deregister_local(ext)
        for provider in providers:
            provider_name = getattr(provider, "name", ext.name)
            if "embedding" in caps:
                from personalclaw.embedding_providers.registry import (
                    unregister_provider as unreg_emb,
                )

                unreg_emb(provider_name)
            if "stt" in caps:
                from personalclaw.stt.registry import unregister_provider as unreg_stt

                unreg_stt(provider_name)
            if "tts" in caps:
                from personalclaw.tts.registry import unregister_provider as unreg_tts

                unreg_tts(provider_name)
            if "diarization" in caps:
                from personalclaw.diarization.registry import unregister_provider as unreg_diar

                unreg_diar(provider_name)
            if "image_gen" in caps:
                from personalclaw.image_gen.registry import unregister_provider as unreg_img

                unreg_img(provider_name)
            if "video_gen" in caps:
                from personalclaw.video_gen.registry import unregister_provider as unreg_vid

                unreg_vid(provider_name)


def get_provider_registry() -> ProviderRegistry:
    global _registry
    if _registry is None:
        _registry = ProviderRegistry()
        _registry.register_type_handler("model", ModelTypeHandler())
        _registry.register_type_handler("task", TaskTypeHandler())
        _registry.register_type_handler("workflow", WorkflowTypeHandler())
        _registry.register_type_handler("memory", MemoryTypeHandler())
        _registry.register_type_handler("tool", ToolTypeHandler())
        _registry.register_type_handler("search", SearchTypeHandler())
        _registry.register_type_handler("action", ActionTypeHandler())
        _registry.register_type_handler("duty_gate", DutyGateTypeHandler())
        _registry.register_type_handler("connection", ConnectionTypeHandler())
        _registry.register_type_handler("calendar", CalendarTypeHandler())
        _registry.register_type_handler("prompt", PromptTypeHandler())
        _registry.register_type_handler("ocr", OcrTypeHandler())
        # Enable/disable + Settings seams only — each names where the entity
        # actually lives. See EntitySeamHandler: registering an instance here
        # would create a second source of truth nothing reads (the Bedrock trap).
        _registry.register_type_handler(
            "agent",
            EntitySeamHandler(
                source_of_truth="config.json agents{} (AgentProfile); marketplaces "
                "self-register in agents.marketplace + entry-points. Factory returns "
                "None by design (agents are config-based, not instances).",
            ),
        )
        # Real handler: an external knowledge/source provider
        # registers into knowledge_providers.registry, which list_provider_info +
        # search_all consume. The native provider's factory returns None (it needs the
        # DashboardState store, so it self-registers via state.knowledge_provider());
        # _enable_one skips register() for a None instance, so there is still ONE source
        # of truth for the native provider.
        _registry.register_type_handler("knowledge", KnowledgeTypeHandler())
        # Real handler: an app-contributed message source registers into
        # inbox_providers.registry, which the inbox's poll catalog reads FIRST (ahead of
        # the personalclaw.message_source_providers entry-point group an installed app
        # cannot contribute to). Graduated from an EntitySeamHandler no-op — the seam
        # now has a consumer, so dropping the instance would leave the type declarable-but-dead.
        _registry.register_type_handler("inbox", InboxTypeHandler())
        _registry.register_type_handler("notification", NotificationTypeHandler())
        _registry.register_type_handler("channel", ChannelTypeHandler())
        _registry.register_type_handler("sync", SyncTypeHandler())
        _registry.register_type_handler("sandbox", SandboxTypeHandler())
        _registry.register_type_handler("trigger_source", TriggerSourceTypeHandler())
        _registry.register_type_handler("trigger", TriggerTypeHandler())
        _registry.register_type_handler("vector_store", VectorStoreTypeHandler())
        # NOTE: there is intentionally NO "space" provider type. Multi-agent
        # native feature (one engine + a switchable orchestration strategy), not
        # a pluggable provider family — so Spaces config lives under Settings >
        # Spaces, not Settings > Providers. the goal loop orchestrator drives personas directly
        # to the filesystem under the config dir; it never flows through this
        # extension registry.
        _registry.register_type_handler(
            "skills",
            EntitySeamHandler(
                source_of_truth="skills.marketplace SkillsRegistry. A skills app's code "
                "registers its marketplace there (when the loader imports it, or later from "
                "its own call), and the registry takes it back when the app's code is "
                "unloaded (app_code), so the marketplace lives as long as the app is "
                "installed and on. The factory returns None. The core catalogues (native, "
                "installed) register when skills.native is imported and stay.",
            ),
        )
    return _registry


def reset_provider_registry() -> None:
    global _registry
    _registry = None
