"""Effective-rate resolution — ``routing/rates.py``.

The precedence (overlay > local > app default > builtin > absent) is the whole contract, so each
tier is asserted at its boundary AND the absent case is asserted to be ``None`` — a fabricated
0.0 would report an unpriced cloud model as free, the one wrong answer a spend meter must never
give. Every test passes an explicit ``home`` (or monkeypatches ``config_dir``); nothing here may
touch the real ``~/.personalclaw``.

The local tier is decided by what serves a provider entry and where its endpoint is: a type that
runs its models where its endpoint is (the bundled Ollama app's) at an endpoint on this machine.
It was decided by the entry's NAME (anything spelled like a local engine, ``ollama`` among them),
so an Ollama on another machine priced as a free local model: its turns read "ran locally at $0"
and the router ranked it cheapest. The entries here are registered with the endpoint they are
configured with, the way ``config.json`` gives them to the gateway.
"""

from __future__ import annotations

import json

import pytest

import personalclaw.sdk.model  # noqa: F401 — ensure package import order (sdk.model first)
from personalclaw.llm.registry import ProviderEntry, get_default_registry, served_on_this_machine
from personalclaw.routing import rates as rates_mod
from personalclaw.routing.rates import (
    CallPrice,
    ModelRate,
    load_overlay,
    price_call,
    rate_for,
    save_overlay,
)
from personalclaw.sdk.provider_helpers import BrandedProviderSpec

pytestmark = pytest.mark.quick


#: A model no tier prices, so what answers for it is the local tier or nothing.
_UNPRICED = "qwen3:8b"

#: Where a model server on another machine is (the documentation name, address and prefix).
_ELSEWHERE = [
    "http://gpu.example.test:11434",
    "http://192.0.2.10:11434",
    "http://[2001:db8::1]:11434",
    # A LAN address is another machine too, even one the owner runs.
    "http://10.0.0.5:11434",
]

#: This machine, as an endpoint can name it.
_HERE = [
    "http://localhost:11434",
    "http://127.0.0.1:11434",
    "http://[::1]:11434",
    "http://0.0.0.0:8000",
]


def _configured(name: str, provider_type: str = "ollama", **options: object) -> str:
    """Register the provider entry *name* with *options*, as the config sync does; conftest drops
    it after the test."""
    get_default_registry().register_entry(
        ProviderEntry(name=name, type=provider_type, model="", options=dict(options))
    )
    return name


@pytest.fixture(autouse=True)
def _ollama_is_installed(ollama_app):
    """The ``ollama`` entries here are of the bundled Ollama app's type, as a gateway has it."""


@pytest.fixture(autouse=True)
def _clear_rate_caches():
    """The overlay memo is process-global (stat-keyed); reset it so one test's tmp home can't
    answer another's lookup."""
    rates_mod._overlay_cache = None
    yield
    rates_mod._overlay_cache = None


@pytest.fixture
def registered_pricing(monkeypatch):
    """Register an app-declared pricing map for a provider type, isolated per test."""

    def _register(provider_type: str, pricing: dict[str, dict[str, float]]) -> None:
        from personalclaw.llm import branded_specs

        specs = dict(branded_specs._REGISTERED_SPECS)
        specs[provider_type] = BrandedProviderSpec(type=provider_type, pricing=pricing)
        monkeypatch.setattr(branded_specs, "_REGISTERED_SPECS", specs)

    return _register


# ── The precedence, tier by tier ─────────────────────────────────────────────────────────


def test_overlay_wins_over_app_default(tmp_path, registered_pricing):
    """Tier 1 beats tier 3: the user's correction is mightier than the app's shipped price."""
    registered_pricing("acme", {"acme-large": {"in_per_mtok": 3.0, "out_per_mtok": 15.0}})
    _configured("acme", "acme")
    save_overlay({"acme:acme-large": {"in_per_mtok": 1.0, "out_per_mtok": 2.0}}, home=tmp_path)

    rate = rate_for("acme", "acme-large", home=tmp_path)

    assert rate == ModelRate(1.0, 2.0)
    assert rate is not None and rate.source == "overlay"


