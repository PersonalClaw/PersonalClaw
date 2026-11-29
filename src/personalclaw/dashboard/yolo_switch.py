"""The owner's YOLO switch: one state, turned on for a day or until she turns it off, and off.

YOLO is one process-wide state (``trust_mode``), but it had two switches that disagreed. The
chat's turned it on for a day, in memory. Settings' wrote ``agent.yolo``, which lasts across every
restart. Turning it off in the chat left ``agent.yolo`` in the file, so the next start turned it
back on, and the chip had no word for "until you turn it off".

Now the owner's off, wherever she turns it off, ends both. The live state ends first and
unconditionally, then ``agent.yolo`` is taken out of the config through the config transaction
Settings writes with (its atomic write), under the posture lock the caller holds, with a
security-log row of its own. A removal that fails says so, since the next start would bring YOLO
back. Turning it on for a day while the lasting state is on is a tightening: the key is removed
and the day starts. The lasting state is turned on only through Settings' write of ``agent.yolo``,
with its consent, so there is one path to it.

``trust_mode.disable()`` itself never writes the config: an incident, a time running out, a
restart and an app's ``disable_yolo`` leave it alone. Only the owner's off removes the key.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from personalclaw import trust_mode

if TYPE_CHECKING:
    from personalclaw.dashboard.state import DashboardState

logger = logging.getLogger(__name__)

#: How long the owner turned YOLO on for, as the security log names it.
DAY = "day"
UNTIL_OFF = "until_off"

#: Said when the live state ended but ``agent.yolo`` could not be taken out of the config.
REMOVAL_FAILED = (
    "YOLO is off now, but it couldn't be removed from your settings, so it will be back on the "
    "next time PersonalClaw starts. Turn it off in Settings › Agent defaults."
)


def lasting() -> bool:
    """Whether YOLO is on until the owner turns it off: ``agent.yolo`` set in the config, read
    back now (``trust_mode.yolo_from_config``)."""
    return trust_mode.yolo_from_config()


def _set_in_config() -> bool:
    from personalclaw.config.loader import AppConfig

    try:
        return bool(AppConfig.load().agent.yolo)
    except Exception:  # noqa: BLE001 - an unreadable config: try the removal anyway
        return True


def _pop_yolo(document: dict[str, Any]) -> bool:
    agent = document.get("agent")
    if isinstance(agent, dict) and "yolo" in agent:
        del agent["yolo"]
        return True
    return False


async def _row(operation: str, outcome: str, resources: str) -> None:
    from personalclaw.sel import sel, sel_log_async

    try:
        await sel_log_async(
            sel().log_api_access,
            caller="dashboard:yolo",
            operation=operation,
            outcome=outcome,
            resources=resources,
        )
    except Exception:  # noqa: BLE001 - an audit sink that fails never keeps YOLO on
        logger.warning("SEL audit failed for %s", operation, exc_info=True)


async def end_lasting(*, source: str) -> str:
    """Take ``agent.yolo`` out of the config, if it is there: ``""`` when it is gone, else
    :data:`REMOVAL_FAILED`. The caller holds the posture lock and has ended the live state."""
    if not _set_in_config():
        return ""
    from personalclaw.config.transactions import mutate_config_async

    try:
        await mutate_config_async(_pop_yolo)
    except Exception:  # noqa: BLE001 - said to the owner and audited, below
        logger.error("could not remove agent.yolo from the config", exc_info=True)
        await _row("mode_change:yolo_config", "error", f"config:agent.yolo source={source}")
        return REMOVAL_FAILED
    await _row("mode_change:yolo_config", "removed", f"config:agent.yolo source={source}")
    return ""


async def owner_off(state: DashboardState, *, source: str) -> str:
    """The owner turned YOLO off (*source*: the chat's mode switch, Settings, her channel): the
    live state ends first, whatever follows, then ``agent.yolo`` leaves the config. ``""``, or
    the sentence saying the removal failed."""
    state.disable_yolo()
    return await end_lasting(source=source)


async def on_for_a_day(state: DashboardState, *, source: str) -> str:
    """The owner turned YOLO on for a day. While the lasting state is on, this is a tightening:
    ``agent.yolo`` is removed and the day starts. ``""``, or the sentence saying the removal
    failed (YOLO then stays on as it was, until she turns it off). The caller writes the on row,
    naming the length and itself."""
    if lasting() or _set_in_config():
        failed = await end_lasting(source=source)
        if failed:
            return failed
        state.disable_yolo()
    state.enable_yolo()
    return ""
