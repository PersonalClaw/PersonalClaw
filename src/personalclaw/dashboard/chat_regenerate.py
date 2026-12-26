"""Regenerate, variant switch, and edit-resend endpoints."""

import asyncio
import copy
import json
import logging
from datetime import datetime, timezone

from aiohttp import web

from personalclaw.artifacts import retakes
from personalclaw.dashboard import chat_intake, repeated_steps, replaced_attempt
from personalclaw.dashboard.chat_persistence import (
    _persistable,
    _redact_meta,
    save_session_to_history,
)
from personalclaw.dashboard.chat_runner import run_chat
from personalclaw.dashboard.chat_utils import _history_key_for, take_in_the_users_links
from personalclaw.dashboard.state import DashboardState, _ChatSession
from personalclaw.http_errors import json_error
from personalclaw.mcp_artifacts import images_made_in
from personalclaw.own_words import (
    PASTES,
    WIDGET_ACTION,
    came_from_a_widget,
    left_as_marker,
    pastes_of,
)
from personalclaw.request_validation import bool_field, json_object_body, string_field
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.sel import sel
from personalclaw.turn_source import FROM_OUTSIDE, STEERED, provenance, starts_a_turn

logger = logging.getLogger(__name__)

_MAX_VARIANTS = 20
#: The most of its answer's rows (as JSON) a version keeps, past which it keeps its text alone, as
#: every version once did. A tool-using answer is several rows, its calls among them, and a
#: version that is the answer whole keeps them all, so a switch can show it whole.
_ROWS_CAP = 200_000
# Rewind tail snapshots retained per edited user message. Mirrors _MAX_VARIANTS'
# spirit (bound the persisted growth); owner tunes against real sessions.
_MAX_REWIND_SNAPSHOTS = 5


async def _persist_history_off_thread(
    state: DashboardState, session: _ChatSession, label: str
) -> None:
    """Rewrite the session's persisted history off the event loop.

    Snapshots the current message list and writes it on a worker thread so a
    slow disk write never blocks the event loop. Failures are logged but not
    raised — the in-memory session stays authoritative until the next save.
    """
    try:
        msgs_snapshot = list(session.messages)
        # force=True: every caller here has DELIBERATELY shortened or rewritten the buffer
        # (regenerate truncates, edit-resend rewinds, switch-variant swaps content at the
        # same length), so this snapshot is authoritative even though it holds no more
        # than the file does. They used to obtain the same effect by setting
        # `session._resumed_count = 0` — lying to a predicate that no longer exists, and
        # corrupting the seeded-message count `chat_fork` reads off the same field.
        await asyncio.to_thread(save_session_to_history, state, session, msgs_snapshot, force=True)
    except Exception:
        logger.warning("%s: failed to persist session history", label, exc_info=True)