def test_app_default_answers_when_no_overlay(tmp_path, registered_pricing):
    registered_pricing("acme", {"acme-large": {"in_per_mtok": 3.0, "out_per_mtok": 15.0}})
    _configured("acme", "acme")

    rate = rate_for("acme", "acme-large", home=tmp_path)

    assert rate == ModelRate(3.0, 15.0)
    assert rate is not None and rate.source == "app_default"


def test_absent_is_none_not_a_free_model(tmp_path):
    """Tier 5. Nothing prices this cloud model → ``None`` ("unknown"), never 0.0 ("free")."""
    rate = rate_for("acme", "totally-unpriced-model", home=tmp_path)

    assert rate is None
    price = price_call("acme", "totally-unpriced-model", input_tokens=10_000, home=tmp_path)
    assert price == CallPrice(0.0, False, "")


@pytest.mark.parametrize("endpoint", _HERE)
def test_a_model_server_on_this_machine_prices_zero_and_is_not_absent(tmp_path, endpoint):
    """A local provider's price is a KNOWN 0.0, distinguishable from an absent rate."""
    _configured("ollama", endpoint=endpoint)

    rate = rate_for("ollama", _UNPRICED, home=tmp_path)

    assert rate == ModelRate(0.0, 0.0)
    assert rate is not None and rate.source == "local"
    price = price_call("ollama", _UNPRICED, input_tokens=1_000_000, home=tmp_path)
    assert price == CallPrice(0.0, True, "local")


@pytest.mark.parametrize("endpoint", _ELSEWHERE)
def test_a_model_server_on_another_machine_is_not_free(tmp_path, endpoint):
    """The defect: an Ollama entry named ``ollama``, on another machine, priced 0.0 as local.
    With nothing that prices its model it is unpriced, never free."""
    _configured("ollama", endpoint=endpoint)

    assert served_on_this_machine("ollama", _UNPRICED) is False
    assert rate_for("ollama", _UNPRICED, home=tmp_path) is None
    assert not price_call("ollama", _UNPRICED, input_tokens=1_000_000, home=tmp_path).priced


def test_a_model_server_on_another_machine_prices_at_its_configured_rate(tmp_path):
    _configured("gpu-box", endpoint=_ELSEWHERE[0])
    save_overlay({"gpu-box:qwen3:8b": {"in_per_mtok": 0.2, "out_per_mtok": 0.4}}, home=tmp_path)

    rate = rate_for("gpu-box", _UNPRICED, home=tmp_path)

    assert rate == ModelRate(0.2, 0.4)
    assert rate is not None and rate.source == "overlay"


def test_a_model_server_on_another_machine_prices_at_its_declared_rate(
    tmp_path, registered_pricing
):
    registered_pricing("acme", {"acme-large": {"in_per_mtok": 3.0, "out_per_mtok": 15.0}})
    _configured("acme-lab", "acme", base_url="https://models.example.com/v1")

    rate = rate_for("acme-lab", "acme-large", home=tmp_path)

    assert rate == ModelRate(3.0, 15.0)
    assert rate is not None and rate.source == "app_default"


def test_a_name_spelled_like_a_local_engine_is_not_local_by_itself(tmp_path):
    """What a provider is called never makes it free: a name no configured entry has names no
    endpoint, and so no machine."""
    for name in ("ollama", "ollama-models", "lm-studio", "vllm", "llama.cpp"):
        assert served_on_this_machine(name, _UNPRICED) is False, name
        assert rate_for(name, _UNPRICED, home=tmp_path) is None, name


