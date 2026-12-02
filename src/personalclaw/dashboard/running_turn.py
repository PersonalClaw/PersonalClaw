"""What a chat's running turn can be asked to do besides finish: take a steer, or move.

**A steer.** A message sent into a running turn reaches it only when the turn's runtime pulls
it in (``SessionManager.set_steer_drains``). The composer offers Steer only while that is so —
the chat's run state says it (``steerable``) — and says Queue otherwise, so its words are what the
message does (:func:`set_steer_drains`).
Every door sends one through :func:`steer`, and the runtime says when it takes one
(``EVENT_STEER``): then, and only then, it is her row in the chat (:func:`take_steer`), where the
turn took it. One the turn does not take runs next from the queue, and is written once, then.

**A move.** The chat's agent, its agent CLI, its model, its reasoning effort and its working
directory each decide the runtime its turns run on, and changing one rebuilds that runtime. The
working directory is where the runtime's tools work: its shell starts there and a relative path
is read and written there, and a runtime fixes it when it is built, as an agent CLI's process is
started there. Between turns that is all a change does. During a turn it rebuilt the runtime
under the turn, and the turn died with no word said: its approval card stayed answerable, a steer
went to the queue, and her message was never answered.

So every door that makes such a change (the routing chip, the composer's pickers and its Working
directory prompt, any API caller, a send that names an agent for a chat that has none, and an
OpenAI-compatible request that names another agent for its session) comes through :func:`rebind`,
under one rule. A door that names a saved agent says what changes with :func:`to_agent`, and one
that names a folder with :func:`to_folder`. The change is hers, and it is
about the message the chat is answering. The running turn ends as stopped: a pending approval is
answered cancelled, as a Stop answers it, and its runtime is asked to stop. Her message is then
answered again on the new runtime, as the same turn, and the chat says so where the conversation
is. Not when the turn had finished a call that may have changed something, or ended while one was
still running: the new runtime is handed her messages and never that call, so it could make it
again, and nobody is there to say yes to that (``repeated_steps.ask_first``). That turn ends
saying so, with Retry, which asks. A turn that had given its answer when the change landed keeps
it, and the change applies from her next message.

The change itself is made when the old turn has ended, never under it, so what the old turn
records about itself (its audit rows, its hooks, its usage) names the runtime it ran on.

A door whose running turn is not the asker's to move does not ask for one. The send door refuses
to name an agent while the chat answers, and so does the OpenAI-compatible endpoint, whose
running turn is another request's: its caller is waiting for the agent it named.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from personalclaw.config.loader import AppConfig, resolve_session_workspace
from personalclaw.dashboard import (
    chat_defaults,
    chat_phase,
    chat_reactions,
    repeated_steps,
    turn_endings,
)
from personalclaw.dashboard.chat_intake import MESSAGE_ID, RECEIPT, STEERED_INTO
from personalclaw.dashboard.chat_queue import shown
from personalclaw.dashboard.chat_utils import (
    _history_key_for,
    _redact_for_display,
    persisted_history_key,
)
from personalclaw.memory_locality import folder_on_record
from personalclaw.own_words import OWN_WORDS, PASTES, WIDGET_ACTION, came_from_a_widget
from personalclaw.security import redact_credentials, redact_exfiltration_urls
from personalclaw.sel import sel
from personalclaw.turn_source import STEERED

if TYPE_CHECKING:
    from personalclaw.dashboard.state import DashboardState, _ChatSession

logger = logging.getLogger(__name__)

#: The session fields that say which runtime a turn runs on, and the binding a page adopts.
BINDING_FIELDS = (
    "agent",
    "model",
    "acp_provider",
    "acp_provider_agent",
    "reasoning_effort",
    "workspace_dir",
)

#: What the chat says when an agent CLI took a steer into its answer and then refused it: her row is
#: in the chat already, so the message runs next as its own turn, without a second one.
STEER_NOT_TAKEN_NOTICE = (
    "The agent did not take your message into that answer, so it answers it next."
)


@dataclass
class Rebinding:
    """A change to what answers a chat: the session fields it sets, and the meta-line keys it
    persists with them (so the session resumes on it after a restart)."""

    fields: dict[str, Any]
    persisted: dict[str, Any] = field(default_factory=dict)

    def then(self, later: Rebinding) -> Rebinding:
        """This change followed by *later*, as one: a page that changes the agent and the
        effort in one pick sends two requests, and both are hers."""
        return Rebinding({**self.fields, **later.fields}, {**self.persisted, **later.persisted})


def to_agent(session: _ChatSession, agent_name: str) -> Rebinding:
    """The change that hands *session* to the saved agent *agent_name*, whichever door asks.

    *agent_name* is the agent's name in the config, or an agent CLI's ``provider_agent``. An agent
    CLI discovered and picked for the session goes with the change, and so does the note that one
    could not be restored: the saved agent answers now, and a choice made by name is no fallback to
    report. The working directory becomes the agent's own when it declares one, and an agent that
    declares none leaves the session's where it is (``resolve_session_workspace``), so a folder
    the session was bound to is not moved out from under it. A chat in a project that binds a
    folder keeps the folder it works in whatever its new agent declares: the project's folder
    comes before the agent's.
    """
    workspace_dir = session.workspace_dir
    try:
        cfg = AppConfig.load()
        matched = agent_name if agent_name in cfg.agents else None
        if agent_name and not matched:
            for key, profile in cfg.agents.items():
                if profile.provider_agent == agent_name:
                    matched = key
                    break
        if matched:
            workspace_dir = resolve_session_workspace(
                cfg,
                matched,
                session.workspace_dir,
                project_folder=chat_defaults.project_folder(session.project_id),
            )
    except Exception:
        logger.warning("Failed to resolve agent bindings for %r", agent_name, exc_info=True)
    return Rebinding(
        fields={
            "agent": agent_name,
            "acp_provider": "",
            "acp_provider_agent": "",
            "_acp_meta_binding": "",
            "workspace_dir": workspace_dir,
        },
        persisted={"agent": agent_name, "acp_provider": "", "acp_provider_agent": ""},
    )


def to_folder(folder: str) -> Rebinding:
    """The change that has a chat work in *folder*: its runtime's tools, its shell and the
    relative paths they read and write, and the memory the folder keeps (``memory_locality``).
    Persisted with it, so a restart before her next message does not put the chat back where it
    was: as the folder it records, which is none for the workspace
    (``memory_locality.folder_on_record``)."""
    return Rebinding(
        fields={"workspace_dir": folder}, persisted={"workspace_dir": folder_on_record(folder)}
    )


def once_moved(session: _ChatSession, name: str) -> Any:
    """What the field *name* of *session* reads once the change waiting for its running turn to end
    is made (:func:`apply_pending_move`): that change's value when it sets one, else the field's."""
    change = session._rebinding
    if change is not None and name in change.fields:
        return change.fields[name]
    return getattr(session, name)


async def move_to_agent(state: DashboardState, session: _ChatSession, agent_name: str) -> bool:
    """Hand *session* to the saved agent *agent_name* (:func:`to_agent`, made by :func:`rebind`).
    Returns True when it moved a running turn."""
    return await rebind(state, session, to_agent(session, agent_name))


class TurnEndedBeforeItsPrompt(asyncio.CancelledError):
    """The turn was stopped, or moved to another runtime, before its prompt went out: it asks
    nothing, and ends the way a turn cancelled before its runtime reported a stop reason ends."""


def set_steer_drains(
    state: DashboardState, session: _ChatSession, session_key: str, takes: bool
) -> list[str]:
    """Declare whether the turn running now takes a steer (``SessionManager.set_steer_drains``,
    whose answer it returns), and say so to every page of the chat: its run state's ``steerable``
    (``chat_phase``)."""
    stranded = state.sessions.set_steer_drains(session_key, takes)
    session._takes_steers = takes
    chat_phase.restate(state, session)
    return stranded


def steer(
    state: DashboardState,
    session: _ChatSession,
    message: str,
    *,
    ts: str = "",
    own_words: str | None = None,
    heard: bool = False,
    pastes: Sequence[Mapping[str, Any]] = (),
    message_id: str = "",
    receipt: Mapping[str, Any] | None = None,
    steered_into: str = "",
    from_a_widget: bool = False,
    reaction: Mapping[str, Any] | None = None,
) -> bool:
    """Send *message* into the turn running on *session*: True when that turn takes steers, so it
    will (``SessionManager.add_steer``); False when the caller queues it instead.

    What the send says of it is kept for her row, written when the turn takes it
    (:func:`take_steer`): when she sent it (*ts*), the words of it she typed when it holds more
    (*own_words*, ``own_words.OWN_WORDS``), that it was dictated (*heard*), and the blocks she
    pasted into it (*pastes*, ``own_words.PASTES``), which the message holds in their markers'
    place and her row shows as their chips. So are its id (*message_id*), what its send was
    answered (*receipt*) and the message whose turn it joins (*steered_into*), which the row keeps
    (``chat_intake``) and a requeue carries, and whether it came from a widget (*from_a_widget*,
    ``own_words.WIDGET_ACTION``), which its row keeps so a resend of it grants none of its links."""
    if not state.sessions.add_steer(_history_key_for(session.key), message):
        return False
    meta: dict[str, Any] = {"input_origin": "voice"} if heard else {}
    if own_words is not None:
        meta[OWN_WORDS] = own_words
    if pastes:
        meta[PASTES] = [dict(p) for p in pastes]
    if from_a_widget:
        meta[WIDGET_ACTION] = True
    if reaction:
        meta[chat_reactions.REACTION] = dict(reaction)
    if message_id:
        meta.update({MESSAGE_ID: message_id, RECEIPT: dict(receipt or {})})
        meta[STEERED_INTO] = steered_into
    session._steers.append({"text": message.strip(), "ts": ts, "meta": meta})
    return True


def take_steer(state: DashboardState, session: _ChatSession, text: str) -> dict[str, Any]:
    """Write the steer *text* the running turn has just taken (``EVENT_STEER``) as her row in the
    chat, where it now is: after what the answer said before it, before what it says next. Returns
    the row, which keeps the time she sent it and what her send said of its words (:func:`steer`).

    The one place a steer becomes a row, whichever runtime took it. Every open page of the chat is
    told (``chat_user_message`` with ``steer``), so it shows her message there too."""
    sent = next((s for s in session._steers if not s.get("taken") and s["text"] == text), {})
    sent["taken"] = True
    meta = {**sent.get("meta", {}), STEERED: True}
    session.append("user", text, "msg msg-u", ts=sent.get("ts", ""), meta=meta)
    row = session.messages[-1]
    words, _ = redact_exfiltration_urls(text)
    words, _ = redact_credentials(words)
    state.broadcast_ws(
        "chat_user_message",
        {
            "session": session.key,
            "content": _redact_for_display(words),
            "ts": row["ts"],
            "steer": True,
            # Its id, so a page shows it as the message it sent rather than as another.
            **({"message_id": meta[MESSAGE_ID]} if meta.get(MESSAGE_ID) else {}),
            # The blocks she pasted into it, so her bubble shows each as its chip, as on a reload.
            **({PASTES: meta[PASTES]} if meta.get(PASTES) else {}),
            # A widget's message says so live, as its row does on a reload.
            **({WIDGET_ACTION: True} if came_from_a_widget(meta) else {}),
            # A reaction's line is drawn as its row is on a reload.
            **chat_reactions.carried_by([{"meta": meta}]),
        },
    )
    return row


def _owed(sent: list[dict[str, Any]], text: str) -> dict[str, Any]:
    """The record of the steer *text* a turn ended owing, taken off *sent*: one it never took,
    else one it took (an agent CLI refused it after it was written), else none."""
    for taken in (False, True):
        for i, record in enumerate(sent):
            if record["text"] == text and bool(record.get("taken")) is taken:
                return sent.pop(i)
    return {}


def end_steers(
    state: DashboardState, session: _ChatSession, session_key: str, client: object
) -> None:
    """The turn is over: its runtime pulls no more, so a steer sent from here on queues.

    The buffer is emptied too (a steer aimed at THIS answer must not surface inside an unrelated
    later turn), but what comes back is not discarded, and neither is what an ACP turn pulled but
    could not write to the CLI (a rejected frame, a dead process, the per-turn cap): both feeders
    end on ONE visible path, so "undeliverable" means one thing for every runtime.

    A steer she was told was accepted must not evaporate. It is requeued, which is what
    ``mid_turn_policy: steer`` promises on a runtime that cannot take one ("fall back to queue —
    never drop, never cancel"): the chat's drain takes it as the very next turn, and the
    ``queue_push`` echo puts it in the composer's queue strip, where it can be read and cancelled.
    Each is written once: the drain writes one the turn never took, with the words her send kept
    (:func:`steer`). One an agent took and then refused is her row already (:func:`take_steer`),
    so it runs without a second one, and the chat says why (:data:`STEER_NOT_TAKEN_NOTICE`).
    """
    stranded = list(set_steer_drains(state, session, session_key, False))
    undelivered = getattr(client, "undelivered_steers", None)
    if callable(undelivered):
        try:
            stranded.extend(t for t in (undelivered() or []) if t)
        except Exception:
            logger.debug("undelivered steer read failed", exc_info=True)
    sent, session._steers = session._steers, []
    refused = False
    for text in stranded:
        record = _owed(sent, text)
        on_record = bool(record.get("taken"))
        said = record.get("meta", {})
        try:
            qid = session.queue_append(
                text,
                own_words=said.get(OWN_WORDS),
                on_record=on_record,
                pastes=said.get(PASTES) or (),
                attended=True,  # the owner's steer, typed where they are
                message_id=said.get(MESSAGE_ID, ""),  # still the message its send was answered for
                receipt=said.get(RECEIPT),
                from_a_widget=said.get(WIDGET_ACTION) is True,
            )
        except Exception:
            logger.warning("failed to requeue an undelivered steer", exc_info=True)
            continue
        refused = refused or on_record
        state.broadcast_ws(
            "queue_push",
            {
                "session": session.key,
                **shown(session.queued(qid)),
                "ts": datetime.now(timezone.utc).isoformat(),
                "queue_id": qid,
                # Which steer of hers it is, so the page's note that it is on its way goes.
                "message_id": session.queued(qid)[MESSAGE_ID],
            },
        )
        # WARNING, not info: the HTTP caller was already told `{"steered": true}`, so this is a
        # promise the turn did not keep. The default gateway log level is WARNING (measured: an
        # isolated run recorded zero INFO lines), and a broken promise nobody can see in the log
        # is the same defect one layer up.
        logger.warning(
            "steer was NOT delivered to the running turn — requeued for the next one "
            "(session=%s)",
            session_key,
        )
    if refused:
        session.append("notice", STEER_NOT_TAKEN_NOTICE, "msg msg-notice")
        state.broadcast_ws(
            "chat_message",
            {"session": session.key, "role": "notice", "content": STEER_NOT_TAKEN_NOTICE},
        )


def end_if_stopped_or_moved(session: _ChatSession) -> None:
    """Called the moment before a turn's prompt goes out. A Stop or a move that landed while the
    turn was being put together found nothing on the runtime to stop, so the turn ends here,
    where its prompt used to go out after her Stop and be answered."""
    if session._rebinding is not None or session._stop_asked:
        raise TurnEndedBeforeItsPrompt


async def rebind(state: DashboardState, session: _ChatSession, change: Rebinding) -> bool:
    """Make *change* to what answers *session*. Returns True when it moved a running turn.

    Between turns it is made at once and the runtime is rebuilt for the next turn. During one,
    the turn is stopped and the change waits for its end (:func:`apply_pending_move`).
    """
    key = _history_key_for(session.key)
    if not session.running:
        _set(session, change)
        await state.sessions.reset(key)
        # Announced once the old runtime is gone, so no session is said to run on a runtime it
        # could not be moved to.
        _announce(state, session, change)
        return False
    held = session._rebinding
    session._rebinding = change if held is None else held.then(change)
    # Asked by her: a runtime the stop has to kill ended the turn she moved, not a fault, so the
    # turn neither retries itself nor says it lost its connection.
    session._stop_asked = True
    outcome = await state.sessions.stop_turn(key, force=False, preserve_queue=True)
    if outcome == "idle" and session._stop_state == "idle":
        # Nothing was in flight on the runtime: the turn is before its prompt (it ends there,
        # `end_if_stopped_or_moved`) or past its answer (which stands), and no stop was made of it.
        session._stop_asked = False
    sel().log_tool_invocation(
        session_key=key,
        agent=getattr(session, "agent", "") or "personalclaw",
        source="dashboard",
        tool_name="dashboard_stop",
        tool_kind="command",
        tool_input=None,
        outcome=outcome,
        metadata={"session": session.key, "moved": sorted(change.fields)},
    )
    state.push_sessions_update()
    return True


async def say_moved(
    state: DashboardState,
    session: _ChatSession,
    session_key: str,
    answered: bool,
    send_again: Callable[[list[str]], None],
    attempt: Callable[[], tuple[dict[str, Any], list[dict[str, Any]]]],
    *,
    told: bool = True,
) -> bool:
    """End a turn she moved, where the conversation is. False when the turn was not moved.
    The chat's channel thread is told only when it was *told* of the turn
    (``chat_runner._the_thread_told``): a thread that never saw it hears nothing of its move.

    An answer the turn gave (*answered*: its runtime ended it with an answer, not a cancel) stands,
    and the change applies from her next message. Otherwise her message is asked again on the new
    runtime as the same turn (*send_again*), once, with each steer the attempt took, in order: their
    rows follow her message, so the conversation a fresh runtime is handed leaves them out. A retry
    the turn already queued for itself is that one. Not when the attempt it made (*attempt*: the
    row that started the turn and the rows it wrote) finished a call that may have changed
    something, or ended while one was still running (``repeated_steps.ask_first``): the turn ends
    in the error that says so, which carries Retry. The chat says which, and its linked channel
    hears the same line.
    """
    change = session._rebinding
    if change is None:
        return False
    owed = not answered or session._last_turn_errored
    to = answering_label(session, change)
    if owed and not (session._queue and session._queue[0].get("retry")):
        started_by, rows = attempt()
        asked = await repeated_steps.ask_first(state, session, started_by, rows, request=None)
        if not asked.runs:
            note = turn_endings.moved_without_answering_notice(
                to, len(asked.steps), running=any(s.running for s in asked.steps)
            )
            turn_endings.say_the_turn_has_no_answer(state, session, note)
            if told:
                _tell_channel(state, session_key, note)
            return True
        send_again([r.get("content") or "" for r in rows if (r.get("meta") or {}).get(STEERED)])
    note = (
        turn_endings.moved_turn_notice(to) if owed else turn_endings.moved_after_answer_notice(to)
    )
    session.append("notice", note, "msg msg-notice")
    state.broadcast_ws("chat_message", {"session": session.key, "role": "notice", "content": note})
    if told:
        _tell_channel(state, session_key, note)
    return True


def _tell_channel(state: DashboardState, session_key: str, note: str) -> None:
    """Say *note* on the channel the chat is linked to, in the background."""
    told = asyncio.ensure_future(state.tell_linked_channel(session_key, note))
    state._background_tasks.add(told)
    told.add_done_callback(state._background_tasks.discard)


async def apply_pending_move(
    state: DashboardState, session: _ChatSession, session_key: str
) -> None:
    """Make the change a turn was moved for, now that it has ended and before the chat's next
    turn starts: the old runtime goes, then the change is made. Nothing awaits between the change
    and the caller's next step, so no turn can start on the old binding."""
    if session._rebinding is None:
        return
    try:
        await state.sessions.reset(session_key)
    except Exception:
        logger.warning("Failed to retire the runtime session %s was moved off", session_key)
    # Taken after the wait, so a change made during it is made too.
    change, session._rebinding = session._rebinding, None
    if change is not None:
        _set(session, change)
        _announce(state, session, change)


def answering_label(session: _ChatSession, change: Rebinding) -> str:
    """What answers *session* once *change* is made, as the chat names it: the agent, and the
    model, reasoning effort or folder when the change set one."""
    after = {name: getattr(session, name, "") or "" for name in BINDING_FIELDS}
    after.update({k: v for k, v in change.fields.items() if k in BINDING_FIELDS})
    if after["acp_provider"]:
        from personalclaw.providers.image_input import agent_label

        who = after["acp_provider_agent"] or agent_label(after["acp_provider"])
    else:
        from personalclaw.agents.defaults import DEFAULT_NATIVE_AGENT_NAME

        who = after["agent"] or DEFAULT_NATIVE_AGENT_NAME
    if "model" in change.fields and change.fields["model"] != (session.model or ""):
        who = f"{who} on {after['model'] or 'its default model'}"
    if "reasoning_effort" in change.fields and change.fields["reasoning_effort"] != (
        session.reasoning_effort or ""
    ):
        who = f"{who} at {after['reasoning_effort'] or 'its default'} reasoning effort"
    if "workspace_dir" in change.fields and change.fields["workspace_dir"] != (
        session.workspace_dir or ""
    ):
        who = f"{who} in {folder_label(after['workspace_dir'])}"
    return who


def folder_label(folder: str) -> str:
    """A chat's folder as the chat names it: its path, or "the workspace" for the one every chat
    starts in (``config.loader.default_workspace_dir``)."""
    from personalclaw.config.loader import default_workspace_dir

    workspace = default_workspace_dir()
    return "the workspace" if not folder or (workspace and folder == workspace) else folder


def _set(session: _ChatSession, change: Rebinding) -> None:
    for name, value in change.fields.items():
        setattr(session, name, value)


def _announce(state: DashboardState, session: _ChatSession, change: Rebinding) -> None:
    """Persist what *session* now runs on and tell every surface that shows it."""
    if change.persisted and state.conversation_log:
        try:
            state.conversation_log.update_metadata(
                persisted_history_key(state.conversation_log, session.key), change.persisted
            )
        except Exception:
            logger.warning(
                "Failed to persist the binding of session %s", session.key, exc_info=True
            )
    state.push_sessions_update()
    # Every open page of the chat shows what now answers it, whoever made the change, and the
    # Settings → Models chain its next turn on Auto takes, which its folder decides.
    from personalclaw.dashboard.chat_runner import auto_chain_name  # circular: it imports this

    state.broadcast_ws(
        "session_binding",
        {
            "session": session.key,
            **{name: getattr(session, name, "") or "" for name in BINDING_FIELDS},
            "auto_chain": auto_chain_name(session),
        },
    )
