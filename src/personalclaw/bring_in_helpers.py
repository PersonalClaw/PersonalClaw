"""Bring in helpers: whether a chat's agent may start helpers on its own.

The owner's switch for one chat, in its gear at the composer's right edge (the owner's pick A,
2026-11-27), on unless she turns it off. Off, an agent's own ``subagent_run`` in that chat is
refused at the two doors a helper starts by, ``POST /api/spawn`` and ``POST
/api/workflows/batches``, with a sentence the agent reads and can act on. A start she makes herself
(the CLI's ``spawn``, a page of hers) is hers, and the switch never stops it. Nor does it judge an
app's token: a start an app makes with it, into a conversation it started, is the app's own work,
held to its agent tier (``apps.app_work``); the switch is about the chat's agent.

Off means the agent starts no helpers on its own, named or unnamed, and a helper it already started
starts none either: a helper's own ``subagent_run`` is judged by the chat at the top of its work
(``subagent_reach.chat_of``, the walk every helper read asks), as a batch's task is. A helper
already running when she turns it off finishes its work; the switch stops nothing.

The switch is held on the chat (``helpers``), on its meta line only when off
(``chat_persistence._helpers_meta``), and set by ``PATCH /api/chat/sessions/{session}/helpers``.
Only your chats carry it: work whose walk reaches no chat of yours (a loop, a channel's
conversation, your own pages) has no gear, so nothing here applies to it.
"""

from __future__ import annotations

from typing import Any

from personalclaw import approval_answer
from personalclaw.constants import DASHBOARD_SESSION_PREFIX

#: What the agent is told: why nothing started, and what to do instead.
OFF_SENTENCE = (
    "Bring in helpers is off for this chat, so no helper was started. Do the work yourself here; "
    "the owner can turn helpers back on in the chat's preferences."
)


def refusal(state: Any, request: Any, *works: str) -> str | None:
    """The sentence an agent's own start of a helper is refused with, or None.

    *works* are the sessions the start is for: the work the request proved
    (``approval_answer.work_of_request``) and, at the spawn door, the ``parent_session`` its body
    names. Each is a chat, a helper of one or a batch's task, and each is judged at the top of its
    work, so a body that names another chat can't carry a start past the switch. Only a start an
    agent's tools make is judged: one you make is yours. One of your chats with the switch off,
    reached from any of them, refuses."""
    if state is None or approval_answer.of_request(request).kind != approval_answer.AGENT:
        return None
    from personalclaw.subagent_reach import chat_of

    for work in works:
        top = chat_of(state, str(work or ""))
        # A chat's turns run under its wrapped key; only a chat is held by its bare name.
        session = state.get_session(top.removeprefix(DASHBOARD_SESSION_PREFIX)) if top else None
        if session is not None and not getattr(session, "helpers", True):
            return OFF_SENTENCE
    return None