def test_an_entry_that_names_no_endpoint_is_not_local(tmp_path):
    _configured("in-process", "some-runtime")

    assert served_on_this_machine("in-process", _UNPRICED) is False
    assert rate_for("in-process", _UNPRICED, home=tmp_path) is None


def test_an_entry_is_where_its_endpoint_is_whatever_else_its_options_say(tmp_path):
    """An instance sends to its ``endpoint``, the one option every client reads; a ``base_url``
    beside it is read by none, so it cannot move where the requests go, or what they cost."""
    _configured("here", endpoint=_HERE[0], base_url=_ELSEWHERE[0])
    _configured("elsewhere", endpoint=_ELSEWHERE[0], base_url=_HERE[0])

    assert served_on_this_machine("here", _UNPRICED) is True
    assert rate_for("here", _UNPRICED, home=tmp_path) == ModelRate(0.0, 0.0)
    assert served_on_this_machine("elsewhere", _UNPRICED) is False
    assert rate_for("elsewhere", _UNPRICED, home=tmp_path) is None


def test_overlay_wins_over_local_zero(tmp_path):
    """The overlay is tier 1 — above the local rule, so a user can price local compute if they
    want to. Precedence is total, with no tier exempt from the one above it."""
    _configured("ollama", endpoint=_HERE[0])
    assert rate_for("ollama", _UNPRICED, home=tmp_path) == ModelRate(0.0, 0.0), "the local tier"
    save_overlay({"ollama:qwen3:8b": {"in_per_mtok": 0.5, "out_per_mtok": 0.5}}, home=tmp_path)

    rate = rate_for("ollama", _UNPRICED, home=tmp_path)

    assert rate == ModelRate(0.5, 0.5)
    assert rate is not None and rate.source == "overlay"


def test_builtin_table_is_the_last_tier_before_absent(tmp_path):
    """Tier 4: core's shipped ``model_pricing.json``, read through the public pricing API."""
    from personalclaw import pricing

    priced = next((m for m in pricing._PRICES if not m.startswith("_")), None)
    assert priced, "model_pricing.json has no rows — the builtin tier can't be exercised"

    rate = rate_for("some-cloud", priced, home=tmp_path)

    assert rate is not None and rate.source == "builtin"
    assert rate.in_per_mtok == pricing._PRICES[priced]["in"]


def test_app_default_beats_builtin(tmp_path, registered_pricing):
    """An installed app's own declaration outranks core's shipped table for the same model."""
    from personalclaw import pricing

    priced = next(m for m in pricing._PRICES if not m.startswith("_"))
    registered_pricing("acme", {priced: {"in_per_mtok": 999.0, "out_per_mtok": 999.0}})
    _configured("acme", "acme")

    rate = rate_for("acme", priced, home=tmp_path)

    assert rate == ModelRate(999.0, 999.0)
    assert rate is not None and rate.source == "app_default"


# ── Key matching ─────────────────────────────────────────────────────────────────────────


def test_overlay_glob_and_longest_pattern_wins(tmp_path):
    save_overlay(
        {
            "acme:*": {"in_per_mtok": 1.0, "out_per_mtok": 1.0},
            "acme:acme-large-*": {"in_per_mtok": 7.0, "out_per_mtok": 8.0},
        },
        home=tmp_path,
    )

    specific = rate_for("acme", "acme-large-2026", home=tmp_path)
    catch_all = rate_for("acme", "acme-tiny", home=tmp_path)

    assert specific == ModelRate(7.0, 8.0)
    assert catch_all == ModelRate(1.0, 1.0)


def test_overlay_bare_model_key_is_provider_agnostic(tmp_path):
    """A bare model spelling matches whatever provider serves it — the exact ref is tried first."""
    save_overlay({"acme-large": {"in_per_mtok": 4.0, "out_per_mtok": 5.0}}, home=tmp_path)

    assert rate_for("acme", "acme-large", home=tmp_path) == ModelRate(4.0, 5.0)
    assert rate_for("other", "acme-large", home=tmp_path) == ModelRate(4.0, 5.0)


