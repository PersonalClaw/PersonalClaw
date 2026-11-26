"""A provider registry of the test's own, holding models whose apps say different things about
whether their vendor may train on what is sent to them.

Shared by the tests of the one reader (``llm.model_facts``) and of the places that read it: the
router's ordering, the walk for a use case bound to nothing, a private chat's refusal and the
model rows. Every name is invented; the endpoints are loopback or RFC 2606 hosts, and nothing is
sent anywhere.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

import personalclaw.sdk.model  # noqa: F401 — package import order (sdk.model first)
from personalclaw.llm import branded_specs
from personalclaw.llm import registry as registry_module
from personalclaw.llm.branded_specs import BrandedProviderSpec
from personalclaw.llm.capabilities import Capability, ProviderCapability
from personalclaw.llm.registry import ProviderEntry, ProviderRegistry

#: An app whose vendor may train on every model it serves, except one it names.
TRAINS_TYPE = "acme-trains"
#: A type registered without a branded spec, declaring through ``register_type``.
SELF_TYPE = "acme-self"
#: A model server on this machine whose app (wrongly, or for its cloud) declares training.
LOCAL_TYPE = "acme-local"
#: An app that says nothing.
SILENT_TYPE = "acme-silent"


@dataclass(frozen=True)
class Refs:
    """The refs of the models the home holds, by what is known about each."""

    trains: str = "vendor:acme-large"
    trains_glob: str = "vendor:acme-mini-2"
    vendor_says_no: str = "vendor:acme-private-1"
    self_declared: str = "own:any-model"
    on_this_machine: str = "desk:llama-local"
    not_declared: str = "quiet:quiet-1"


def _cap(type_: str, *, hosts_model: bool = False, endpoint: str = "") -> ProviderCapability:
    return ProviderCapability(
        type=type_,
        capabilities=frozenset({Capability.CHAT}),
        supports_streaming=True,
        supports_tools=True,
        supports_embeddings=False,
        supports_vision=False,
        max_context_tokens=0,
        hosts_model=hosts_model,
        default_endpoint=endpoint,
    )


def _factory(entry: ProviderEntry, **_kwargs: object) -> object:  # pragma: no cover - not built
    raise AssertionError("nothing in these tests builds a provider")


def install(monkeypatch: pytest.MonkeyPatch) -> tuple[ProviderRegistry, Refs]:
    """Swap in a registry of the test's own and declare each app's facts; the registry and the
    registered specs go back to what they were when the test ends."""
    registry = ProviderRegistry()
    monkeypatch.setattr(registry_module, "_default_registry", registry)
    registry.register_type(_cap(TRAINS_TYPE, endpoint="https://api.acme.example"), _factory)
    registry.register_type(
        _cap(SELF_TYPE, endpoint="https://own.acme.example"),
        _factory,
        trains_on_inputs={"*": True},
    )
    registry.register_type(
        _cap(LOCAL_TYPE, hosts_model=True, endpoint="http://127.0.0.1:11434"), _factory
    )
    registry.register_type(_cap(SILENT_TYPE, endpoint="https://quiet.acme.example"), _factory)
    monkeypatch.setitem(
        branded_specs._REGISTERED_SPECS,
        TRAINS_TYPE,
        BrandedProviderSpec(
            type=TRAINS_TYPE,
            trains_on_inputs={"acme-*": True, "acme-private-1": False},
        ),
    )
    monkeypatch.setitem(
        branded_specs._REGISTERED_SPECS,
        LOCAL_TYPE,
        BrandedProviderSpec(type=LOCAL_TYPE, trains_on_inputs={"*": True}),
    )
    monkeypatch.setitem(
        branded_specs._REGISTERED_SPECS, SILENT_TYPE, BrandedProviderSpec(type=SILENT_TYPE)
    )
    refs = Refs()
    for name, type_, model in (
        ("vendor", TRAINS_TYPE, "acme-large"),
        ("own", SELF_TYPE, "any-model"),
        ("desk", LOCAL_TYPE, "llama-local"),
        ("quiet", SILENT_TYPE, "quiet-1"),
    ):
        registry.register_entry(ProviderEntry(name=name, type=type_, model=model))
    return registry, refs
