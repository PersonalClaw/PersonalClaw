"""Provider registry: maps types to factories and named entries to instances.

Holds two pieces of state:

1. A mapping from provider *type* (``"openai"``, ``"anthropic"``, ``"acp_agent"``,
   ...) to a ``(ProviderCapability, ProviderFactory)`` pair, registered at
   import time by the concrete provider modules.
2. A mapping from configured Provider_Entry *name* to the corresponding
   :class:`ProviderEntry` instance, registered after config load.

The registry validates two invariants at registration time:

* The entry's ``type`` is a known type.
* The entry's ``declared_capabilities`` are a subset of the type's
  registered capability set.

It does NOT instantiate providers eagerly; :meth:`ProviderRegistry.build`
invokes the registered factory on demand. This module is loaded as a side
effect of importing :mod:`personalclaw.providers` and MUST NOT import any
provider SDK (``anthropic``, ``openai``, ``httpx``); Property 11
(Provider SDK Lazy Import) depends on this guarantee.
"""

import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from personalclaw import app_code
from personalclaw.llm.base import ModelProvider
from personalclaw.llm.capabilities import Capability, ProviderCapability
from personalclaw.llm.catalog import ModelCatalog

logger = logging.getLogger(__name__)


ProviderFactory = Callable[..., ModelProvider]

ReadinessProbe = Callable[..., "tuple[str, str] | None"]
"""Readiness signature: ``probe(entry, *, implicit) -> (why, fix) | None``.

A provider type optionally registers one beside its factory (``register_type(...,
readiness=probe)``) to answer the question a build cannot: *can this entry serve a turn right
now?* ``None`` means yes; a ``(why, fix)`` pair means no, in the two sentences a user needs.
``implicit`` is True when the entry would be chosen because NOTHING is bound (the implicit
"first capable provider" fallback) and False when a binding names it, because a type may serve
the second and decline the first.

It must be cheap and side-effect free — no build, no socket, no subprocess — because it runs
inside :func:`~personalclaw.providers.provider_bridge.can_resolve_use_case`, which is on a hot
GET and every workflow preflight. A type with nothing to check registers none and is always
ready, which is every type but one today."""

PassesOnProbe = Callable[["ProviderEntry", str], bool]
"""Pass-on signature: ``passes_on(entry, model) -> bool``.

A model server runs the models it serves where it is (:attr:`ProviderCapability.hosts_model`),
but one can also answer some of them from somewhere else: it passes their requests on to a hosted
service. A type whose server can do that registers one beside its factory (``register_type(...,
passes_on=probe)``) to name those models, one at a time: ``True`` means a request for *model*
through *entry* is answered on another machine, so :func:`served_on_this_machine` does not count
that model as one this machine runs, wherever the entry's endpoint is.

It must be cheap and side-effect free — no build, no socket, no subprocess — because it is asked
before every model call, from what the type already knows: what its server last said about the
model, and what the model is called. A type that answers every model it serves where it is
registers none."""

CatalogFactory = Callable[..., ModelCatalog]
"""Catalog factory signature: ``create_catalog(options: dict, *, model="") -> ModelCatalog``.

A provider optionally registers one per type via
:meth:`ProviderRegistry.register_catalog`. It builds the provider's discovery/
management object from the entry's stored options — WITHOUT opening a live
inference session (no ``start()``, no ``session_key``)."""
"""Factory signature: ``factory(*, entry, session_key=None, **kwargs) -> ModelProvider``.

Concrete provider modules register a factory per type. The factory is
expected to construct an :class:`ModelProvider` whose declared capability
set is a superset of ``entry.declared_capabilities``.
"""


class ProviderResolutionError(Exception):
    """Raised when a provider cannot be resolved or registered.

    Used for unknown entry name, unknown type at registration, declared
    capability not supported by the type, duplicate registration, and
    all-fallbacks-failed at build time.
    """


class CredentialMissing(ProviderResolutionError):
    """Raised when a required credential is not configured.

    Concrete provider factories raise this when their
    ``ProviderEntry.credential`` cannot be resolved by the credential
    store. Defined here so the credential store and providers can share
    the symbol without a circular import.
    """


#: The option an instance's Default Model is saved under: the field the Add-instance form writes
#: (it creates the record with ``model: ""``), and the one every model app's settings schema
#: declares for it.
DEFAULT_MODEL_OPTION = "default_model"

#: The option that carries the URL an instance sends its requests to: the field every model app's
#: settings schema declares, the one the Settings form writes, and the only one a provider's
#: factory reads. One spelling, so where core believes an instance sends and where it does send
#: cannot differ (an entry that named its address another way was counted as sending there while
#: its client sent to its default).
ENDPOINT_OPTION = "endpoint"


def own_model(model: object, options: object) -> str:
    """The model a provider instance serves when nothing names one, or ``""`` when it names none.

    THE one answer to that question, for an entry (:attr:`ProviderEntry.own_model`) and for a
    ``config.json`` record read before it is one. The record's ``model``, else its Default Model
    (:data:`DEFAULT_MODEL_OPTION`). Nothing else: not the first model its endpoint lists, and not
    a model its app would pick. A provider choosing a model nobody chose is as wrong as sending an
    empty one, so an instance that names none serves only calls that name a model themselves (a
    binding in Settings → Models), and an unbound call refuses with :func:`no_model_chosen`.
    """
    named = str(model or "").strip()
    if named:
        return named
    if isinstance(options, dict):
        return str(options.get(DEFAULT_MODEL_OPTION) or "").strip()
    return ""