def test_colon_bearing_model_ref_round_trips(tmp_path):
    """``provider:gpt-oss:20b`` — the ref joins on the FIRST colon (routing.stats.ref_of)."""
    save_overlay({"vendor:gpt-oss:20b": {"in_per_mtok": 2.0, "out_per_mtok": 3.0}}, home=tmp_path)

    assert rate_for("vendor", "gpt-oss:20b", home=tmp_path) == ModelRate(2.0, 3.0)


def test_empty_model_is_absent(tmp_path):
    assert rate_for("acme", "", home=tmp_path) is None


# ── The overlay store: editable live, fail-open when broken ──────────────────────────────


def test_editing_the_overlay_changes_the_answer_with_no_restart(tmp_path):
    """No restart-order dependency: the overlay is stat-keyed per call, never snapshotted at
    import, so a live edit lands on the very next lookup."""
    save_overlay({"acme:acme-large": {"in_per_mtok": 1.0, "out_per_mtok": 1.0}}, home=tmp_path)
    assert rate_for("acme", "acme-large", home=tmp_path) == ModelRate(1.0, 1.0)

    save_overlay({"acme:acme-large": {"in_per_mtok": 9.0, "out_per_mtok": 9.0}}, home=tmp_path)

    assert rate_for("acme", "acme-large", home=tmp_path) == ModelRate(9.0, 9.0)


def test_overlay_written_atomically_into_the_config_and_round_trips(tmp_path):
    (tmp_path / "config.json").write_text('{"timezone": "Europe/Berlin"}', encoding="utf-8")

    path = save_overlay(
        {"acme:acme-large": {"in_per_mtok": 1.5, "out_per_mtok": 2.5}}, home=tmp_path
    )

    assert path == tmp_path / "config.json"
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert on_disk["timezone"] == "Europe/Berlin"
    assert load_overlay(tmp_path) == on_disk["model_prices"]["overrides"]
    assert not list(tmp_path.glob("*.tmp*")), "the write left a temp file behind"


def test_corrupt_overlay_fails_open_to_the_app_default(tmp_path, registered_pricing, caplog):
    """A broken overlay must degrade to the next tier (log + continue), never crash a routing
    decision. This is the fail-open half of the precedence contract."""
    registered_pricing("acme", {"acme-large": {"in_per_mtok": 3.0, "out_per_mtok": 15.0}})
    _configured("acme", "acme")
    (tmp_path / "config.json").write_text("{not json at all", encoding="utf-8")

    rate = rate_for("acme", "acme-large", home=tmp_path)

    assert rate == ModelRate(3.0, 15.0)
    assert rate is not None and rate.source == "app_default"
    assert any("config.json" in r.message for r in caplog.records)


def test_overlay_missing_rates_object_fails_open(tmp_path, registered_pricing):
    registered_pricing("acme", {"acme-large": {"in_per_mtok": 3.0, "out_per_mtok": 15.0}})
    _configured("acme", "acme")
    (tmp_path / "config.json").write_text(
        '{"model_prices": {"overrides": ["acme:acme-large"]}}', encoding="utf-8"
    )

    assert rate_for("acme", "acme-large", home=tmp_path) == ModelRate(3.0, 15.0)


def test_malformed_rate_row_is_not_a_free_model(tmp_path):
    """A typo'd row (no in/out keys) is NOT a rate — it must not resolve to 0.0."""
    save_overlay({"acme:acme-large": {"input": 3.0}}, home=tmp_path)

    assert rate_for("acme", "acme-large", home=tmp_path) is None


def test_missing_overlay_reads_as_empty(tmp_path):
    assert load_overlay(tmp_path) == {}


