"""The duty gate conformance kit (#3860).

``assert_duty_gate_contract`` is the ``duty_gate`` provider type's contract, executable: what an
automation's fire path relies on when it asks an app's gate whether the owner is on duty. An
app's own suite calls it from ``personalclaw.sdk.duty_gate``. It asserts:

1. **identity**: a non-empty ``name``, its name within its app: core registers it as
   ``<app-id>/<name>``, the name ``gates.duty_gate.provider`` names it by.
2. **the answer**: ``on_duty(now, ctx)`` is a coroutine and answers a :class:`DutyVerdict` (a
   bool is not one: the fire path passes it over and the fire goes ahead), within
   :data:`~personalclaw.triggers.calendar.DUTY_GATE_TIMEOUT_SECS`.
3. **the verdict**: ``state`` is one of :class:`DutyState`'s, or ``""``; a state that is off
   duty (``off_duty``, ``out_of_office``) comes with ``on_duty=False`` (core holds the fire on
   that state whatever ``on_duty`` says) and ``on_duty`` with state ``on_duty``; an off-duty
   verdict says why in ``reason``, and ``hours`` is text.

Each failure raises :class:`DutyGateContractError` naming its clause. The kit is sync and runs
the gate on a private loop, at each moment it is given (a weekday morning and a Sunday night,
UTC, by default), with the config the caller passes.
"""

from __future__ import annotations

import asyncio
import inspect
from datetime import datetime, timezone
from typing import Any

from personalclaw.triggers.calendar import (
    DUTY_GATE_TIMEOUT_SECS,
    OFF_DUTY_STATES,
    DutyGateProvider,
    DutyState,
    DutyVerdict,
)

_MOMENTS = (
    datetime(2026, 1, 7, 10, 0, tzinfo=timezone.utc),  # a Wednesday morning
    datetime(2026, 1, 11, 23, 0, tzinfo=timezone.utc),  # a Sunday night
)
_STATES = frozenset(state.value for state in DutyState)


class DutyGateContractError(AssertionError):
    """A duty gate broke a named clause of the duty gate contract."""


def _require(cond: Any, clause: str, detail: str) -> None:
    if not cond:
        raise DutyGateContractError(f"[{clause}] {detail}")


async def _ask(gate: DutyGateProvider, now: datetime, ctx: dict[str, Any]) -> Any:
    return await asyncio.wait_for(gate.on_duty(now, ctx), timeout=DUTY_GATE_TIMEOUT_SECS)


def assert_duty_gate_contract(
    gate: DutyGateProvider,
    *,
    moments: tuple[datetime, ...] | None = None,
    ctx: dict[str, Any] | None = None,
) -> None:
    """Assert *gate* honours the duty gate contract. Raises on the first violation.

    :param gate: a live gate, built however the app builds it.
    :param moments: the aware datetimes to ask it about (default a weekday morning and a Sunday
        night, UTC).
    :param ctx: the gate config an automation would pass (``gates.duty_gate.config``).
    """
    name = getattr(gate, "name", "")
    _require(isinstance(name, str) and name.strip(), "identity", "name must be a non-empty str")
    _require(
        inspect.iscoroutinefunction(getattr(gate, "on_duty", None)),
        "answer",
        "on_duty must be an async method: the fire path awaits it",
    )
    for now in moments or _MOMENTS:
        try:
            verdict = asyncio.run(_ask(gate, now, dict(ctx or {})))
        except asyncio.TimeoutError:
            raise DutyGateContractError(
                f"[answer] on_duty({now.isoformat()}) did not answer within "
                f"{DUTY_GATE_TIMEOUT_SECS:g}s"
            ) from None
        _require(
            isinstance(verdict, DutyVerdict),
            "answer",
            f"on_duty({now.isoformat()}) answered {type(verdict).__name__}, not a DutyVerdict: "
            "the fire path cannot hold a fire on it",
        )
        _check_verdict(verdict, now)


def _check_verdict(verdict: DutyVerdict, now: datetime) -> None:
    at = now.isoformat()
    _require(
        isinstance(verdict.on_duty, bool),
        "verdict",
        f"at {at}, on_duty must be a bool, got {verdict.on_duty!r}",
    )
    _require(
        verdict.state == "" or verdict.state in _STATES,
        "verdict",
        f"at {at}, state {verdict.state!r} is none of {sorted(_STATES)}",
    )
    if verdict.state in OFF_DUTY_STATES:
        _require(
            not verdict.on_duty,
            "verdict",
            f"at {at}, state {verdict.state!r} with on_duty=True",
        )
    if verdict.state == DutyState.ON_DUTY.value:
        _require(verdict.on_duty, "verdict", f"at {at}, state 'on_duty' with on_duty=False")
    if not verdict.on_duty:
        _require(
            isinstance(verdict.reason, str) and verdict.reason.strip(),
            "verdict",
            f"at {at}, an off-duty verdict must say why in reason: the owner reads it on the "
            "fire it held",
        )
    _require(isinstance(verdict.hours, str), "verdict", f"at {at}, hours must be text")