def no_model_chosen(entry_name: str) -> tuple[str, str]:
    """``(why, fix)`` for a call that names no model, on an instance that names none either."""
    return (
        f"no model is chosen for “{entry_name}”",
        "choose one of its models in Settings → Models & Providers → Models",
    )


#: What a wire client says instead of sending a request that names no model.
NO_MODEL_NAMED = (
    "No model is chosen for this call. Choose one in Settings → Models & Providers → Models."
)


def require_model(model: object) -> str:
    """``model``, the id a request is about to name, or a refusal when it names none.

    Every wire client asks this right before it sends, so no request goes out with an empty model
    (Ollama answers ``400 model is required``) and no client picks one of its own in its place.
    Resolution builds every provider for a model (:func:`own_model`) or refuses first; this is the
    backstop for a provider built outside it.
    """
    named = str(model or "")
    if not named.strip():
        raise ProviderResolutionError(NO_MODEL_NAMED)
    return named


@dataclass(frozen=True)
class ProviderEntry:
    """A configured provider description, not yet instantiated.

    The dataclass is frozen so entries can be safely shared across the
    registry, router, and dashboard handlers. ``options`` is a mutable
    dict by design — ``frozen=True`` does not deep-freeze nested
    containers, and concrete providers may need to read mutable option
    bags (e.g. ACP launch ``command`` lists).
    """

    name: str
    type: str
    model: str
    options: dict[str, object] = field(default_factory=dict)
    credential: str | None = None
    declared_capabilities: frozenset[Capability] = field(default_factory=frozenset)
    #: This entry is a zero-config FLOOR, not a configured choice: it exists so a home with
    #: nothing bound can still resolve, and it must lose to anything the user actually bound.
    #: Implicit fallback therefore sorts floor entries LAST (see
    #: ``providers/provider_bridge.py::_resolve_from_config_registry``). The flag is
    #: DECLARED by whatever registers the entry rather than inferred from a name, so core
    #: never learns which app is the floor — the same shape as the search registry's
    #: ``keyless`` capability (``search_providers/registry.py::_keyless_provider``).
    #: Entries synced from ``config.json`` are never floors: a row the user's config carries
    #: is a configured choice by definition.
    floor: bool = False

    @property
    def own_model(self) -> str:
        """The model this entry serves when nothing names one (:func:`own_model`), or ``""``."""
        return own_model(self.model, self.options)

    @property
    def endpoint(self) -> str:
        """The endpoint URL this entry's options name (:data:`ENDPOINT_OPTION`), or ``""``."""
        options = self.options if isinstance(self.options, dict) else {}
        value = options.get(ENDPOINT_OPTION)
        return value.strip() if isinstance(value, str) else ""