def test_default_home_comes_from_config_dir(tmp_path, monkeypatch):
    """With no explicit home the overlay is read from ``config_dir()`` — asserted against a
    monkeypatched dir so the real home is never touched."""
    import personalclaw.config.loader as loader

    monkeypatch.setattr(loader, "config_dir", lambda: tmp_path)
    save_overlay({"acme:acme-large": {"in_per_mtok": 6.0, "out_per_mtok": 7.0}}, home=tmp_path)

    assert rate_for("acme", "acme-large") == ModelRate(6.0, 7.0)


# ── price_call: the one pricing function ─────────────────────────────────────────────────


def test_price_call_applies_the_effective_rate(tmp_path):
    save_overlay({"acme:acme-large": {"in_per_mtok": 3.0, "out_per_mtok": 15.0}}, home=tmp_path)

    price = price_call("acme", "acme-large", input_tokens=1_000, output_tokens=2_000, home=tmp_path)

    assert price.dollars == pytest.approx(0.003 + 0.030)
    assert (price.priced, price.source) == (True, "overlay")


def test_a_reported_cost_wins_over_every_rate(tmp_path):
    """The provider's own figure is a charge, where a rate is an estimate."""
    save_overlay({"acme:acme-large": {"in_per_mtok": 3.0, "out_per_mtok": 15.0}}, home=tmp_path)

    price = price_call("acme", "acme-large", input_tokens=1_000, reported_usd=0.42, home=tmp_path)

    assert price == CallPrice(0.42, True, "reported")


def test_a_rate_that_names_no_cache_rate_bills_cached_tokens_as_input(tmp_path):
    """A cache discount is the provider's to state: a row that states none bills a cached token as
    the input token it is, never as a free one."""
    save_overlay({"acme:acme-large": {"in_per_mtok": 2.0, "out_per_mtok": 8.0}}, home=tmp_path)

    price = price_call(
        "acme",
        "acme-large",
        cache_read_tokens=1_000_000,
        cache_creation_tokens=1_000_000,
        home=tmp_path,
    )

    assert price.dollars == pytest.approx(4.0)


def test_a_rate_that_names_its_cache_rates_bills_by_them(tmp_path):
    save_overlay(
        {
            "acme:acme-large": {
                "in_per_mtok": 2.0,
                "out_per_mtok": 8.0,
                "cache_read_per_mtok": 0.2,
                "cache_write_per_mtok": 2.5,
            }
        },
        home=tmp_path,
    )

    price = price_call(
        "acme",
        "acme-large",
        cache_read_tokens=1_000_000,
        cache_creation_tokens=1_000_000,
        home=tmp_path,
    )

    assert price.dollars == pytest.approx(2.7)


def test_the_builtin_tier_bills_each_bucket_as_the_shipped_table_does(tmp_path):
    """The shipped table's cache rates survive the move behind the pricing function: every bucket
    of a builtin-priced call costs what the shipped row says it does."""
    from personalclaw import pricing

    model = "claude-sonnet-4.6"
    buckets = dict(
        input_tokens=12_345,
        output_tokens=6_789,
        cache_read_tokens=100_000,
        cache_creation_tokens=20_000,
    )

    price = price_call("some-cloud", model, home=tmp_path, **buckets)

    assert price.source == "builtin"
    row = pricing._PRICES[model]
    assert price.dollars == round(
        (
            buckets["input_tokens"] * row["in"]
            + buckets["output_tokens"] * row["out"]
            + buckets["cache_read_tokens"] * row["cache_read"]
            + buckets["cache_creation_tokens"] * row["cache_write"]
        )
        / 1e6,
        6,
    )


def test_a_lookup_that_fails_is_unpriced_not_free(tmp_path, monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(rates_mod, "rate_for", _boom)

    assert price_call("acme", "acme-large", input_tokens=10, home=tmp_path) == CallPrice(
        0.0, False, ""
    )


def test_model_rate_source_is_not_part_of_equality():
    assert ModelRate(1.0, 2.0, source="overlay") == ModelRate(1.0, 2.0, source="builtin")
