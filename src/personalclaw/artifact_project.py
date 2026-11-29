"""Which project an artifact an agent saves is stamped with, so it shows on that project's page.

The artifact tools (:mod:`personalclaw.mcp_artifacts`) ask here for every new row: an artifact, a
document, a sheet, an image or a video (:func:`current`). The answer is the project of the place of
the session whose call it is, in both runtimes: the native turn's own binding of it, else
``place.calling_place`` (in the gateway the session the call is bound to, and in an agent CLI's
tool server the gateway's answer for the session it serves, ``GET /api/chat/sessions/place``). When
the answer is not known, the row is filed under no project, never a default one, and the reply says
so (:func:`unknown_note`).

The rule for which project a piece of work is in (:mod:`personalclaw.work_project`) answers the
waiting and running lists. The place answers differently on purpose, so it is not that rule: it
says when it could not tell, where that rule reads any failure as no project, and the stamp's note
and WARNING depend on it.
"""

from __future__ import annotations

import logging
from typing import NamedTuple

from personalclaw import place
from personalclaw.mcp_core import _resolve_session_key, serves_an_agent_cli

# Logged under the artifact tools' name, so what reads or filters their log sees these lines.
logger = logging.getLogger("personalclaw.mcp_artifacts")


class Project(NamedTuple):
    """The Project a new row is filed under, and why it is unknown when the lookup failed."""

    id: str
    #: Why the gateway gave no answer ("" when it answered, or was never asked).
    why_unknown: str


#: What a new row's reply ends with when the lookup failed, so the agent can tell the user.
NO_PROJECT_NOTE = (
    " Filed under no project: PersonalClaw's gateway didn't say which project this chat belongs to."
)


def current() -> Project:
    """The Project this save scopes under: the project of the calling session's place.

    * The **native** runtime runs in the gateway and binds the turn's project for its tools
      (``builtin_tools.bind_tool_context``, from the turn's place), so reading it is exact and
      free.
    * Otherwise the place of the session whose call it is answers (``place.calling_place``). In
      the gateway that is the session the call is bound to, as for an image or video the gateway
      makes for an agent CLI (``POST /api/tools/invoke``, which binds the session key and no
      project), never the gateway asking itself. In an agent CLI's tool server
      (``mcp_core.serves_an_agent_cli``), which holds no chat, the gateway is asked for the place
      of the session the server serves, keyed by the session key the call carries
      (``PERSONALCLAW_SESSION_KEY``, or the ``session_pid_<pid>.txt`` ancestor walk): no protocol
      change, and the answer is live rather than a snapshot taken at spawn.

    The id is "" for a session in no project, and "" on any failure — never a default project and
    never None. Stamping an unscoped save into "Personal" would file work under a project the user
    never chose, which is worse than an unstamped artifact. *why_unknown* is set only when the
    place could not be read (in the tool server, also logged as a WARNING that names the session).
    """
    try:
        from personalclaw.agents.native.builtin_tools import current_project_id

        pid = current_project_id() or ""
        if pid:
            return Project(pid, "")
    except Exception:  # noqa: BLE001 - no native binding to read
        pass
    try:
        return Project(place.calling_place().project_id, "")
    except Exception as exc:  # noqa: BLE001 - a failed lookup files under no Project
        why = str(exc) or type(exc).__name__
    if serves_an_agent_cli():
        logger.warning(
            "Could not tell which project chat %s belongs to: %s", _resolve_session_key(), why
        )
    return Project("", why)


def unknown_note(slug: str, why: str, sk: str | None) -> str:
    """What the reply for the new row *slug* adds when the lookup failed (*why*): the note, with a
    WARNING that names the row and the chat. "" when the Project is known."""
    if not why:
        return ""
    logger.warning("Filed %s under no project for chat %s: %s", slug, sk, why)
    return NO_PROJECT_NOTE