class ProviderRegistry:
    """In-memory registry of provider type factories and named entries.

    Registration order is:

    1. Provider modules call :meth:`register_type` at import time, supplying
       a :class:`ProviderCapability` and a :data:`ProviderFactory`.
    2. Config-load code calls :meth:`register_entry` once per configured
       Provider_Entry, after which :meth:`build` can instantiate the
       provider on demand.

    Both registration steps validate invariants and raise
    :class:`ProviderResolutionError` on violation.
    """

    def __init__(self) -> None:
        self._factories: dict[str, ProviderFactory] = {}
        self._capabilities: dict[str, ProviderCapability] = {}
        self._entries: dict[str, ProviderEntry] = {}
        # Per-type CATALOG factories (the discovery/management axis, distinct from
        # the inference _factories above). A provider optionally registers one via
        # register_catalog(); catalog_of() resolves it fail-soft. Keyed by the same
        # provider type string as _factories.
        self._catalog_factories: dict[str, CatalogFactory] = {}
        #: Who registered each app-provided type and catalog (``app_code.owned``): an app's acts
        #: only while its capability runs (#3843, :meth:`build`, :meth:`catalog_of`).
        self._type_owners: dict[str, tuple[str, str]] = {}
        self._catalog_owners: dict[str, tuple[str, str]] = {}
        # Per-type READINESS probes (see ``ReadinessProbe``). Optional: a type without one is
        # always ready.
        self._readiness: dict[str, ReadinessProbe] = {}
        # Per-type PASS-ON probes (see ``PassesOnProbe``). Optional: a type without one answers
        # every model it serves where its endpoint is.
        self._passes_on: dict[str, PassesOnProbe] = {}
        # Per-type training declarations of a type registered without a branded spec, keyed by
        # model pattern (``llm/model_facts``). Optional: a type without one says nothing.
        self._training: dict[str, dict[str, bool]] = {}

    # ── Registration ──────────────────────────────────────────────────

    def register_type(
        self,
        cap: ProviderCapability,
        factory: ProviderFactory,
        *,
        readiness: ReadinessProbe | None = None,
        passes_on: PassesOnProbe | None = None,
        trains_on_inputs: Mapping[str, bool] | None = None,
    ) -> None:
        """Register a provider type with its capability descriptor and factory.

        ``readiness`` is the type's optional answer to "can this entry serve right now?" — see
        :data:`ReadinessProbe` and :meth:`not_ready`. ``passes_on`` is its optional answer to
        "is this model answered on another machine?" — see :data:`PassesOnProbe` and
        :meth:`passes_on`. ``trains_on_inputs`` is, for a type registered without a branded spec,
        whether its vendor may train on what is sent to a model, ``{model_pattern: bool}`` as
        ``BrandedProviderSpec.trains_on_inputs`` declares it (``llm/model_facts`` reads it).

        Raises :class:`ProviderResolutionError` if the type is already
        registered; silent overwrite would mask accidental double
        registration during package import. A type an app's code registered is taken back
        when the app is unloaded (:mod:`personalclaw.app_code`), so its next version
        registers it afresh.
        """
        type_ = cap.type
        if type_ in self._factories:
            raise ProviderResolutionError(f"provider type {type_!r} is already registered")
        self._factories[type_] = factory
        self._capabilities[type_] = cap
        if readiness is not None:
            self._readiness[type_] = readiness
        if passes_on is not None:
            self._passes_on[type_] = passes_on
        if trains_on_inputs:
            self._training[type_] = {str(k): bool(v) for k, v in trains_on_inputs.items()}
        owner = app_code.owned()
        if owner is not None:
            self._type_owners[type_] = owner
        else:
            self._type_owners.pop(type_, None)
        app_code.keep(lambda: self._forget_type(type_, factory))
        logger.debug(
            "registered provider type %r with capabilities %s",
            type_,
            sorted(c.value for c in cap.capabilities),
        )

    def held(self, type_: str, *, kind: str) -> str:
        """Why an app's ``type_`` does not serve *kind* now (``chat``, ``stt``, ``image_gen``),
        or ``""`` when it does or no app registered it (#3843, :func:`app_code.held`)."""
        return app_code.held(self._type_owners.get(type_), kind=kind, provider_type=type_)

    def _forget_type(self, type_: str, factory: ProviderFactory) -> None:
        """Drop ``type_`` if ``factory`` is still what builds it."""
        if self._factories.get(type_) is factory:
            del self._factories[type_]
            self._type_owners.pop(type_, None)
            self._capabilities.pop(type_, None)
            self._readiness.pop(type_, None)
            self._passes_on.pop(type_, None)
            self._training.pop(type_, None)

    def declared_training(self, type_: str) -> dict[str, bool]:
        """The training declaration *type_* was registered with (``register_type(...,
        trains_on_inputs=)``), ``{}`` for none. Read only by ``llm/model_facts``."""
        return dict(self._training.get(type_, {}))

    def register_catalog(self, type_: str, factory: "CatalogFactory") -> None:
        """Register a provider type's optional CATALOG factory (discovery/management).

        The catalog axis is independent of the inference type registration: a
        provider may register a catalog without a type (unusual) or a type without
        a catalog (it simply has no discovery). Last registration wins — unlike
        register_type this is NOT strict about duplicates, so a module reload in
        tests (or re-enabling an app) re-registers cleanly.
        """
        self._catalog_factories[type_] = factory
        owner = app_code.owned()
        if owner is not None:
            self._catalog_owners[type_] = owner
        else:
            self._catalog_owners.pop(type_, None)
        app_code.keep(lambda: self._forget_catalog(type_, factory))
        logger.debug("registered catalog factory for provider type %r", type_)

    def _forget_catalog(self, type_: str, factory: "CatalogFactory") -> None:
        if self._catalog_factories.get(type_) is factory:
            del self._catalog_factories[type_]
            self._catalog_owners.pop(type_, None)

    def catalog_of(self, type_: str) -> "CatalogFactory | None":
        """Return the catalog factory registered for ``type_``, or ``None``.

        Fail-soft by contract: an unregistered type (its app not loaded, or a
        provider with no discovery) yields ``None`` — callers treat that as "no
        catalog" (empty model list / management-unsupported), never an error. So does
        a type whose app's chat capability is not running (#3843).
        """
        if app_code.held(self._catalog_owners.get(type_), kind="chat", provider_type=type_):
            return None
        return self._catalog_factories.get(type_)

    def register_entry(self, entry: ProviderEntry) -> None:
        """Register a configured Provider_Entry by name.

        If the provider's type is already registered, validates capabilities.
        If the type ISN'T registered yet (the app that owns it
        may load after sync_entries_from_config in some boot paths), the entry
        is still stored — the type will be available by inference time. A
        duplicate name is a no-op (idempotent).
        """
        if entry.name in self._entries:
            return  # idempotent

        if entry.type in self._capabilities:
            cap = self._capabilities[entry.type]
            if not entry.declared_capabilities.issubset(cap.capabilities):
                offending = sorted(c.value for c in entry.declared_capabilities - cap.capabilities)
                raise ProviderResolutionError(
                    f"provider entry {entry.name!r} declares capabilities "
                    f"{offending} not supported by type {entry.type!r}"
                )
        else:
            logger.debug(
                "register_entry: type %r not yet registered for %r; storing entry anyway",
                entry.type,
                entry.name,
            )

        self._entries[entry.name] = entry
        logger.debug(
            "registered provider entry %r (type=%s, model=%s)", entry.name, entry.type, entry.model
        )

    # ── Lookup ────────────────────────────────────────────────────────

    def unregister_entry(self, name: str) -> None:
        """Remove a provider entry by name. No-op if not found."""
        self._entries.pop(name, None)

    def list_entries(self) -> list[ProviderEntry]:
        """Return all registered entries in insertion order."""
        return list(self._entries.values())

    def get_entry(self, name: str) -> ProviderEntry:
        """Return the entry registered under ``name``.

        Raises :class:`ProviderResolutionError` if ``name`` is unknown.
        """
        try:
            return self._entries[name]
        except KeyError as exc:
            raise ProviderResolutionError(
                f"unknown provider entry {name!r}; " f"known entries: {sorted(self._entries)}"
            ) from exc

    def not_ready(self, entry: ProviderEntry, *, implicit: bool) -> tuple[str, str] | None:
        """Why ``entry`` cannot serve a turn right now as ``(why, fix)``, or ``None`` if it can.

        The ONE readiness answer every consumer reads — the no-instantiate probe behind
        onboarding's ``needs_model`` and the degraded-mode chip, the resolver's candidate walk,
        the resolution error's diagnosis and the chat model list — so no two surfaces can
        disagree about whether a model exists. It exists because a BUILD is not that answer: a
        type whose model has not been downloaded yet constructs a provider perfectly well and
        fails on the first turn, so "the provider built" read as "you're ready" for a home with
        no model at all.

        Fail-OPEN on a probe that raises: the probe is a refinement over "the entry exists",
        and a defect in one app's probe must not take chat away from a home whose model is
        fine. The fault is logged loudly rather than swallowed, because an app whose probe
        always raises would otherwise read as ready forever with nothing saying why.
        """
        probe = self._readiness.get(entry.type)
        if probe is None:
            return None
        try:
            verdict = probe(entry, implicit=implicit)
        except Exception:  # noqa: BLE001 — a broken probe must not look like a missing model
            logger.warning(
                "readiness probe for provider type %r raised; treating %r as ready",
                entry.type,
                entry.name,
                exc_info=True,
            )
            return None
        if not verdict:
            return None
        why, fix = verdict
        return str(why), str(fix)

    def passes_on(self, entry: ProviderEntry, model: str) -> bool:
        """Whether *entry*'s type says a request for *model* through it is answered on another
        machine (:data:`PassesOnProbe`); ``False`` for a type that registered no probe.

        Fail-CLOSED on a probe that raises, the opposite of :meth:`not_ready`: this answer is what
        makes a call a free one under the spend caps and its prompt one the outbound scan only
        warns about, and a model its type cannot place gets neither. Logged loudly, so a probe
        that always raises does not read as every model being remote with nothing saying why.
        """
        probe = self._passes_on.get(entry.type)
        if probe is None:
            return False
        try:
            return bool(probe(entry, model))
        except Exception:  # noqa: BLE001 — a model nothing can place is not taken to run here
            logger.warning(
                "pass-on probe for provider type %r raised; treating %r on %r as answered "
                "elsewhere",
                entry.type,
                model,
                entry.name,
                exc_info=True,
            )
            return True

    def capability_of(self, type_: str) -> ProviderCapability:
        """Return the :class:`ProviderCapability` for ``type_``.

        Raises :class:`ProviderResolutionError` if ``type_`` was never
        registered.
        """
        try:
            return self._capabilities[type_]
        except KeyError as exc:
            raise ProviderResolutionError(
                f"unknown provider type {type_!r}; " f"known types: {sorted(self._capabilities)}"
            ) from exc

    # ── Factory invocation ────────────────────────────────────────────

    def build(
        self,
        name: str,
        *,
        session_key: str | None = None,
        **kwargs: object,
    ) -> ModelProvider:
        """Instantiate the entry by name via the registered factory.

        The factory is invoked with ``entry=entry``, ``session_key=session_key``
        and any additional keyword arguments. The
        factory is expected to return an :class:`ModelProvider` whose
        declared capability set is a superset of
        ``entry.declared_capabilities``; the registry trusts factories
        registered at import time and does not re-validate the returned
        instance.

        Raises :class:`ProviderResolutionError` for an unknown name,
        and for an entry whose TYPE no loaded app has registered — an
        entry is stored before its type exists on some boot paths (see :meth:`register_entry`),
        so building one early is a resolution failure, not a ``KeyError`` from a dict lookup.
        """
        entry = self.get_entry(name)
        factory = self._factories.get(entry.type)
        if factory is None:
            raise ProviderResolutionError(
                f"provider entry {name!r} is type {entry.type!r}, which no loaded app provides; "
                f"known types: {sorted(self._factories)}"
            )
        # An app's type builds only while the capability serving it runs (#3843).
        held = self.held(entry.type, kind="chat")
        if held:
            raise ProviderResolutionError(
                f"provider entry {name!r} is type {entry.type!r}, which its app does not run "
                f"now: {held}"
            )
        return factory(entry=entry, session_key=session_key, **kwargs)

    def build_catalog(self, entry: ProviderEntry) -> "ModelCatalog | None":
        """Build the discovery/management catalog for ``entry``, or ``None``.

        Resolves the catalog factory registered for ``entry.type`` (via
        :meth:`register_catalog`) and invokes it with the entry's stored options +
        its own model (:attr:`ProviderEntry.own_model`) — NO live session is opened (this is
        the discovery axis, not inference). Fail-soft: a type with no catalog registered, or a
        factory that raises, yields ``None`` so the caller degrades to "no discovery" rather
        than erroring. Unlike :meth:`build` this takes the entry directly (discovery
        handlers already hold it) and never raises for an unknown type.
        """
        factory = self.catalog_of(entry.type)
        if factory is None:
            return None
        try:
            return factory(_catalog_options(entry), model=entry.own_model)
        except Exception:  # noqa: BLE001 — a catalog build never breaks a hot GET
            logger.debug("catalog factory for type %r failed", entry.type, exc_info=True)
            return None