async def api_chat_session_regenerate(request: web.Request) -> web.Response:
    """POST /api/chat/sessions/{session}/regenerate — regenerate the last assistant reply.

    What runs again is the last turn, from the message that started it, whatever stands behind
    that message: its answer, its error, or nothing yet. Nothing in front of it is touched. On a
    turn that ended without its answer this is its Retry. Either way, when the attempt it
    replaces finished steps that may have changed something it runs nothing until the owner says
    yes (``repeated_steps.ask_first``): it answers ``409 retry_repeats_steps`` with what may
    repeat, and runs once the request comes back with that question's ``confirm``. An app is told
    to run it again from the dashboard: it cannot ask her.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["session"]
    session = state._sessions.get(name)
    if not session:
        return web.json_response({"error": "not found"}, status=404)
    confirmed = string_field(await json_object_body(request), "confirm")

    async with session._lock:
        if session.running:
            return web.json_response({"error": "session is running"}, status=409)

        msgs = session.messages
        # The LAST answer-shaped turn anchors the operation — an "assistant"
        # message (classic regenerate) or an "error" message (a failed turn,
        # #254): there the user never got an answer, so Regenerate acts as a
        # clean RETRY of the failed turn's own message. Scanning for
        # "assistant" alone did two wrong things on a failed turn: with no
        # prior assistant it 400'd ("no assistant message to regenerate" — the
        # orphaned-bubble bug), and WITH one it anchored on the previous
        # exchange and silently truncated away the failed turn's user message,
        # replaying an already-answered question. A turn stopped before its first word has
        # neither, so the row that started it anchors: passed over, it was deleted, and the older
        # question was asked again, its good answer kept as no more than a version of the new.
        anchor_idx = -1
        for i in range(len(msgs) - 1, -1, -1):
            if msgs[i].get("role") in ("assistant", "error") or starts_a_turn(msgs[i]):
                anchor_idx = i
                break
        if anchor_idx < 0:
            return web.json_response({"error": "no assistant message to regenerate"}, status=400)
        retrying_failed_turn = msgs[anchor_idx].get("role") != "assistant"
        # The message that started the anchored turn, which is run again: the user's, or the
        # row an automation, a subagent's report or an auto-nudge dispatched it with. Walking
        # back to the latest USER row instead crossed such a turn's start, so regenerating an
        # automation's reply deleted that reply and the turn before it, and asked the earlier,
        # already-answered question again. A message sent into the running turn is a user's row too
        # and starts none: taken for the start, Regenerate asked that message alone.
        u_idx = -1
        for i in range(anchor_idx, -1, -1):
            if starts_a_turn(msgs[i]):
                u_idx = i
                break
        if u_idx < 0:
            return web.json_response({"error": "no message started this turn"}, status=400)

        user_msg = msgs[u_idx].get("content", "")
        if not user_msg:
            return web.json_response(
                {"error": "the message that started this turn is empty"}, status=400
            )

        # Retry and Regenerate both delete the attempt they replace, the calls it finished
        # included, and the turn asked again may make them again: one that may have changed
        # something runs again only on her yes to exactly these steps.
        asked = await repeated_steps.ask_first(
            state,
            session,
            msgs[u_idx],
            msgs[u_idx + 1 :],
            request=request,
            operation="chat.retry_failed_turn" if retrying_failed_turn else "chat.regenerate",
            confirm=confirmed,
        )
        if asked.answer is not None:
            return asked.answer

        variants: list[dict] = []
        if retrying_failed_turn:
            # A failed try is no version of an answer. One that failed in an answer's place holds
            # the versions of that answer, and they go on to the new try.
            variants = _versions_it_holds(msgs[u_idx + 1 : anchor_idx])
        else:
            # Only a REAL answer of this chat's is variant-worthy. An error bubble is no
            # alternative response, so a retry adds none, and a row taken in from outside
            # (turn_source.FROM_OUTSIDE, a run's result) answers nothing here: a variant keeps no
            # meta, so one kept as a variant came back as the agent's reply. A turn with no answer
            # of its own keeps nothing.
            own = [
                m
                for m in msgs[u_idx + 1 : anchor_idx + 1]
                if m.get("role") == "assistant"
                and (provenance(m).get("meta") or {}).get(FROM_OUTSIDE) is None
            ]
            if own:
                variants = _versions_with(own, msgs[u_idx + 1 : anchor_idx + 1])
                if len(variants) > _MAX_VARIANTS:
                    variants = variants[-_MAX_VARIANTS:]

        # The images the replaced attempt made are what the replay RETAKES: a generation in
        # the new turn lands as each one's next version instead of a second image beside it.
        # Recorded under the key the turn hands its runtime, which is the one its tools
        # resolve; the chat's own name is not it.
        retake_key = _history_key_for(session.key)
        retakes.open_retakes(retake_key, images_made_in(msgs[u_idx + 1 :]))
        # The file keeps the replaced attempt until the new one shows something, so a gateway
        # killed before then leaves the chat as it was, not the question alone. A failed one stays
        # on the chat's pages as long.
        replaced = _persistable(msgs[u_idx + 1 :])
        replaced_attempt.hold(session, msgs[u_idx], replaced, on_the_page=retrying_failed_turn)
        # What was sent into the turn while it ran stays, after the message that started it, and is
        # asked again with it (`run_chat`'s *steered*), as a turn moved to another model does.
        added = _sent_into(_turn_rows(msgs, u_idx))
        session.messages[u_idx + 1 :] = added
        session._dirty = True
        session._pending_variants = variants

        await _persist_history_off_thread(state, session, "regenerate")

        sel().log_api_access(
            caller="dashboard",
            operation="chat.retry_failed_turn" if retrying_failed_turn else "chat.regenerate",
            outcome="allowed",
            source="dashboard",
            resources=session.key,
            # Her yes, and to what: the steps she was told this run may repeat.
            metadata=asked.audit,
        )

        if retrying_failed_turn:
            # The prior turn FAILED, or was stopped — there is no earlier answer to vary, and a
            # "you already answered" framing would gaslight the model. Plain
            # re-run of the user's message.
            hint = ""
        else:
            hint = (
                "The user regenerated the previous response. Produce a fresh answer — "
                "vary phrasing, structure, or angle. Do not say you already answered or "
                "reference the prior reply."
            )
        hint = "\n\n".join(filter(None, [asked.told, hint]))
        steered = [str(m.get("content") or "") for m in added]
        task = asyncio.create_task(
            run_chat(state, session, user_msg, regenerate_hint=hint, steered=steered)
        )
        session.task = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

        def _clear_pending_on_done(t: asyncio.Task) -> None:
            # Still waiting while a turn runs: this one goes on as its retry, whose answer takes
            # them. The turn's end settles what no answer took (`replaced_attempt.settle`).
            if session._pending_variants and not session.running:
                if not t.cancelled() and t.exception() is None:
                    logger.warning("Regenerate: pending variants not consumed by flush, discarding")
                session._pending_variants = []

        task.add_done_callback(_clear_pending_on_done)
        # However the replayed turn ends, nothing is left for a later turn to retake.
        task.add_done_callback(lambda _t: retakes.close_retakes(retake_key))
    state.push_sessions_update()
    return web.json_response({"ok": True})


def _rows_of(rows: list[dict]) -> list[dict] | None:
    """The rows a version keeps of its answer, as they were written, without the versions the
    answer's first message holds; ``None`` when they are past :data:`_ROWS_CAP` (the version then
    keeps its text alone)."""
    kept = [{k: v for k, v in r.items() if k not in ("variants", "variant_idx")} for r in rows]
    try:
        size = len(json.dumps(kept, default=str))
    except (TypeError, ValueError):
        return None
    return copy.deepcopy(kept) if size <= _ROWS_CAP else None


def _versions_with(own: list[dict], rows: list[dict] | None = None) -> list[dict]:
    """The versions a fresh answer takes, the answer it replaces among them (uncapped; the caller
    keeps the last ``_MAX_VARIANTS``): *own* is that answer's messages, a tool-using answer's
    segments around its calls included.

    The versions are kept on the first message that holds them, the one a fresh answer's first
    settled segment took them on (``chat_runner._flush_segment``), and the answer replaced is kept
    whole, its segments' text joined. When it is the version written last, it takes that place,
    which held only its first segment; when an earlier version is on screen (switched to), every
    version is already kept as it was written."""
    holder = next((m for m in own if isinstance(m.get("variants"), list)), own[0])
    versions = list(holder.get("variants") or [])
    whole = "\n\n".join(text for text in (str(m.get("content") or "") for m in own) if text)
    answer: dict = {"content": whole, "ts": own[0].get("ts", "")}
    # Its rows as written (*rows*, the answer's every message, its calls among them), so a switch
    # back to it shows it whole (`api_chat_session_switch_variant`).
    kept = _rows_of(rows) if rows else None
    if kept:
        answer["rows"] = kept
    at = holder.get("variant_idx")
    if not versions:
        versions = [answer]
    elif not isinstance(at, int) or at == len(versions) - 1 or not 0 <= at < len(versions):
        versions[-1] = answer
    return versions


def _versions_it_holds(rows: list[dict]) -> list[dict]:
    """The versions of an answer that a failed try's *rows* hold, without the try's own text: it was
    asked in that answer's place, and took them with its first words."""
    holder = next((m for m in rows if isinstance(m.get("variants"), list)), None)
    if holder is None:
        return []
    versions = [v for v in holder["variants"] if isinstance(v, dict)]
    at = holder.get("variant_idx")
    own = at if isinstance(at, int) and 0 <= at < len(versions) else len(versions) - 1
    return versions[:own] + versions[own + 1 :]


