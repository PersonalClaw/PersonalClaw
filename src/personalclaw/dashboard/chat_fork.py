"""Fork session — copy messages into a new tab."""

import logging
from collections.abc import Iterable

from aiohttp import web

from personalclaw.dashboard.chat_persistence import save_session_to_history
from personalclaw.dashboard.chat_utils import (
    _history_key_for,
    full_session_messages,
    persisted_history_key,
)
from personalclaw.dashboard.state import DashboardState, _ChatSession
from personalclaw.own_words import WIDGET_ACTION, came_from_a_widget
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.sel import sel
from personalclaw.turn_source import FROM_OUTSIDE, provenance, source_of

logger = logging.getLogger(__name__)

_MAX_SESSIONS_FOR_FORK = 500


def _widget_mark(m: dict) -> dict | None:
    """The meta a copy of *m* keeps when it is a widget's message
    (``own_words.came_from_a_widget``): the marker, and a genui control's label. Its words are the
    widget's in the branch too, so a resend or a rewind there grants none of its links, as it
    would grant none here."""
    meta = m.get("meta")
    if m.get("role") != "user" or not came_from_a_widget(meta):
        return None
    out: dict = {WIDGET_ACTION: True}
    label = meta.get("ui_label") if isinstance(meta, dict) else None
    if isinstance(label, str) and label:
        out["ui_label"] = label
    return out


def _copy_meta(m: dict) -> dict | None:
    """The meta a copy of *m* keeps: a widget's mark (`_widget_mark`), and the record of words
    taken in from outside (``turn_source.FROM_OUTSIDE``), which the branch shows and hands to a
    model as the chat it came from does."""
    kept = dict(_widget_mark(m) or {})
    outside = (provenance(m).get("meta") or {}).get(FROM_OUTSIDE)
    if outside is not None:
        kept[FROM_OUTSIDE] = outside
    return kept or None


def _copy_rows(new_session: _ChatSession, rows: list[dict]) -> None:
    """Copy *rows* into the branch *new_session*, unbroadcast, each with the role, ts and source it
    has here; a copied turn is still the turn it was, so a widget's message stays a widget's and
    words taken in from outside stay theirs (`_copy_meta`). The assistant's words are redacted as
    they are copied."""
    for m in rows:
        role = m.get("role", "assistant")
        content = m.get("content", "")
        if role != "user":
            content, _ = redact_exfiltration_urls(content)
            content, _ = redact_credentials(content)
        cls = "msg msg-u" if role == "user" else "msg msg-a"
        new_session.append(
            role,
            content,
            cls,
            ts=m.get("ts", ""),
            broadcast=False,
            meta=_copy_meta(m),
            source=source_of(m),
        )


def _said(rows: Iterable[dict]) -> list[dict]:
    """The messages among *rows*: what the user and the assistant said."""
    return [row for row in rows if row.get("role") in ("user", "assistant")]


def _mark(row: dict) -> tuple[object, ...]:
    """What a row in memory and the same row in the chat's file both have: its role, and the id of a
    message that starts a turn (``chat_intake.with_message_id``), whatever became of its words. Any
    other has its time and its words: by the words alone, one "go on" would pass for another."""
    message_id = (row.get("meta") or {}).get("message_id")
    if message_id:
        return row.get("role"), message_id
    return row.get("role"), row.get("ts"), row.get("content")


def _with_what_is_kept(
    state: DashboardState, session: _ChatSession, shown: list[dict]
) -> list[dict]:
    """*shown*, the rows *session*'s page is made from, with those only its file has ahead of them.

    What decides is where the rows in memory begin in the file, told by the first one both have. A
    chat that came back holds its whole file, and one whose message is run again begins where its
    file does: nothing goes ahead, and the attempt being replaced stays out. A chat with none of its
    file's rows was cleared, and what was cleared stays out too. Unless the file could not be read
    as the chat was opened (``open_kept_chat``): all of it goes ahead of what was said since."""
    log, held = state.conversation_log, session.messages
    if log is None:
        return shown
    try:
        kept = log.read_messages(persisted_history_key(log, session.key))
        places = {_mark(row): i for i, row in reversed(list(enumerate(kept)))}
    except Exception:  # noqa: BLE001 — a file nobody can read keeps no one from a branch
        logger.warning("the file of %s could not be read for a branch", session.key, exc_info=True)
        return shown
    begins = (places[_mark(row)] - i for i, row in enumerate(held) if _mark(row) in places)
    ahead = max(0, next(begins, len(kept) if session._kept_unread or not held else 0))
    at = next((i for i, row in enumerate(shown) if held and row is held[0]), len(shown))
    return [*shown[:at], *kept[:ahead], *shown[at:]]