def _catalog_options(entry: ProviderEntry) -> dict[str, object]:
    """The options a catalog is built from: the entry's, plus the key its ``credential`` names.

    A catalog factory takes options, not the entry, so an entry that authenticates with a
    credential stored by name (``credential``, from Settings → Secrets) reached Test connection
    and model discovery with no key at all, while a chat turn built through :meth:`build` had it.
    The named key is handed over as ``api_key``, the option every catalog reads its key from; an
    ``api_key`` the entry holds itself wins, as it does in the factories.
    """
    options = dict(entry.options or {})
    if entry.credential and not options.get("api_key"):
        from personalclaw.config.loader import config_dir
        from personalclaw.llm.credentials import CredentialStore

        try:
            options["api_key"] = CredentialStore(config_dir()).resolve(entry.credential).secret
        except KeyError:
            pass  # not stored (or an owned key): the catalog reports the missing key, truly
    return options


# ── Module-level default registry singleton ──────────────────────────────
#
# Concrete provider modules register their type with the default registry on
# module import (see e.g. ``providers/openai.py``). Without a singleton, every
# such module would need to be passed a registry instance, which does not work
# for import-time side effects.
#
# Tests that need an isolated registry construct their own ``ProviderRegistry()``;
# the default singleton is independent of those instances and harmless.

