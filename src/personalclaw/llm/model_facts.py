"""What is known about a model, read in one place: whether its vendor may train on what is sent.

An app that ships a model's type declares the fact, keyed by model pattern (a model id or a glob,
as its prices are): on its branded spec (``BrandedProviderSpec.trains_on_inputs``) or, for a type
registered without one, on the registration (``ProviderRegistry.register_type(...,
trains_on_inputs=)``). The named core feature ``model-training-facts`` marks the declaration.

:func:`trains_on_inputs` is the one reader
(``tests/rails/test_trains_on_inputs_has_one_reader_tree.py``).
The first that answers, for a ref ``"<entry>:<model>"``:

1. the model runs on this machine (``llm.registry.served_on_this_machine``, the reading that
   prices it $0): nothing sent to it leaves the machine, so no vendor trains on it, whatever its
   app says;
2. the entry's type declares it: that value;
3. else not declared, which is never read as "does not train". An agent CLI's own model is not
   declared: of its turn PersonalClaw sees which CLI runs it, not the model it sends to.

It never raises: a lookup that fails reads not declared.

:func:`may_choose_unbound` is the question the places that pick a model the owner did not name
ask: the router's own ordering (``routing.policy.route_refs``) and the walk for a use case bound
to nothing (``providers.provider_bridge._implicit_candidates``). A model the owner bound, pinned
or picked is their choice, and an Incognito or Temporary chat refuses one that trains
(``dashboard.chat_runner.refused_a_model_that_trains``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger(__name__)

#: Where a fact came from: the model runs on this machine, the app that ships its type said, or
#: nothing said (``""``).
TrainingSource = Literal["this_machine", "app", ""]


@dataclass(frozen=True)
class TrainingFact:
    """Whether a model's vendor may train on what is sent to it, and who says so. ``value`` is
    ``None`` when nothing declares it."""

    value: bool | None
    source: TrainingSource = ""


NOT_DECLARED = TrainingFact(None, "")


def trains_on_inputs(ref: str) -> TrainingFact:
    """Whether the vendor of the model *ref* (``"<entry>:<model>"``) may train on what is sent
    to it (see the module docstring). Never raises: a lookup that fails reads not declared."""
    try:
        return _read(ref)
    except Exception:  # noqa: BLE001 — a fact nothing can read is not declared, never "no"
        logger.warning("could not read whether %r may be trained on", ref, exc_info=True)
        return NOT_DECLARED


def may_choose_unbound(ref: str) -> bool:
    """Whether PersonalClaw may choose the model *ref* for the owner on its own: every model but
    one whose vendor may train on what is sent to it."""
    return trains_on_inputs(ref).value is not True


def _read(ref: str) -> TrainingFact:
    name, sep, model = str(ref or "").strip().partition(":")
    if not (sep and name and model):
        return NOT_DECLARED
    from personalclaw.llm.registry import (
        ProviderResolutionError,
        get_default_registry,
        served_on_this_machine,
    )

    if served_on_this_machine(name, model):
        return TrainingFact(False, "this_machine")
    registry = get_default_registry()
    try:
        provider_type = registry.get_entry(name).type
    except ProviderResolutionError:
        return NOT_DECLARED
    declared = _declared(provider_type) or registry.declared_training(provider_type)
    if not declared:
        return NOT_DECLARED
    from personalclaw.routing.rates import _match_key

    value = _match_key(dict(declared), [model])
    return TrainingFact(value, "app") if isinstance(value, bool) else NOT_DECLARED


def _declared(provider_type: str) -> dict[str, bool]:
    """The map the branded spec of *provider_type* declares, ``{}`` for none."""
    from personalclaw.llm.branded_specs import spec_trains_on_inputs

    return spec_trains_on_inputs(provider_type)
