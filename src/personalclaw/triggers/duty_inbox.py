"""The Inbox row for an automation its duty gate's name holds (#3860).

An automation saved before 0.5.0 names an app's duty gate by its bare name. When more than one
app's gate now carries that name, the fire is held (``calendar.evaluate_duty``) until the owner
picks one in the automation's editor. Its first such hold files ONE Inbox row: the automation, every
gate the name could mean, and a link to its editor. No notification: the row and the run's history
are where she reads it.

One row per automation, until the owner saves the automation in its editor or the ambiguity goes
away (its duty gate answers again), which settles it: an open row closes as handled, and the next
ambiguous hold files a fresh one. A row she dismissed without fixing stands too, so a held
automation never files a row on every tick.
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any

logger = logging.getLogger(__name__)

#: The automation substrate's Inbox source, as its other rows use.
SOURCE = "cron"
KIND = "duty_gate_ambiguous"
#: The ref a row carries naming its automation, and the one a settled row gains.
REF = "duty_gate_ambiguous"
SETTLED = "duty_gate_settled"


def _target(state: Any, store: Any) -> tuple[Any, Any]:
    """The gateway's state and the Inbox store a row is written to: the live one when the
    gateway runs (a row written around it is one the service never shows), else as loaded."""
    from personalclaw.inbox import InboxStore, live_store

    if state is None:
        with contextlib.suppress(Exception):
            from personalclaw.inbox_providers.native_source import get_dashboard_state

            state = get_dashboard_state()
    target = store or live_store(state)
    if target is None:
        target = InboxStore()
        target.load()
    return state, target


def _unsettled(store: Any, trigger_id: str) -> list[Any]:
    return [
        item
        for item in store.items.values()
        if item.source == SOURCE and item.refs.get(REF) == trigger_id and not item.refs.get(SETTLED)
    ]


def note_ambiguous(
    trigger_id: str,
    automation: str,
    gate: str,
    gates: list[str],
    *,
    state: Any = None,
    store: Any = None,
) -> str:
    """File the one Inbox row for *trigger_id*'s automation, held because its duty gate *gate*
    could be any of *gates*; ``""`` when its row already stands. Never raises: the fire was held
    and its run row says why, whatever happens here."""
    from personalclaw.inbox import ItemKind, emit_attention_item

    try:
        state, target = _target(state, store)
        if _unsettled(target, trigger_id):
            return ""
        name = automation or trigger_id
        return emit_attention_item(
            state,
            source=SOURCE,
            kind=KIND,
            item_kind=ItemKind.SYSTEM.value,
            title=f"{name!r} is held: its duty gate {gate!r} could be more than one app's",
            body=(
                f"It names the duty gate {gate!r}, which {', '.join(gates)} all carry, so its "
                "fires are held until you pick one in its editor."
            ),
            refs={
                REF: trigger_id,
                "trigger": trigger_id,
                "trigger_name": name,
                "duty_gate": gate,
                "duty_gates": list(gates),
                "statusUrl": f"#/triggers?open={trigger_id}",
            },
            store=target,
            notify=False,
        )
    except Exception:  # noqa: BLE001 - the hold stands and its run row says why
        logger.warning("duty gate: Inbox row for %s not filed", trigger_id, exc_info=True)
        return ""


def settle(trigger_id: str, *, state: Any = None, store: Any = None) -> int:
    """Settle *trigger_id*'s row: the owner saved the automation in its editor, or its duty gate
    answered again. An open row closes as handled; every row is marked settled, so the next
    ambiguous hold files a fresh one. Returns how many it settled. Never raises."""
    from personalclaw.inbox import resolve_attention_items

    try:
        state, target = _target(state, store)
        rows = _unsettled(target, trigger_id)
        if not rows:
            return 0
        resolve_attention_items(state, {REF: trigger_id}, store=target)
        target.update_many({row.id: {"refs": {**row.refs, SETTLED: True}} for row in rows})
        target.flush()
        return len(rows)
    except Exception:  # noqa: BLE001 - bookkeeping; the save or the fire matters more
        logger.warning("duty gate: Inbox row for %s not settled", trigger_id, exc_info=True)
        return 0