_default_registry: ProviderRegistry | None = None


def get_default_registry() -> ProviderRegistry:
    """Return the process-wide default :class:`ProviderRegistry`.

    Lazily creates the singleton on first call. Provider modules call
    ``get_default_registry().register_type(...)`` at import time so that
    ``import personalclaw.llm`` is sufficient to wire the type into the
    registry without the SDK side-effect of the provider module itself.
    """
    global _default_registry
    if _default_registry is None:
        _default_registry = ProviderRegistry()
    return _default_registry


def set_default_registry(registry: ProviderRegistry) -> None:
    """Replace the default registry.

    Intended for tests that need to swap in a freshly-built registry while
    still exercising provider modules' ``register_type`` side effects via
    ``importlib.reload``.
    """
    global _default_registry
    _default_registry = registry


def reset_default_registry() -> None:
    """Clear the default registry singleton.

    The next call to :func:`get_default_registry` will create a new empty
    instance. Intended for tests only.
    """
    global _default_registry
    _default_registry = None


def _entry_and_capability(name: str) -> tuple[ProviderEntry | None, ProviderCapability | None]:
    """The configured entry named *name* and its type's declaration: ``(None, None)`` for a name
    no configured entry has, and ``(entry, None)`` for an entry whose type is not registered."""
    key = str(name or "").strip()
    if not key:
        return None, None
    registry = get_default_registry()
    try:
        entry = registry.get_entry(key)
    except ProviderResolutionError:
        return None, None
    try:
        return entry, registry.capability_of(entry.type)
    except ProviderResolutionError:
        return entry, None


def _endpoint_here(entry: ProviderEntry, capability: ProviderCapability | None) -> bool:
    """Whether the endpoint *entry* sends to is on this machine (``net.guard``): the one it
    names (:attr:`ProviderEntry.endpoint`), else the default its type declares
    (:attr:`ProviderCapability.default_endpoint`), which is where an entry that names none
    sends. An entry with no endpoint either way sends nowhere this can see: not here."""
    from personalclaw.net.guard import reaches_this_machine

    endpoint = _endpoint_of(entry, capability)
    return bool(endpoint) and reaches_this_machine(endpoint)


def _endpoint_of(entry: ProviderEntry, capability: ProviderCapability | None) -> str:
    """The endpoint *entry* sends to: the one it names, else its type's default; ``""`` for none."""
    endpoint = entry.endpoint
    if not endpoint and capability is not None:
        endpoint = capability.default_endpoint.strip()
    return endpoint or ""