def _show_version(
    session: _ChatSession, at: int, holder: dict, versions: list[dict], idx: int
) -> dict:
    """Show the version *idx* of the answer whose first message, at *at*, is *holder*: the turn's
    rows are swapped for the version's own (its text alone, as one message, for a version that
    kept none), and the rows it leaves are kept as the version that was on screen, so switching
    back shows them whole. A tool-using answer is several rows: replacing only its first message's
    text left the other version's calls and later text in the turn, which a reload drew as that
    version. What was sent into the turn is among those rows, and stays for a version that kept
    none. Returns the message that holds the versions now."""
    msgs = session.messages
    start = at
    while start > 0 and not starts_a_turn(msgs[start - 1]):
        start -= 1
    end = at + 1
    while end < len(msgs) and not starts_a_turn(msgs[end]):
        end += 1
    shown = holder.get("variant_idx")
    if not isinstance(shown, int) or not 0 <= shown < len(versions):
        shown = len(versions) - 1
    leaving = _rows_of(msgs[start:end])
    if leaving and isinstance(versions[shown], dict):
        versions[shown] = {**versions[shown], "rows": leaving}
    chosen = versions[idx]
    rows = chosen.get("rows")
    if isinstance(rows, list) and any(
        isinstance(r, dict) and r.get("role") == "assistant" for r in rows
    ):
        new_rows = [copy.deepcopy(r) for r in rows if isinstance(r, dict)]
    else:
        one = {k: v for k, v in holder.items() if k not in ("variants", "variant_idx")}
        one["content"] = chosen.get("content", "")
        one["ts"] = chosen.get("ts", holder.get("ts", ""))
        one.pop("meta", None)
        new_rows = [*_sent_into(msgs[start:end]), one]
    first = next(r for r in new_rows if r.get("role") == "assistant")
    first["variants"] = versions
    first["variant_idx"] = idx
    msgs[start:end] = new_rows
    return first