def _up_to(rows: list[dict], last: dict) -> list[dict]:
    """*rows* up to *last*, which is one of them."""
    return rows[: next(i for i, row in enumerate(rows) if row is last) + 1]


async def api_chat_session_fork(request: web.Request) -> web.Response:
    """POST /api/chat/sessions/{session}/fork — fork session into a new tab.

    Creates a new session with messages copied from the source up to
    ``at_message_index`` (inclusive, into the visible user/assistant list).
    An optional ``prompt`` is returned so the frontend can send it.

    Body: ``{ at_message_index?: number, prompt?: string }``
    """

    state: DashboardState = request.app["state"]
    name = request.match_info["session"]
    session = state._sessions.get(name)
    request_app = request.get("app", "")
    if not session:
        return web.json_response({"error": "not found"}, status=404)

    # Rate/resource guard: reject if we're already at the cap.
    if len(state._sessions) >= _MAX_SESSIONS_FOR_FORK:
        sel().log_api_access(
            caller=request_app or "dashboard",
            operation="chat.session_fork",
            outcome="denied",
            source="rate_limit",
            resources=f"session={name},session_count={len(state._sessions)}",
            error="session cap reached",
        )
        return web.json_response(
            {"error": f"session cap reached ({_MAX_SESSIONS_FOR_FORK})"},
            status=429,
        )

    # An app forks only a conversation it started: the permission middleware held the request to
    # that (`ROUTE_AUTHZ`'s `owns`) before this ran, and the fork below is the app's too.
    if session.memory_mode != "persistent":
        sel().log_api_access(
            caller=request_app or "dashboard",
            operation="chat.session_fork",
            outcome="denied",
            source="dashboard",
            resources=f"session={name},memory_mode={session.memory_mode}",
            error="non-persistent session",
        )
        return web.json_response({"error": "cannot fork a non-persistent session"}, status=400)
    if request.body_exists:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "invalid JSON body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "body must be a JSON object"}, status=400)
    else:
        body = {}
    at_index = body.get("at_message_index")
    prompt = body.get("prompt")
    fork_mode = session.mode
    if prompt is not None and not isinstance(prompt, str):
        return web.json_response({"error": "prompt must be a string"}, status=400)
    prompt = (prompt or "").strip()
    if len(prompt) > 32_768:
        return web.json_response(
            {"error": "prompt too long (max 32768 chars)"},
            status=400,
        )

    # The list the page counts in, which `at_message_index` is a place in. The chat's file is
    # another one at times: while a message is run again it still holds the attempt being replaced.
    async with session._fork_lock:
        shown = full_session_messages(state, session)
        page, visible = _said(shown), _said(_with_what_is_kept(state, session, shown))
        if session._dirty:
            save_session_to_history(state, session)
            session._resumed_count = len(session.messages)
            session._dirty = False
    if not visible:
        return web.json_response({"error": "no messages to fork"}, status=400)
    if at_index is not None:
        if isinstance(at_index, bool) or not isinstance(at_index, int) or at_index < 0:
            return web.json_response(
                {"error": "at_message_index must be a non-negative integer"},
                status=400,
            )
        if at_index >= len(page):
            return web.json_response(
                {
                    "error": f"at_message_index {at_index} out of range (have {len(page)} visible messages)"  # noqa: E501
                },
                status=400,
            )
        visible = _up_to(visible, page[at_index])

    new_session = state.get_or_create_session(
        name=None,
        agent=session.agent,
        workspace_dir=session.workspace_dir,
        model=session.model,
        mode=fork_mode,
        created_by_app=request_app,
    )
    new_session.forked_from = _history_key_for(session.key)
    new_session.reasoning_effort = session.reasoning_effort
    # Inherit project folder so the fork appears next to its parent in the sidebar.
    new_session.folder_id = session.folder_id
    parent_title = session.title if session._titled else "Untitled"
    parent_title, _ = redact_exfiltration_urls(parent_title)
    parent_title, _ = redact_credentials(parent_title)
    new_session.title = f"Fork of {parent_title}"
    new_session._titled = True

    try:
        _copy_rows(new_session, visible)
        new_session.drain()
        save_session_to_history(state, new_session)
        new_session._resumed_count = len(new_session.messages)
    except Exception:
        state._sessions.pop(new_session.key, None)
        sel().log_api_access(
            caller=request_app or "dashboard",
            operation="chat.session_fork",
            outcome="error",
            source="dashboard",
            resources=f"from={session.key},to={new_session.key}",
            error="fork finalisation failed",
        )
        raise
    sel().log_api_access(
        caller=request_app or "dashboard",
        operation="chat.session_fork",
        outcome="allowed",
        source="dashboard",
        resources=(
            f"from={session.key},to={new_session.key},messages={len(visible)},"
            f"at_index={at_index if at_index is not None else 'last'},"
            f"prompt_len={len(prompt)}"
        ),
    )
    state.push_sessions_update()
    return web.json_response(
        {
            "ok": True,
            "key": new_session.key,
            "title": new_session.title,
            "messages": len(visible),
            "prompt": prompt,
        }
    )


