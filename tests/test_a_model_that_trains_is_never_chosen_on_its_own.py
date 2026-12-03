"""PersonalClaw never picks, for the owner, a model whose vendor may train on what is sent to it.

Two places choose a model the owner did not name. The router reorders a use case's bindings, and
its own stages (the heuristic and the learned order) rank such a model after every other one, so
a cost-aware or local-first order never puts it first; the owner's pin and a recorded table order
are the owner's, and stay as they were. A use case bound to nothing takes the first ready entry
naming a model of its own, and that walk passes over such an entry, so the bridge refuses when
nothing else is left. A model the owner bound stays their choice: nothing here drops a binding.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from training_facts_home import install

from personalclaw.llm.capabilities import Capability
from personalclaw.providers import provider_bridge
from personalclaw.routing import policy

pytestmark = [pytest.mark.security, pytest.mark.quick]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("personalclaw.config.config_dir", lambda: tmp_path)
    return tmp_path


def _enable(monkeypatch: pytest.MonkeyPatch, mode: str = "heuristic", pin: str = "") -> None:
    monkeypatch.setattr(policy, "master_enabled", lambda: True)
    settings = {policy.MODE_KEY: mode}
    if pin:
        settings[policy.PIN_KEY] = pin
    monkeypatch.setattr(policy, "_settings_for", lambda _uc: dict(settings))


@pytest.fixture
def refs(home, monkeypatch):
    return install(monkeypatch)[1]


# ── the router's own stages ────────────────────────────────────────────────────


@pytest.mark.parametrize("query_class", ["short_chat", "code", "extract_structured", ""])
def test_the_heuristic_ranks_a_model_that_trains_after_every_other(refs, monkeypatch, query_class):
    _enable(monkeypatch)
    bound = [refs.trains, refs.not_declared, refs.self_declared, refs.on_this_machine]

    out = policy.route_refs("chat", query_class, bound)

    assert sorted(out) == sorted(bound)  # a permutation: nothing is dropped
    assert out[-2:] == [refs.trains, refs.self_declared]  # in the order they were bound
    assert out[0] == refs.on_this_machine  # local-first still leads


def test_a_vendor_model_that_trains_goes_after_one_its_app_says_nothing_of(refs, monkeypatch):
    """Not declared is not "does not train", and it is not "trains" either: only a model its app
    says may be trained on is demoted."""
    _enable(monkeypatch)
    out = policy.route_refs("chat", "short_chat", [refs.trains, refs.not_declared])
    assert out == [refs.not_declared, refs.trains]


def test_the_learned_order_ranks_a_model_that_trains_last_and_keeps_the_rest_of_its_order(
    refs, monkeypatch
):
    _enable(monkeypatch, mode="learned")
    bound = [refs.not_declared, refs.on_this_machine, refs.trains]
    learned = [refs.trains, refs.on_this_machine, refs.not_declared]
    monkeypatch.setattr(policy, "_learned_order", lambda ordered, *_a, **_k: list(learned))

    out = policy.route_refs("chat", "short_chat", bound)

    assert out == [refs.on_this_machine, refs.not_declared, refs.trains]


def test_the_owners_pin_is_theirs(refs, monkeypatch):
    _enable(monkeypatch, pin=refs.trains)
    out = policy.route_refs("chat", "short_chat", [refs.not_declared, refs.trains])
    assert out == [refs.trains, refs.not_declared]


def test_a_recorded_table_order_is_the_owners(refs, monkeypatch):
    _enable(monkeypatch)
    monkeypatch.setattr(policy, "table_order", lambda *_a, **_k: [refs.trains, refs.not_declared])
    out = policy.route_refs("chat", "short_chat", [refs.not_declared, refs.trains])
    assert out == [refs.trains, refs.not_declared]


def test_routing_off_leaves_the_bound_order_as_it_is(refs, monkeypatch):
    _enable(monkeypatch, mode="off")
    bound = [refs.trains, refs.not_declared]
    assert policy.route_refs("chat", "short_chat", bound) == bound


# ── a use case bound to nothing ────────────────────────────────────────────────


def _walk(registry) -> list[str]:
    candidates = provider_bridge._implicit_candidates(
        registry, Capability.CHAT, skip_agent_runtimes=True
    )
    return [e.name for e in candidates]


def test_the_unbound_walk_passes_over_an_entry_whose_model_trains(home, monkeypatch):
    registry, _refs = install(monkeypatch)
    assert _walk(registry) == ["desk", "quiet"]


def test_the_bridge_refuses_when_only_a_model_that_trains_could_answer(home, monkeypatch):
    registry, _refs = install(monkeypatch)
    for name in ("desk", "quiet"):
        del registry._entries[name]

    assert _walk(registry) == []
    assert provider_bridge.can_resolve_use_case("chat") is False
    assert provider_bridge.serving_entry("chat") is None


def test_with_another_model_left_the_bridge_serves_that_one(home, monkeypatch):
    registry, _refs = install(monkeypatch)
    del registry._entries["desk"]

    assert provider_bridge.can_resolve_use_case("chat") is True
    assert provider_bridge.serving_entry("chat").name == "quiet"
