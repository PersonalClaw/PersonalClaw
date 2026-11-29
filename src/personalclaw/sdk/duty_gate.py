"""SDK: the duty gate contract — ``DutyGateProvider``, its verdict, and its conformance kit.

A duty-gate app imports these from ``personalclaw.sdk.duty_gate`` (never from core directly) to
tell PersonalClaw whether the owner is on duty, so an automation whose ``gates.duty_gate`` names
the gate holds its fire outside working hours. It registers through the ``duty_gate`` provider
type (``providers/registry.py::DutyGateTypeHandler``).

The gate answers within two seconds, with no model call, a :class:`DutyVerdict`: ``on_duty``
decides the fire, ``state`` says what the owner is doing (:class:`DutyState`), ``reason`` says
why a fire was held and ``hours`` the working hours judged against. A gate that raises, times
out or answers anything else is passed over and the fire goes ahead (it fails open).
``assert_duty_gate_contract`` is the contract, executable: call it from the app's own suite.
"""

from personalclaw.testing.duty_gate_conformance import (  # noqa: F401
    DutyGateContractError,
    assert_duty_gate_contract,
)
from personalclaw.triggers.calendar import (  # noqa: F401
    DutyGateProvider,
    DutyState,
    DutyVerdict,
)

__all__ = [
    "DutyGateContractError",
    "DutyGateProvider",
    "DutyState",
    "DutyVerdict",
    "assert_duty_gate_contract",
]