def served_on_this_machine(name: str, model: str) -> bool:
    """Whether the model *model*, served through the provider entry named *name*, runs on this
    machine.

    THE one answer to "does this model run here", asked wherever being wrong towards "yes" costs
    money or privacy: the rate table's free local tier (``routing.rates``), and so the spend caps
    and the usage rows priced by it; the router's local-first ordering and its ``Always local``
    pin (``routing.policy``); the spend guard's outbound scan, which it relaxes only for a prompt
    that never leaves the machine (``guardrails.model_call``); the queue calls to a model on this
    machine take turns in (:func:`model_server_here`); and the Models page, which judges only such
    a model against this machine's memory. Asked per model, because one server can answer some
    of its models itself and pass others on. What the entry's type does with a request, where the
    entry sends it, and what the type says about the model decide it together, never what the
    provider is called: a model server of any kind can run on another machine, and one there can
    be billed for, and its prompts leave this one; and an endpoint on this machine is not proof
    that the model runs here, because a proxy on this machine can answer for a paid cloud API.

    So local means the entry's type runs its model inside the gateway's own process
    (:attr:`ProviderCapability.in_process`), or the type runs the models it serves where its
    endpoint is (:attr:`ProviderCapability.hosts_model`), the endpoint the entry sends to is on
    this machine, and the type does not say it passes *model* on to another machine
    (:meth:`ProviderRegistry.passes_on`: a model an Ollama answers from its cloud). An entry of a
    type that passes requests on (an OpenAI-compatible endpoint), an entry with no endpoint either
    way, an endpoint anywhere else, a model its server answers from elsewhere, and an entry whose
    type is not registered (its app is not installed, so nothing says what serves it) are not
    local.

    A name no configured entry has may be a use-case engine an app registered (speech, embedding,
    image): it is local by the same rule, from what the engine declares
    (:func:`personalclaw.providers.engines.named_runs_here`), and a name nothing registered is not.
    """
    entry, capability = _entry_and_capability(name)
    if entry is None:
        from personalclaw.providers.engines import named_runs_here

        return named_runs_here(name)
    if capability is None:
        return False
    if capability.in_process:
        return True
    return (
        capability.hosts_model
        and _endpoint_here(entry, capability)
        and not get_default_registry().passes_on(entry, model)
    )


def sends_to_this_machine(name: str) -> bool:
    """Whether every request the provider entry named *name* makes goes to this machine: its type
    runs its model inside the gateway's own process, or the endpoint it sends to is here.

    Not whether the model runs here (:func:`served_on_this_machine` answers that, and an endpoint
    here may be a proxy for a service anywhere). Asked where taking a model as one this machine
    runs is the cheap mistake and the other way round is the costly one: the compaction
    estimate's served window (a runtime here serves a small one, and a history estimated against a
    cloud model's window never compacts before it overflows) and a code loop's worker pool (calls
    sent at once to one machine's model queue behind each other). An entry whose type is not
    registered is answered by the endpoint it names alone.
    """
    entry, capability = _entry_and_capability(name)
    if entry is None:
        return False
    if capability is not None and capability.in_process:
        return True
    return _endpoint_here(entry, capability)


def model_server_here(name: str, model: str) -> str:
    """The server on this machine that runs *model* for the provider entry named *name*, as one
    name, or ``""`` when :func:`sends_to_this_machine` says the entry's requests go elsewhere or
    the server passes *model* on to another machine (:meth:`ProviderRegistry.passes_on`), so
    nothing here is busy with it.

    Its endpoint, so two entries for one server (a chat instance and a background instance of the
    same local runtime) name the same one, or ``in-process:<entry>`` for a type that runs its models
    inside the gateway's own process. The local-model queue reads it to know a model runs here
    (``guardrails.local_queue.queue_key``), and calls to one model here take turns, whichever
    entry sends them.
    """
    entry, capability = _entry_and_capability(name)
    if entry is None:
        return ""
    if capability is not None and capability.in_process:
        return f"in-process:{entry.name}"
    if not _endpoint_here(entry, capability) or get_default_registry().passes_on(entry, model):
        return ""
    return _endpoint_of(entry, capability).strip().rstrip("/").lower()


# Config-type → base-registry-type aliases. EMPTY after the model-provider-as-app
# migration (Phase B): every provider type — the two generic protocols
# (``openai_compatible``/``anthropic_compatible``) AND every branded provider
# (together/groq/deepseek/mistral/google/…, each its own app) — now registers its OWN
# type, so a config ``type`` maps to itself. Kept as an (empty) single source of truth
# in case a future provider needs an alias; ``canonical_provider_type`` is the one call
# site.
#
# 🪤 This used to say the two generic protocol apps were "installed by default". They are
# not, and never were: neither ships under ``apps/native/`` and there is no default-install
# list — both declare ``openai>=1.0`` / ``anthropic>=0.20``, which ``seed_builtin_apps()``
# would silently skip because it never calls ``_install_python_deps()``. Exactly ONE model
# provider is installed by default, ``ollama-models``, and it qualifies precisely because it
# declares no dependencies. Either way this map stays empty:
# a bundled app registers its own type through the same SDK seam a Store install uses.
_CONFIG_TYPE_MAP: dict[str, str] = {}


def canonical_provider_type(ptype: str) -> str:
    """Return the base registry type for a config.json provider ``type``.

    Now an identity map (see ``_CONFIG_TYPE_MAP``): each provider type is registered
    by its own app, so there are no aliases to collapse. Retained as the single hook
    the config sync + create handler + discovery handlers all route through, so a
    future alias only needs adding to ``_CONFIG_TYPE_MAP``."""
    return _CONFIG_TYPE_MAP.get(ptype, ptype)