async def api_chat_session_fork_rewound(request: web.Request) -> web.Response:
    """POST /api/chat/sessions/{session}/fork-rewound — restore a rewind tail as a fork.

    True rewind retains the discarded tail on the edited user
    message's ``rewound`` chain. Restoring it never swaps the active timeline (that
    would reintroduce the branch bookkeeping this design deliberately avoids); instead
    it forks — reconstructing ``pre-edit history + retained tail`` into a NEW session.

    Body: ``{ index: int, snapshot_index?: int }`` — ``index`` is the visible
    user/assistant index of the edited turn; ``snapshot_index`` selects which
    retained tail (default: the most recent, i.e. last in the chain).
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["session"]
    session = state._sessions.get(name)
    if not session:
        return web.json_response({"error": "not found"}, status=404)
    if session.memory_mode != "persistent":
        return web.json_response({"error": "cannot fork a non-persistent session"}, status=400)
    if len(state._sessions) >= _MAX_SESSIONS_FOR_FORK:
        return web.json_response(
            {"error": f"session cap reached ({_MAX_SESSIONS_FOR_FORK})"}, status=429
        )

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON body"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "body must be a JSON object"}, status=400)
    index = body.get("index")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        return web.json_response({"error": "index must be a non-negative integer"}, status=400)
    snapshot_index = body.get("snapshot_index")
    if snapshot_index is not None and (
        isinstance(snapshot_index, bool) or not isinstance(snapshot_index, int)
    ):
        return web.json_response({"error": "snapshot_index must be an integer"}, status=400)

    async with session._fork_lock:
        shown = full_session_messages(state, session)
        page = _said(shown)
        if index >= len(page):
            return web.json_response({"error": "index out of range"}, status=400)
        edited = page[index]
        chain = edited.get("rewound")
        if not isinstance(chain, list) or not chain:
            return web.json_response({"error": "no retained tail at this turn"}, status=400)
        snap = chain[snapshot_index] if snapshot_index is not None else chain[-1]
        if not isinstance(snap, dict) or not isinstance(snap.get("messages"), list):
            return web.json_response({"error": "invalid snapshot"}, status=400)
        # Reconstruct the pre-rewind timeline: history BEFORE the edited turn +
        # the retained tail (which begins with the edited turn's OLD content).
        before = _up_to(_said(_with_what_is_kept(state, session, shown)), edited)[:-1]
        reconstructed = before + list(snap["messages"])

        new_session = state.get_or_create_session(
            name=None,
            agent=session.agent,
            workspace_dir=session.workspace_dir,
            model=session.model,
            mode=session.mode,
            created_by_app=request.get("app", ""),
        )
        new_session.forked_from = _history_key_for(session.key)
        new_session.reasoning_effort = session.reasoning_effort
        new_session.folder_id = session.folder_id
        parent_title = session.title if session._titled else "Untitled"
        parent_title, _ = redact_exfiltration_urls(parent_title)
        parent_title, _ = redact_credentials(parent_title)
        new_session.title = f"Rewound from {parent_title}"
        new_session._titled = True
        try:
            _copy_rows(new_session, reconstructed)
            new_session.drain()
            save_session_to_history(state, new_session)
            new_session._resumed_count = len(new_session.messages)
        except Exception:
            state._sessions.pop(new_session.key, None)
            raise

    sel().log_api_access(
        caller="dashboard",
        operation="chat.fork_rewound",
        outcome="allowed",
        source="dashboard",
        resources=f"from={session.key},to={new_session.key},messages={len(reconstructed)}",
    )
    state.push_sessions_update()
    return web.json_response(
        {
            "ok": True,
            "key": new_session.key,
            "title": new_session.title,
            "messages": len(reconstructed),
        }
    )