async def api_chat_session_switch_variant(request: web.Request) -> web.Response:
    """POST /api/chat/sessions/{session}/switch-variant — switch which regenerated variant is active."""  # noqa: E501

    state: DashboardState = request.app["state"]
    name = request.match_info["session"]
    session = state._sessions.get(name)
    if not session:
        return web.json_response({"error": "not found"}, status=404)

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "invalid JSON"}, status=400)
    try:
        idx = int(body.get("index"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return web.json_response({"error": "invalid index"}, status=400)

    async with session._lock:
        if session.running:
            return web.json_response({"error": "session is running"}, status=409)

        target = None
        for at in range(len(session.messages) - 1, -1, -1):
            m = session.messages[at]
            if m.get("role") == "assistant" and m.get("variants"):
                target = m
                break
        if target is None:
            return web.json_response({"error": "no variants"}, status=400)
        raw_target_variants = target.get("variants")
        variants: list[dict] = (
            list(raw_target_variants)  # type: ignore[arg-type]
            if isinstance(raw_target_variants, list)
            else []
        )
        if idx < 0 or idx >= len(variants):
            return web.json_response({"error": "index out of range"}, status=400)

        chosen = variants[idx]
        if not isinstance(chosen, dict):
            return web.json_response({"error": "corrupt variant entry"}, status=400)
        target_dict: dict = _show_version(session, at, target, variants, idx)
        session._dirty = True
        await _persist_history_off_thread(state, session, "switch-variant")
        sel().log_api_access(
            caller="dashboard",
            operation="chat.switch_variant",
            outcome="allowed",
            source="dashboard",
            resources=session.key,
        )
        _bc, _ = redact_exfiltration_urls(target_dict["content"])
        _bc, _ = redact_credentials(_bc)
        state.broadcast_ws(
            "chat_variant_switch",
            # `whole`: the turn's rows were swapped for the version's, so a page reads them again.
            {
                "session": session.key,
                "index": idx,
                "count": len(variants),
                "content": _bc,
                "whole": True,
            },
        )
        return web.json_response({"ok": True, "index": idx})


def _turn_rows(msgs: list[dict], start: int) -> list[dict]:
    """The rows of the turn ``msgs[start]`` started: every row after it, up to the next row that
    starts a turn."""
    end = next(
        (i for i in range(start + 1, len(msgs)) if starts_a_turn(msgs[i])),
        len(msgs),
    )
    return msgs[start + 1 : end]


def _sent_into(rows: list[dict]) -> list[dict]:
    """The rows of *rows*, one turn's, that a person sent into it while it ran."""
    return [m for m in rows if (m.get("meta") or {}).get(STEERED)]


async def _new_message(
    session: _ChatSession, body: dict, content: str, pastes: list
) -> tuple[str, str] | web.Response:
    """The id and digest of the message a resend sends in the edited one's place: its own
    (``client_message_id``, a new one each time), so a resend sent twice runs once. Else the
    answer: a repeat of a resend the chat took already changes nothing, and an id of another shape
    is refused, before anything changes."""
    message_id = chat_intake.message_id_of(body)
    if isinstance(message_id, chat_intake.Refusal):
        return message_id.response()
    edits = {key: body.get(key) for key in ("ts", "index", "rewind", "again")}
    digest = chat_intake.body_digest(content, "", "", {**edits, PASTES: pastes})
    repeat = await chat_intake.repeat_of(session, message_id, digest)
    return (message_id, digest) if repeat is None else _resent(repeat)


def _resent(repeat: chat_intake.Receipt | chat_intake.Refusal) -> web.Response:
    """The answer to a resend the chat took already: its receipt again, or the refusal of other
    words under its id."""
    if isinstance(repeat, chat_intake.Refusal):
        return repeat.response()
    return web.json_response({"ok": True, "rewound": 0, **repeat.answer()})


#: What a message carries that its text does not say, kept when she edits it: the files she
#: attached, the knowledge items and artifacts she @-mentioned (each read by the turn off her row:
#: ``chat_runner._turn_attachments``, ``referenced_content``), and how she said it.
_CARRIED = ("files", "knowledge", "artifacts", "input_origin")
#: What the chat writes of a message as it takes it in, which the new row gets of its own.
_TAKEN_IN = (chat_intake.MESSAGE_ID, chat_intake.RECEIPT)


def _in_its_place(
    stored: dict, same: bool, text: str, pastes: list, from_a_widget: bool
) -> tuple[str, list, dict]:
    """What is sent in a stored row's place: its words, its pasted blocks, and its row's meta.

    Sent again as it is (*same*), her message is sent as its row was stored: its own words (a
    widget's payload, an optimized message's text, which her bubble does not show) and all it
    carried, its pasted blocks among them. Edited, it is *text* and *pastes*, and keeps only what
    it carries that its text does not say (:data:`_CARRIED`): the widget's label, the words before
    an optimize and ``own_words`` describe the old text. A widget's message keeps its marker."""
    meta = stored.get("meta")
    kept = {k: v for k, v in (meta if isinstance(meta, dict) else {}).items() if k not in _TAKEN_IN}
    if same:
        own = str(stored.get("content") or text)
        text, pastes = redact_credentials(redact_exfiltration_urls(own)[0])[0], []
    else:
        kept = {k: kept[k] for k in _CARRIED if k in kept}
    if from_a_widget:
        kept[WIDGET_ACTION] = True
    return text, pastes, kept


def _resend_taken(
    state: DashboardState,
    session: _ChatSession,
    message: str,
    message_id: str,
    digest: str,
    pastes: list,
    carried: dict,
) -> chat_intake.Receipt:
    """Take the message a resend sends in the edited one's place in, the one way a message enters
    a chat, as a new message: its row's time is when the chat took it in, which its receipt says.
    Checked for a repeat just before, under the chat's lock, with the chat idle, so it starts the
    turn the caller starts. *carried* is what its row keeps of the one it replaces
    (:func:`_in_its_place`), a widget's marker among it (``own_words.WIDGET_ACTION``)."""
    meta: dict = {**carried, **(_redact_meta({PASTES: pastes}) if pastes else {})}
    taken = chat_intake.take_in(
        state,
        session,
        chat_intake.Intake(
            message=message,
            message_id=message_id,
            body_digest=digest,
            meta=meta or None,
            attended=True,
        ),
    )
    if isinstance(taken, chat_intake.Refusal) or taken.duplicate:
        raise RuntimeError("a resend checked under the chat's lock was taken in twice")
    return taken


async def api_chat_session_edit_resend(request: web.Request) -> web.Response:
    """POST /api/chat/sessions/{session}/edit-resend — edit a user message and resend.

    Sent again as it is (Rewind to here, or a resend she did not change), her message runs its
    turn again, and when the attempt that turn made finished steps that may have changed something
    nothing runs until the owner says yes (``repeated_steps.ask_first``), as Retry asks. The page
    says it is sending the message again (``again``), since what it shows of a message is not
    always the row's own words; a body that carries the row's own words is that too. An edited
    message is a new one, and is sent as it is asked.
    """
    state: DashboardState = request.app["state"]
    name = request.match_info["session"]
    session = state._sessions.get(name)
    if not session:
        return web.json_response({"error": "not found"}, status=404)

    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "invalid JSON"}, status=400)

    index = body.get("index")
    ts = body.get("ts")
    rewind = bool_field(body, "rewind", default=False)
    again = bool_field(body, "again", default=False)
    confirmed = string_field(body, "confirm")
    # The page's mark that the message came from a widget only takes grants away: ORed below.
    page_says_widget = bool_field(body, "widget_action", default=False)
    content = (body.get("content") or "").strip()
    if not content:
        return web.json_response({"error": "content is required"}, status=400)
    # The blocks she pasted into it (`own_words.PASTES`), which the page sends in their markers'
    # place and beside it, as every send does: her row keeps them, so her bubble shows each as its
    # chip. One whose marker the message still holds is refused, as a send's is
    # (`chat_handlers.api_chat`): the agent would read the marker and never what she pasted.
    pastes = pastes_of(body)
    if (unsent := left_as_marker(content, pastes)) is not None:
        return json_error("paste_not_expanded", status=400, error_extra={"paste": unsent})
    named = await _new_message(session, body, content, pastes)
    if isinstance(named, web.Response):
        return named
    message_id, digest = named

    async with session._lock:
        if session.running:
            return web.json_response({"error": "session is running"}, status=409)
        # And again where nothing waits before the message is taken in: a resend sent twice, the
        # second waiting on this lock for the first, cuts the chat once.
        if (repeat := chat_intake.repeat_now(session, message_id, digest)) is not None:
            return _resent(repeat)

        msgs = session.messages

        # Locate the user message to edit, as a graceful cascade so the edit never
        # dead-ends: (1) by ts, (2) by a valid user-message index, (3) the LAST user
        # message. "Edit & resend" always targets the most recent user turn from the
        # composer, so the final fallback is the right target — and it makes the
        # endpoint robust to a client whose optimistic turn had no ts yet.
        target = -1
        if ts:
            target = next(
                (i for i, m in enumerate(msgs) if m.get("ts") == ts and m.get("role") == "user"), -1
            )
        if (
            target < 0
            and isinstance(index, int)
            and 0 <= index < len(msgs)
            and msgs[index].get("role") == "user"
        ):
            target = index
        if target < 0:
            target = next(
                (i for i in range(len(msgs) - 1, -1, -1) if msgs[i].get("role") == "user"), -1
            )
        if target < 0:
            return web.json_response({"error": "no user message to edit"}, status=400)
        index = target

        # 🔴 AN EDIT OF AN EARLIER TURN ALWAYS REWINDS — the flag cannot opt out of it. Without
        # the retention below, `del messages[index:]` removes every later exchange with no trail,
        # and without the provider reset the agent goes on answering from a history that still
        # holds them. The inline editor sent no `rewind`, this answered
        # `{"rewound": 0}`, and the later turn was gone from disk. So `rewind` from the body can
        # only ADD a rewind (a last-turn edit may ask to keep its old answer); whether a later
        # user turn exists is decided here, where the transcript is.
        rewind = rewind or any(m.get("role") == "user" for m in msgs[index + 1 :])

        _bc, _ = redact_exfiltration_urls(content)
        _bc, _ = redact_credentials(_bc)
        # Her message sent again as it is runs the turn it started again, and the attempt that turn
        # made goes with the rows below: what it did that may have changed something runs again
        # only on her yes to exactly those steps. An edited message is a new one.
        same = again or str(msgs[index].get("content") or "").strip() in (content, _bc)
        asked = (
            await repeated_steps.ask_first(
                state,
                session,
                msgs[index],
                _turn_rows(msgs, index),
                request=request,
                operation="chat.rewind" if rewind else "chat.edit_resend",
                confirm=confirmed,
            )
            if same
            else repeated_steps.RunAgain([])
        )
        if asked.answer is not None:
            return asked.answer

        # True rewind (fork-and-swap under the same slot): snapshot the discarded
        # tail — the edited turn's old content + every message AFTER it — as a
        # `rewound` chain (the variants pattern at message level, capped like
        # `_MAX_VARIANTS`), then re-attach it to the freshly-appended edited message
        # below. edit-resend deletes `messages[index:]` and re-appends, so the chain
        # (which may already exist on the edited turn from a prior rewind) has to be
        # carried across the delete. Resetting the provider below makes the next turn
        # rebuild context from the truncated transcript, so the agent never
        # references the undone answers. A plain edit of the LAST user turn takes
        # neither step: its old answer is replaced and the provider absorbs the resend.
        retained = 0
        carried_rewound: list[dict] = []
        if rewind:
            edited_old = msgs[index]
            _rw = edited_old.get("rewound")
            carried_rewound = list(_rw) if isinstance(_rw, list) else []
            tail = [dict(m) for m in msgs[index:] if m.get("role") in ("user", "assistant")]
            # count = messages after the edited user turn (the tail the user loses)
            retained = max(0, len(tail) - 1)
            if tail:
                carried_rewound.append(
                    {"messages": tail, "ts": datetime.now(tz=timezone.utc).isoformat()}
                )
                if len(carried_rewound) > _MAX_REWIND_SNAPSHOTS:
                    carried_rewound = carried_rewound[-_MAX_REWIND_SNAPSHOTS:]

        # A widget's message sent again (as it is, edited, or by Rewind's genui label) stays one:
        # none of its links become the user's, and the new row keeps the marker.
        from_a_widget = came_from_a_widget(msgs[index].get("meta")) or page_says_widget
        # Sent again as it is, her message is sent as its row was stored (`_in_its_place`).
        _bc, pastes, carried = _in_its_place(msgs[index], same, _bc, pastes, from_a_widget)
        del session.messages[index:]
        session._dirty = True

        taken = _resend_taken(state, session, _bc, message_id, digest, pastes, carried)
        if not from_a_widget:
            take_in_the_users_links(request.get("app", ""), session.key, _bc)
        if rewind and carried_rewound:
            session.messages[-1]["rewound"] = carried_rewound

        await _persist_history_off_thread(state, session, "edit-resend")

        sel().log_api_access(
            caller="dashboard",
            operation="chat.rewind" if rewind else "chat.edit_resend",
            outcome="allowed",
            source="dashboard",
            resources=session.key,
            # Her yes, and to what: the steps she was told this run may repeat.
            metadata=asked.audit,
        )

        # Fork-and-swap: reset the provider so the next run_chat's `is_new` path
        # rebuilds context from the truncated transcript (the running provider owns
        # its own history and doesn't know we truncated the dashboard list). Only on
        # rewind — the last-turn path relies on the provider absorbing the resend.
        if rewind:
            await state.sessions.reset(_history_key_for(session.key))
            state.broadcast_ws(
                "chat_rewound",
                {"session": session.key, "index": index, "retained": retained},
            )

        task = asyncio.create_task(run_chat(state, session, _bc, regenerate_hint=asked.told))
        session.task = task
        state._background_tasks.add(task)
        task.add_done_callback(state._background_tasks.discard)

        def _on_done(t: asyncio.Task) -> None:
            if not t.cancelled() and t.exception() is not None:
                logger.error(
                    "edit-resend run_chat failed for %s", session.key, exc_info=t.exception()
                )

        task.add_done_callback(_on_done)

    state.push_sessions_update()
    return web.json_response({"ok": True, "rewound": retained, **taken.answer()})