# ── Offline scripted provider ────────────────────────────────────────────────
#
# The one model type core registers for itself. Every other type is registered by
# its own installed app (``sdk/provider_helpers.py``), and that is precisely why
# this one cannot be: the browser gate's ``GATEWAY_COMMAND`` boots a temp home
# whose config.json carries only a user name — no app is installed, and core CI
# never checks out the apps repo — so a scripted provider registered by an app
# would be unreachable from the gate it exists to serve.
#
# Registered ONLY under an explicit env opt-in. With the opt-in absent nothing
# here runs: the type is absent from ``_factories``/``_capabilities``,
# ``capability_of("scripted")`` raises exactly as it does for any unknown type, no
# entry is synthesized, and a real home is untouched.

SCRIPTED_PROVIDER_TYPE = "scripted"

SCRIPTED_PROVIDER_ENV = "PERSONALCLAW_SCRIPTED_MODEL_SCRIPT"
"""Env opt-in: the path of the script JSON the fixture replays.

The SAME variable ``ScriptedProvider`` itself requires — it refuses to construct
without it — so there is exactly ONE switch for the pair, and a registered type
can never outlive a constructible provider.
"""

SCRIPTED_PROVIDER_ENTRY_NAME = "Scripted"

SCRIPTED_PROVIDER_MODEL = "scripted-1"

SCRIPTED_PROVIDER_CAPABILITY = ProviderCapability(
    type=SCRIPTED_PROVIDER_TYPE,
    # The HONEST MINIMUM, asserted as an EQUALITY by
    # tests/test_scripted_provider_binding.py so a later widening reds rather than
    # sliding in.
    #
    # * CHAT — the gateway must complete a scripted chat turn, and
    #   ``chat`` is the capability ``resolve_provider_for_use_case`` matches on.
    # * CODE_TOOLS — the fixture's declared job includes tool-call emission (the
    #   change text), and the native loop only offers tool schemas to a type that
    #   declares it.
    #
    # Deliberately NOT declared, because a JSON fixture cannot perform them:
    # EMBEDDING, VISION, and STREAMING / PLANNING / SUMMARIZATION / TOOL_APPROVAL —
    # a replayed string does not stream and a fixture makes no plan. Each omission
    # is load-bearing: declaring one would make this entry the implicit fallback
    # for a use case it cannot serve, which is how a test double becomes a silent
    # production wrong answer.
    capabilities=frozenset({Capability.CHAT, Capability.CODE_TOOLS}),
    supports_streaming=False,
    supports_tools=True,
    supports_embeddings=False,
    supports_vision=False,
    max_context_tokens=0,  # fixture-dependent; 0 == unknown per ProviderCapability
    notes=(
        "Deterministic offline fixture: replays the script JSON named by "
        f"{SCRIPTED_PROVIDER_ENV}. Zero network, no credential. Registered only "
        "while that variable is set; never present in a normal home."
    ),
    # It replays a file inside the gateway and sends nothing anywhere.
    in_process=True,
)


def scripted_provider_enabled() -> bool:
    """True when the scripted-provider opt-in names a script path.

    Read from the environment on every call rather than cached at import: the
    gateway sets it before startup, and a test must be able to set and clear it.
    """
    return bool(os.environ.get(SCRIPTED_PROVIDER_ENV, "").strip())


def _scripted_factory(
    *, entry: ProviderEntry, session_key: str | None = None, **kwargs: object
) -> ModelProvider:
    """Build the scripted fixture provider (the :data:`ProviderFactory` contract).

    The fixture module is imported LAZILY — as every provider construction this
    module reaches for is — so ``import personalclaw.llm.registry`` never depends
    on it and the import only happens on a path the opt-in already gated (this
    module must not import a provider at all; see the module docstring's
    Property 11 note).

    The fixture takes **no** constructor arguments — deliberately, because a
    ``script_path`` kwarg would be a hole in its env gate, and its own test pins
    ``inspect.signature`` to exactly ``["self"]``. So ``entry.model`` and any
    per-turn ``model`` override stay descriptive here: the reply text comes from
    the script file the opt-in names, not from a model id. Reading them anyway
    would imply a choice the fixture does not make.
    """
    from personalclaw.llm.scripted import ScriptedProvider

    return ScriptedProvider()


def register_scripted_provider_type() -> bool:
    """Register the ``scripted`` type plus its one bindable entry, under the opt-in.

    Returns True when the opt-in is set (the type and entry are now present),
    False when it is absent — in which case NOTHING is touched. Idempotent, so it
    is safe on every call of :func:`sync_entries_from_config`: ``register_type``
    is strict about duplicates by design, so the repeat-call tolerance belongs
    here rather than there, and ``register_entry`` is already a no-op on a
    duplicate name.

    The entry carries ``credential=None`` — the whole point of a fixture that runs
    with no credentials present. That exemption is a LITERAL on this one entry and
    is scoped to this type alone: no other type reaches it, and every
    config-derived entry below keeps its own ``credential`` verbatim, so a real
    provider still refuses to build without one.

    Registered BEFORE the config-derived entries so it wins the implicit
    first-entry-declaring-the-capability fallback — under an explicit opt-in the
    fixture is what the caller asked for.
    """
    if not scripted_provider_enabled():
        return False

    registry = get_default_registry()
    try:
        registry.register_type(SCRIPTED_PROVIDER_CAPABILITY, _scripted_factory)
    except ProviderResolutionError:
        logger.debug("scripted provider type already registered with default registry")
    registry.register_entry(
        ProviderEntry(
            name=SCRIPTED_PROVIDER_ENTRY_NAME,
            type=SCRIPTED_PROVIDER_TYPE,
            model=SCRIPTED_PROVIDER_MODEL,
            options={},
            credential=None,  # scoped to THIS type alone — see the docstring
            declared_capabilities=SCRIPTED_PROVIDER_CAPABILITY.capabilities,
        )
    )
    logger.info(
        "Scripted offline provider registered as %r (%s is set)",
        SCRIPTED_PROVIDER_ENTRY_NAME,
        SCRIPTED_PROVIDER_ENV,
    )
    return True


