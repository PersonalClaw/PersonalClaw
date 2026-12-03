"""Whether a model's vendor may train on what is sent to it is one fact, read in one place.

The app that ships a model's type declares it (``BrandedProviderSpec.trains_on_inputs``, or
``register_type(..., trains_on_inputs=)`` for a type with no branded spec), keyed by model id or
glob as its prices are, and ``llm.model_facts.trains_on_inputs`` answers it for a ref: a model
that runs on this machine sends nothing anywhere, so no vendor trains on it, whatever its app
says; else what the app declares; else not declared, which is never read as "does not train".
A lookup that fails reads not declared. The named core feature ``model-training-facts`` marks
the declaration, so an app that declares it can say so and an older core refuses the app.
"""

from __future__ import annotations

import pytest
from training_facts_home import LOCAL_TYPE, SELF_TYPE, TRAINS_TYPE, install

from personalclaw.apps.core_features import CORE_FEATURES, MODEL_TRAINING_FACTS
from personalclaw.llm import model_facts
from personalclaw.llm.branded_specs import BrandedProviderSpec
from personalclaw.llm.model_facts import TrainingFact, may_choose_unbound, trains_on_inputs

pytestmark = [pytest.mark.security, pytest.mark.quick]


@pytest.fixture
def refs(monkeypatch):
    return install(monkeypatch)[1]


def test_a_model_its_app_says_may_be_trained_on_reads_true_by_id_and_by_glob(refs):
    assert trains_on_inputs(refs.trains) == TrainingFact(True, "app")
    assert trains_on_inputs(refs.trains_glob) == TrainingFact(True, "app")


def test_the_apps_exact_id_wins_over_its_glob(refs):
    assert trains_on_inputs(refs.vendor_says_no) == TrainingFact(False, "app")


def test_a_type_registered_without_a_spec_declares_through_its_registration(refs):
    assert trains_on_inputs(refs.self_declared) == TrainingFact(True, "app")


def test_a_model_on_this_machine_is_never_trained_on_whatever_its_app_says(refs):
    assert trains_on_inputs(refs.on_this_machine) == TrainingFact(False, "this_machine")


@pytest.mark.parametrize(
    "ref",
    [
        "quiet:quiet-1",  # its app declares nothing
        "nobody:some-model",  # no entry of that name
        "acp:some-agent-cli",  # an agent CLI runs its own model: nothing says
        "vendor:",  # names no model
        "acme-large",  # names no entry
        "",
    ],
)
def test_what_nothing_declares_is_not_declared_never_false(refs, ref):
    fact = trains_on_inputs(ref)
    assert fact == TrainingFact(None, "")
    assert fact.value is not False


def test_a_lookup_that_fails_reads_not_declared(refs, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("the registry could not be read")

    monkeypatch.setattr(model_facts, "_read", broken)
    assert trains_on_inputs(refs.trains) == TrainingFact(None, "")


def test_a_model_that_trains_may_not_be_chosen_unbound_and_every_other_may(refs):
    assert may_choose_unbound(refs.trains) is False
    assert may_choose_unbound(refs.self_declared) is False
    for ref in (refs.vendor_says_no, refs.on_this_machine, refs.not_declared, "nobody:x"):
        assert may_choose_unbound(ref) is True


def test_the_registration_is_forgotten_with_its_type(monkeypatch):
    registry, refs = install(monkeypatch)
    factory = registry._factories[SELF_TYPE]
    registry._forget_type(SELF_TYPE, factory)
    assert trains_on_inputs(refs.self_declared) == TrainingFact(None, "")


def test_the_spec_round_trips_with_its_declaration():
    spec = BrandedProviderSpec(type=TRAINS_TYPE, trains_on_inputs={"acme-*": True, "a-1": False})
    data = spec.to_dict()
    assert data["trains_on_inputs"] == {"acme-*": True, "a-1": False}
    assert BrandedProviderSpec.from_dict(data) == spec
    assert BrandedProviderSpec.from_dict({"type": LOCAL_TYPE}).trains_on_inputs == {}
    assert hash(spec) == hash(BrandedProviderSpec.from_dict(data))


def test_the_declaration_is_a_named_core_feature():
    assert MODEL_TRAINING_FACTS == "model-training-facts"
    assert MODEL_TRAINING_FACTS in CORE_FEATURES


# ── the model reads carry it ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_the_bound_chains_and_the_pickers_list_carry_the_fact(refs, monkeypatch):
    import json

    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard.handlers import model_registry

    chains = {"chat": [refs.trains, refs.on_this_machine, refs.not_declared]}
    monkeypatch.setattr(model_registry, "load_active_models", lambda: chains)

    active = json.loads(
        (await model_registry.api_models_active(make_mocked_request("GET", "/"))).text
    )
    assert active["trains_on_inputs"] == {
        refs.trains: True,
        refs.on_this_machine: False,
        refs.not_declared: None,
    }
    assert active["use_cases"]["chat"] == chains["chat"]  # the chain itself is unchanged

    rows = json.loads((await model_registry.api_models_chat(make_mocked_request("GET", "/"))).text)
    assert {r["name"]: (r["trains_on_inputs"], r["trains_on_inputs_source"]) for r in rows} == {
        refs.trains: (True, "app"),
        refs.on_this_machine: (False, "this_machine"),
        refs.not_declared: (None, ""),
    }


def test_an_available_row_says_what_is_known_of_its_model(refs):
    from personalclaw.dashboard.handlers.model_registry import _say_training

    row: dict = {"id": "acme-large"}
    _say_training(row, refs.trains)
    assert row == {"id": "acme-large", "trains_on_inputs": True, "trains_on_inputs_source": "app"}