def sync_entries_from_config() -> int:
    """Register every ``config.json`` ``providers[]`` entry into the default registry.

    Provider entries are persisted to ``config.json`` by the create/update
    handlers, but on a fresh process start nothing replays them into the
    in-memory :class:`ProviderRegistry` — so a configured provider is invisible
    to ``resolve_provider_for_use_case`` (chat can't find a model) until it is
    re-created via the API. This idempotent sync, called at gateway startup,
    closes that gap. Returns the number of entries registered.

    Provider TYPES (openai/anthropic/vllm/bedrock/ollama/…) are registered by
    their standalone apps when the app loader loads them (before this sync in the
    startup order); and every ``capability_of`` caller falls back to the entry's own
    manifest-``declared_capabilities`` when a type isn't registered, so a not-yet-loaded
    provider app degrades gracefully rather than failing this sync.
    """
    # The scripted offline fixture, when its env opt-in is set. It belongs HERE and
    # not in the config loop because it must appear even when config.json has no
    # ``providers[]`` at all — which is exactly the browser gate's home (a config
    # carrying only a user name) — and because this is the startup path that runs
    # before chat can resolve anything (dashboard/server.py boot). Counted in the
    # return value because it IS an entry registered. No-op without the opt-in.
    count = 1 if register_scripted_provider_type() else 0

    import json

    try:
        from personalclaw.config.loader import config_path
    except Exception:  # pragma: no cover - defensive
        logger.debug("sync_entries_from_config: imports failed", exc_info=True)
        return count

    path = config_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except Exception:
        logger.debug("sync_entries_from_config: cannot read %s", path, exc_info=True)
        return count

    providers = data.get("providers") or []
    if not isinstance(providers, list):
        return count

    for p in providers:
        if isinstance(p, dict) and register_config_record(p):
            count += 1
    if count:
        logger.info(
            "Registered %d provider entr%s from config", count, "y" if count == 1 else "ies"
        )
    return count


def register_config_record(record: dict[str, Any]) -> bool:
    """Register ONE ``config.json`` ``providers[]`` record, as stored, into the default registry.

    The one way a stored record becomes an entry: the boot sync walks every record through it,
    and the Add-instance handler hands it the record it has just written. That handler used to
    build its entry from the REQUEST's options instead, so a ``{{secret:…}}`` reference typed into
    a new provider was registered as literal text — "Test connection" sent it as the key — and a
    pasted key kept the whitespace the store strips, until the next restart replayed the file.

    Returns whether an entry was registered. A record with no name or type, a name already
    registered, or options that name another owner's credential register nothing.
    """
    registry = get_default_registry()
    name = str(record.get("name") or "").strip()
    ptype = str(record.get("type") or "").strip()
    if not name or not ptype or name in registry._entries:  # noqa: SLF001 - same module
        return False
    registry_type = canonical_provider_type(ptype)
    try:
        cap = registry.capability_of(registry_type)
    except Exception:
        # Type not yet registered (app loads after sync on some boot paths).
        # Still register the entry with an empty capability set — the entry
        # becomes resolvable by name (chat resolution uses it), and the type
        # will be available by the time inference runs.
        cap = None
        logger.debug(
            "register_config_record: type %r not registered yet for %r; registering entry anyway",
            ptype,
            name,
        )
    # LOGICAL options: a secret field on disk is a `{{secret:…}}` reference into the
    # credential store, and the provider factory reads the value, not the pointer — the
    # value of a key this record's owner holds, and no other (`secret_refs.resolve`).
    from personalclaw.config.secret_refs import (
        ForeignSecretReference,
        provider_owner,
    )
    from personalclaw.config.secret_refs import resolve as _resolve_secrets

    try:
        options = _resolve_secrets(record.get("options") or {}, owner=provider_owner(name))
    except ForeignSecretReference as exc:
        logger.warning("register_config_record: provider %r not registered: %s", name, exc)
        return False
    if ptype != registry_type:
        options["_original_type"] = ptype
    try:
        registry.register_entry(
            ProviderEntry(
                name=name,
                type=registry_type,
                model=str(record.get("model") or ""),
                options=options,
                credential=record.get("credential"),
                declared_capabilities=cap.capabilities if cap else frozenset(),
            )
        )
    except ProviderResolutionError:
        logger.debug("register_config_record: skip %r (already/invalid)", name)
        return False
    return True
