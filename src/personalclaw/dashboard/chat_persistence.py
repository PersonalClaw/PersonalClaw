"""Session persistence — save, restore, history prefix."""

import json
import logging
import re
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from personalclaw import chat_record, memory_locality
from personalclaw.agent import agents_dir
from personalclaw.chat_traces import TEMPORARY
from personalclaw.config.loader import AppConfig
from personalclaw.constants import DASHBOARD_SESSION_PREFIX
from personalclaw.dashboard import chat_phase, chat_queue, replaced_attempt
from personalclaw.dashboard.chat_forget import (
    forget_ended_temporary_chats,
    forget_if_ended,
    forget_temporary_chat,
)
from personalclaw.dashboard.chat_utils import (
    _normalize_model,
    apply_task_mode,
    candidate_history_keys,
    persisted_history_key,
    resolve_history_key,
)
from personalclaw.dashboard.state import DashboardState, _ChatSession
from personalclaw.history import (
    CREATED_BY_APP_META_KEY,
    RECORDED_KEY,
    listed_title,
    recorded_key_of,
)
from personalclaw.security import redact_credentials, redact_exfiltration_urls, redact_for_display
from personalclaw.task_modes import VALID_TASK_MODES
from personalclaw.tasks import project_defaults
from personalclaw.transcript_rewrites import messages_unchanged
from personalclaw.turn_source import TURN_STARTS, source_of


def _load_providers_raw() -> list[dict]:
    """Load the raw providers array from config.json."""
    try:
        from personalclaw.config.loader import config_path

        path = config_path()
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            return data.get("providers", [])
    except Exception:
        pass
    return []


def _build_agent_model_map() -> dict[str, str]:
    """Map each agent's name and file-stem to its configured model.

    Lets sessions without a persisted ``model`` resolve the model their agent
    would use. Keyed by both ``name`` and filename stem so either form found in
    session metadata resolves.
    """
    model_map: dict[str, str] = {}
    try:
        for f in agents_dir().glob("*.json"):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                model = data.get("model", "")
                if data.get("name"):
                    model_map[data["name"]] = model
                model_map[f.stem] = model
            except (json.JSONDecodeError, OSError):
                continue
    except Exception:
        logger.debug("Failed to build agent model map", exc_info=True)
    return model_map


def _model_matches_provider(model: str) -> bool:
    """Check if a persisted session model is compatible with the active provider.

    On restore, a session may carry a model pinned by a provider the user has since
    swapped out (e.g. a ``claude-*`` model when the active provider now speaks a
    different family) — that model would fail at call time, so the caller drops it and
    the chat runs on its binding in Settings → Models, following every later rebind. It
    used to pin the first provider's own ``model`` in its place: a choice nobody made, which
    then outranked the binding for the life of the chat.

    The check is provider-agnostic: it asks whether the active provider TYPE serves
    the model's family, using the shared, data-driven family→type map in
    :func:`personalclaw.llm.catalog.model_family_provider_types` (no vendor name is
    hard-coded here). When the family is unknown, or the active provider's type isn't
    in the map, the model is accepted (permissive — never strand a restorable model
    on a guess)."""
    if not model:
        return True
    from personalclaw.llm.catalog import model_family_provider_types

    owning_types = model_family_provider_types(model)
    if not owning_types:
        return True  # unrecognized family → accept
    providers = _load_providers_raw()
    if not providers:
        return True
    active_type = providers[0].get("type", "")
    # ``acp`` agent-runtimes can front any model family (they proxy a CLI), so they
    # never disqualify a persisted model.
    return active_type in owning_types or active_type == "acp"


def _redact_value(v: object) -> object:
    """Redact a single value recursively (str, dict, list, or passthrough)."""
    if isinstance(v, str):
        v, _ = redact_exfiltration_urls(v)
        v, _ = redact_credentials(v)
        return v
    if isinstance(v, dict):
        return _redact_meta(v)
    if isinstance(v, list):
        return [_redact_value(i) for i in v]
    return v


def _redact_meta(meta: dict) -> dict:
    """Recursively redact string values in meta dict (credentials + URLs)."""
    out: dict = {}
    for k, v in meta.items():
        out[k] = _redact_value(v)
    return out


logger = logging.getLogger(__name__)

# Reasoning-effort is no longer a fixed PClaw scale — each backend declares its
# OWN effort options (native: low/medium/high/max; ACP: whatever configOptions.
# effort advertises, e.g. minimal/xhigh). Persisted JSON is untrusted input and
# the value flows into a subprocess CLI arg / set_config_option value, so instead
# of a value allowlist we enforce a strict FORMAT: a short lowercase-alnum token
# (no spaces/shell metachars), which admits any real backend value while blocking
# injection. "" = default. Re-exported by chat_handlers for the API validator.
_REASONING_EFFORT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")


def _validate_reasoning_effort(raw: object) -> str:
    """Return *raw* if it's a safe reasoning_effort token, else "".

    Enforces a format (not a fixed value set) so any backend-declared effort is
    accepted while a tampered/corrupted metadata file cannot smuggle spaces or
    shell metacharacters into a subprocess ``--effort`` arg / config value.
    """
    if raw == "" or raw is None:
        return ""
    if isinstance(raw, str) and _REASONING_EFFORT_RE.match(raw):
        return raw
    if raw:  # truthy but malformed — log so we notice corruption
        logger.warning("Discarding invalid persisted reasoning_effort: %r", raw)
    return ""


def _permission_resolved(m: dict) -> bool:
    """Whether a ``permission`` row records a DECISION (its ``cls`` carries ``resolved``)."""
    try:
        cls = json.loads(m.get("cls") or "")
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(cls, dict) and bool(cls.get("resolved"))


def _persistable(msgs: list[dict], *, final: bool = False) -> list[dict]:
    """The subset of *msgs* that :func:`save_session_to_history` will actually write.

    Exactly once, because the overwrite guard counts what will be written: a second copy
    of this rule would compare a padded buffer length against a filtered disk length and
    let a shorter transcript through. Held back, and only these:

    * the answer still streaming — the turn settles it, and the save that follows writes
      it. A ``final`` save (the gateway is stopping; nothing will settle it) writes it
      as far as it got, because the user was reading it.
    * an approval still waiting for an answer — a request, not yet a record. Once
      decided it is the permanent record of a security decision and is written like any
      other message (it used to be dropped either way, so resolved approvals vanished
      from their chats on every restart).
    * a ``queued`` placeholder for a message that has not been sent yet.
    """
    out: list[dict] = []
    for m in msgs:
        role = m.get("role", "assistant")
        if role == "streaming":
            if final and m.get("content"):
                out.append({**m, "role": "assistant"})
        elif role == "queued":
            continue
        elif role == "permission" and not _permission_resolved(m):
            continue
        else:
            out.append(m)
    return out


#: Meta-line keys a session can carry without anyone having written to it — the structural
#: ones plus everything ``POST /api/chat/sessions`` sets from the create request. Used by
#: :func:`save_session_to_history` to tell a message-less conversation someone actually
#: titled/pinned/coloured/filed (persist it — #2969) from a pristine empty tab (don't).
_CREATE_TIME_META_KEYS = frozenset(
    {
        "_type",
        "created_at",
        "last_consolidated",
        "memory_mode",
        "model",
        "agent",
        "mode",
        "reasoning_effort",
        "workspace_dir",
        "project_id",
        "project_defaults",
        "task_mode",
        "tab_id",
        "app",
        CREATED_BY_APP_META_KEY,
        # The key the transcript is (`ConversationLog._file_stem`): every save writes it.
        RECORDED_KEY,
    }
)


def _persisted_message_count(state: DashboardState, history_key: str) -> int:
    """How many transcript messages the PERSISTED side already holds for *history_key*.

    The disk-side half of "does this buffer hold more than the file does?" — the
    question :func:`save_session_to_history` has to answer before overwriting a
    transcript, and which it used to answer from ``session._resumed_count``, an
    IN-MEMORY count. Reads the single file the write is about to replace (not
    ``read_messages_chained``, which spans rotated siblings and would over-count into a
    permanent refusal). ``ConversationLog`` mtime-caches the parse, so on the hot path
    this is a ``stat``.

    An unreadable file answers ``0`` — fail OPEN, never refuse a live write because the
    disk misbehaved. Same posture as :func:`session_key_exists`, for the same reason.
    """
    log = state.conversation_log
    if log is None:
        return 0
    try:
        return len(log.read_messages(history_key))
    except Exception:  # noqa: BLE001 — an unreadable log must not block a live write
        logger.warning("persisted message count failed for %s", history_key, exc_info=True)
        return 0


def _another_chats_transcript(
    state: DashboardState, session: _ChatSession, history_key: str
) -> bool:
    """Whether the transcript under *history_key* is another chat's than *session*'s.

    A transcript records the tab id of the chat it is: its first save writes the chat's own,
    and a session minted for a kept chat (opened, restored, resumed) takes on the one its record
    holds (``DashboardState.get_or_create_session``). A session whose tab id differs is another
    chat that came to have the same name: two gateways on one home that opened a chat in the
    same second before either saved, or a save still on its way for a chat deleted and then
    named again. A transcript that records no tab id (an import, an older version) names no
    chat, so the guards after this one decide its save as they always have.

    An unreadable record answers ``False``, as the count guard does: a disk that misbehaves
    never costs a live write, and a record nobody can read names no other chat.
    """
    log = state.conversation_log
    if log is None:
        return False
    try:
        held = log.get_metadata(history_key).get("tab_id")
    except Exception:  # noqa: BLE001 — an unreadable record cannot name another chat
        logger.warning("the record of %s could not be read before a save", history_key)
        return False
    own = getattr(session, "_tab_id", "")
    if not (isinstance(held, str) and held and own) or held == own:
        return False
    logger.error(
        "chat %s was not saved: the transcript kept as %s is another chat's (tab %s, this one"
        " is %s), and it is kept as it is; this chat's turns are held in memory only",
        session.key,
        history_key,
        held,
        own,
    )
    return True


def save_all_sessions_to_history(state: DashboardState) -> None:
    """Save all active sessions to history — the LAST save before the gateway stops.

    Called on shutdown and before a self-update restart. ``final`` because no turn gets to
    finish after it: an answer still streaming is written as far as the user saw it.

    A Temporary chat's session ends here, so it is forgotten instead of saved: its transcript,
    its files and its uploads are deleted (``chat_forget.forget_temporary_chat``).
    """
    for session in list(state._sessions.values()):
        try:
            if session.memory_mode == TEMPORARY:
                forget_temporary_chat(state, session, why="its gateway stopped")
                continue
            save_session_to_history(state, session, force=True, final=True)
        except Exception:
            logger.error("Shutdown: failed to save session %s", session.key, exc_info=True)


def _saved_row(m: dict) -> dict:
    """One transcript row as it is saved. What is not the owner's (a reply, a tool's output) has
    its credentials and exfiltration links masked, its meta and a permission row's decision are
    redacted, and it keeps where it came from as that was recorded when the row was taken in
    (``turn_source``): a save writes no source of its own. It used to write the dashboard's on
    every row, so a channel's turns read as typed in the dashboard. The rows a version of an
    answer keeps (``chat_regenerate._show_version``) are saved by it too, so they are masked as
    the transcript's are and a version switched in after a reload reads as its rows did."""
    role = m.get("role", "assistant")
    content = m.get("content", "")
    if role not in ("user", "system"):
        content, _ = redact_exfiltration_urls(content)
        content, _ = redact_credentials(content)
    entry: dict = {"role": role, "content": content, "ts": m.get("ts", ""), **source_of(m)}
    if m.get("variants"):
        entry["variants"] = [_saved_version(v) for v in m["variants"] if isinstance(v, dict)]
        entry["variant_idx"] = m.get("variant_idx", 0)
    # Rewind tails (the retained discarded messages from an edit-and-replay). Redacted like
    # variants; tolerant of the pre-rewind shape. Clean-break field under the pre-1.0 banner:
    # old sessions simply lack it.
    if m.get("rewound"):
        rewound = _redact_rewound(m["rewound"])
        if rewound:
            entry["rewound"] = rewound
    cls_val = m.get("cls", "")
    if role == "system" and cls_val:
        entry["cls"] = cls_val
    elif role == "permission":
        # The decision lives in `cls` (request id, tool input, risk, `resolved`), so a
        # permission row without it would come back as a bare title.
        entry["cls"] = json.dumps(_redact_meta(json.loads(cls_val)))
    if m.get("meta"):
        entry["meta"] = _redact_meta(m["meta"])
    return entry


def _saved_version(v: dict) -> dict:
    """A version of an answer as it is saved: its text masked as a reply's is, and each row it
    keeps of its answer (``chat_regenerate._show_version``) saved as a transcript row is."""
    vc, _ = redact_exfiltration_urls(v.get("content", ""))
    vc, _ = redact_credentials(vc)
    kept = {**v, "content": vc}
    if isinstance(v.get("rows"), list):
        kept["rows"] = [_saved_row(r) for r in v["rows"] if isinstance(r, dict)]
    return kept


def _attach_variants(session: _ChatSession, m: dict) -> None:
    """Copy variant history from a persisted message onto the session's last message, with redaction."""  # noqa: E501
    if m.get("variants"):
        session.messages[-1]["variants"] = [  # type: ignore[assignment]
            {
                **v,
                "content": redact_credentials(redact_exfiltration_urls(v.get("content", ""))[0])[0],
            }
            for v in m["variants"]
            if isinstance(v, dict)
        ]
        session.messages[-1]["variant_idx"] = m.get("variant_idx", 0)


def _redact_snapshot_message(m: dict) -> dict:
    """Redact one message dict inside a rewind tail snapshot.

    Keeps only the fields the read-only tail viewer renders (role, content, ts,
    cls, meta), and where the message came from, which a fork of the tail copies
    (``turn_source``); applies the same credential/URL passes as the main
    transcript for non-user roles.
    """
    role = m.get("role", "assistant")
    content = m.get("content", "")
    if role not in ("user", "system"):
        content, _ = redact_exfiltration_urls(content)
        content, _ = redact_credentials(content)
    out: dict = {"role": role, "content": content, "ts": m.get("ts", ""), **source_of(m)}
    if m.get("cls"):
        out["cls"] = m["cls"]
    if m.get("meta"):
        out["meta"] = _redact_meta(m["meta"])
    return out


def _redact_rewound(raw: object) -> list[dict]:
    """Redact a rewind-tail chain for persistence/rehydration.

    Tolerant of the pre-rewind shape (non-list / missing key → empty). Each entry
    is ``{"messages": [<redacted msg dicts>], "ts": <ISO>}``.
    """
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for snap in raw:
        if not isinstance(snap, dict):
            continue
        snap_msgs = snap.get("messages")
        if not isinstance(snap_msgs, list):
            continue
        out.append(
            {
                "messages": [
                    _redact_snapshot_message(sm) for sm in snap_msgs if isinstance(sm, dict)
                ],
                "ts": snap.get("ts", ""),
            }
        )
    return out


def _attach_rewound(session: _ChatSession, m: dict) -> None:
    """Copy a rewind tail chain onto the session's last message, tolerantly.

    Missing/old-shape key = today's behaviour (pre-rewind sessions load
    unchanged — the plan's one clean-break field under the pre-1.0 banner).
    """
    out = _redact_rewound(m.get("rewound"))
    if out:
        session.messages[-1]["rewound"] = out


def _seed_transcript(state: DashboardState, session: _ChatSession, history_key: str) -> None:
    """Load the WHOLE persisted transcript of *history_key* into *session*'s buffer.

    The transcript half of :func:`continue_kept_chat`, the one loader for every chat that
    comes back. It is never a window. The save rewrites the
    whole file FROM this buffer, so a message left out here is a message the next save
    deletes — and it was: the boot restore kept the last 500, the open-from-disk path the
    last 200, the next turn then went unsaved (the guard saw "buffer ≤ disk") and the
    shutdown flush forced the window over the file, dropping every older message.

    Every field of every line comes back — ``cls`` (a stop card's state, an approval's
    decision), ``meta`` (tool output, citations, telemetry) and where the line came from
    (``turn_source``) included. Resume used to rebuild each line with a guessed ``cls`` and
    no ``meta``, and the next save wrote the stripped copy over the file.

    Replayed without broadcasting: loading history is not live activity, and a
    ``chat_message`` frame per loaded row would replay the whole chat into every open tab.
    ``_disk_older_count`` is what legacy cross-restart chaining keeps in OLDER sibling
    files of the same tab, which the conversation shows first but this session never
    writes.
    """
    log = state.conversation_log
    if log is None:
        return
    own = log.read_messages(history_key)
    session._disk_older_count = max(0, len(log.read_messages_chained(history_key)) - len(own))
    for m in own:
        role = m.get("role", "assistant")
        cls = m.get("cls") or ("msg msg-u" if role == "user" else "msg msg-a")
        content = m.get("content", "")
        if role != "user":
            content, _ = redact_exfiltration_urls(content)
            content, _ = redact_credentials(content)
        session.append(
            role,
            content,
            cls,
            ts=m.get("ts", ""),
            broadcast=False,
            meta=_redact_meta(m["meta"]) if m.get("meta") else None,
            source=source_of(m),
        )
        _attach_variants(session, m)
        _attach_rewound(session, m)
    session.drain()
    session._resumed_count = len(session.messages)
    session._dirty = False


def _restore_runtime_binding(state: DashboardState, session: _ChatSession, meta: dict) -> None:
    """Restore a session's RUNTIME binding from its persisted metadata line.

    Part of :func:`continue_kept_chat`, the one loader. The restore paths each had their
    own copy once, and they had silently drifted: only the targeted path read
    ``acp_provider``, so a gateway restart, which went through the BULK path, always
    brought the session back on the native axis. Two independent readers of one contract
    is how a restore ends up half-implemented; there is now one.

    ``_acp_meta_binding`` records what the meta line ASKED the runtime to be, whether
    or not the binding was honoured, so the first turn after a restore can say so
    rather than resolving on a different axis in silence. The task mode goes through
    ``apply_task_mode`` (never a bare attribute write) because the mode is TWO writes —
    the session's posture and the runtime's tool gate — and restoring only the first
    would bring back a "plan" session whose tools still run.
    """
    _acp_prov = meta.get("acp_provider")
    if isinstance(_acp_prov, str) and _acp_prov:
        session._acp_meta_binding = _acp_prov
        if _acp_prov.startswith("acp:"):
            session.acp_provider = _acp_prov
            _acp_pa = meta.get("acp_provider_agent")
            session.acp_provider_agent = _acp_pa if isinstance(_acp_pa, str) else ""
    # A chat in the workspace records no folder (`memory_locality.folder_on_record`): it works in
    # the workspace of the home it is in, as a new chat does (`api_chat_session_create`).
    session.workspace_dir = memory_locality.restored_folder(meta)
    # The project this chat belongs to (issue 314). Restored HERE rather than in either caller,
    # for the reason this helper exists at all: the two restore paths had already drifted once over
    # `acp_provider`, and a gateway restart goes through the BULK path — which is precisely the
    # path a project↔chat binding has to survive.
    #
    # A string check, not just truthiness: this is read back from a file a user can hand-edit, and
    # `/api/projects/<id>/linked` compares it with `!=` against a project id. A non-string here
    # would make every comparison false and empty the Chats list in a way that looks like the bug
    # this fixes.
    _pid = meta.get("project_id")
    if isinstance(_pid, str) and _pid:
        session.project_id = _pid
    # The copy of its project's defaults it took when it was made, read back through the one
    # reader, so a hand-edited record yields defaults of the closed table or none.
    session.project_defaults = project_defaults.taken_from(meta.get("project_defaults"))
    if meta.get("mode"):
        session.mode = meta["mode"]
    # Re-normalized against the closed set on read, so a hand-edited meta line can
    # only ever yield a real mode (and never a silently un-gated one).
    _tm = meta.get("task_mode")
    if isinstance(_tm, str) and _tm in VALID_TASK_MODES:
        apply_task_mode(state, session, _tm)


def _rehydrate_session_from_history(
    state: DashboardState, session_name: str, *, include_archived: bool = False
) -> _ChatSession | None:
    """The kept chat *session_name*, opened from disk for a READER, or ``None`` when no chat is
    kept under it (so callers can fall through to other delivery paths without creating a
    phantom empty tab).

    The chat itself is loaded where every session is made
    (:meth:`DashboardState.get_or_create_session`, through :func:`continue_kept_chat`); what
    this adds is the reader's answer for a chat that is not there to open: never persisted, a
    Temporary chat whose session ended, or an archived chat.

    *include_archived* opens a session whose metadata carries ``closed``: for the chat a Trust
    opens for a conversation a channel runs itself, which is writable because "archival is not
    deletion". Readers keep the default (``False``) — for them ``closed`` still means "not
    resident", which is what makes an archived chat absent from the UI.
    """
    if not state.conversation_log:
        return None
    if session_name in state._sessions:
        return state._sessions[session_name]
    # Resolve the canonical persisted key provider-agnostically: a channel-provider
    # thread (Slack/Discord/…) persists under its own bare key; a dashboard session
    # under the dashboard: namespace. Ask the log which one actually has metadata
    # rather than assuming a key shape.
    history_key = resolve_history_key(state.conversation_log, session_name)
    if not history_key:
        return None
    meta = state.conversation_log.get_metadata(history_key)
    # No metadata → session was never persisted. Don't create a phantom session.
    if not meta:
        return None
    # A Temporary chat that is not running here has ended: it is forgotten, never reopened.
    if forget_if_ended(state, session_name):
        return None
    if meta.get("closed") and not include_archived:
        return None
    session = state.get_or_create_session(session_name)
    logger.info("Rehydrated session %s (%s) from history", session_name, session.title)
    return session


def kept_chat(state: DashboardState, name: str) -> tuple[str, dict | None] | None:
    """What is kept on disk for a chat named *name*: ``None`` when nothing is, else the key of
    its transcript, the file a chat of that name saves to (``persisted_history_key``), with its
    record (its metadata, ``{}`` when it has none), or ``None`` for a record that cannot be read
    (``chat_record``).

    Kept means the file is there, whatever its first line says: a save rewrites that file, so a
    chat made for it must hold what it holds. A disk that cannot say whether it is there answers
    kept and unreadable. A Temporary chat that is not running here has ended, so it is forgotten
    now (``chat_forget.forget_if_ended``) and nothing is kept.
    """
    log = state.conversation_log
    if log is None or forget_if_ended(state, name):
        return None
    key = persisted_history_key(log, name)
    try:
        if not log.has_log(key):
            return None
        chat_record.read(log._path(key))  # a record that cannot be read opens the chat read-only
        return key, log.get_metadata(key)
    except OSError:
        logger.warning("the record of chat %s could not be read", name, exc_info=True)
        return key, None


def open_kept_chat(
    state: DashboardState,
    session: _ChatSession,
    key: str,
    record: dict | None,
    *,
    memory_mode: str | None = None,
) -> None:
    """Make *session*, which :meth:`DashboardState.get_or_create_session` is making for a kept
    chat's name, that chat, before it is open here: its record and whole transcript
    (:func:`continue_kept_chat`). A *memory_mode* other than the kept chat's is refused
    (``ValueError``), as for a chat already open.

    That method is the one place a session is made, so every way a chat comes back (the start's
    restore, opening a chat from the list, resume) and every caller that names its session (a
    loop's workers and planner, a client of the OpenAI-compatible endpoint, a schedule's chat)
    continues the kept chat. A session made blank for a kept name was saved over the transcript:
    a loop worker the watchdog re-armed after a restart lost every turn before it at the stop.

    A record or transcript that cannot be read does not keep its owner out of the chat (it is
    opened, as a disk that misbehaves never locks anyone out of a chat that is there), but the
    chat then holds none of what is kept, so it never writes over it: every save from it is
    refused (:func:`save_session_to_history`), and what is kept stays as it is. Nor is it opened
    as a Temporary chat, whose end deletes the chat's transcript.
    """
    if record is not None:
        try:
            continue_kept_chat(state, session, key, record)
        except Exception:  # noqa: BLE001 — answered below: the chat holds none of it
            logger.warning("chat %s could not be loaded from %s", session.key, key, exc_info=True)
        else:
            if memory_mode not in (None, session.memory_mode):
                raise ValueError(
                    f"Session {session.key!r} already exists with "
                    f"memory_mode={session.memory_mode!r}"
                )
            return
    if session.memory_mode == TEMPORARY:
        raise ValueError(f"Session {session.key!r} already exists and could not be read")
    session._kept_unread = True
    logger.error(
        "chat %s was opened without what is kept as %s, which could not be read; it is kept as"
        " it is, and this chat's turns are held in memory only",
        session.key,
        key,
    )


def kept_mode(transcript: Path) -> str:
    """The memory mode a kept chat comes back in, read as every reader of it reads it
    (``history.read_memory_mode``), so the next save writes back what the chat records: its mode,
    and ``persistent`` for a chat that records none. A first line that cannot say it keeps nothing
    (it may be a newer write this build cannot read), so the chat comes back in its record's mode
    only when that keeps nothing too (Incognito, Temporary), and otherwise in
    :data:`~personalclaw.memory_writes.UNREADABLE`, which keeps nothing: never ``persistent``."""
    from personalclaw.history import read_memory_mode
    from personalclaw.memory_writes import PERSISTENT, RESTRICTED_MODES, UNREADABLE

    known = {PERSISTENT, *RESTRICTED_MODES}
    mode = read_memory_mode(transcript)
    if mode is None:
        return PERSISTENT
    if mode in known:
        return mode
    try:
        record = chat_record.read(transcript)
    except chat_record.ChatRecordUnreadable:
        record = None
    held = record.get("memory_mode") if record is not None else None
    return held if held in RESTRICTED_MODES else UNREADABLE


def _restore_voice(session: _ChatSession, meta: dict) -> None:
    """The meta line's voice onto *session*: its reply style, the chosen style that went away that
    this chat has already said so about (``reply_style.notice_once``, so a restart does not say it
    again), its own explanations choice, and Bring in helpers turned off. Each is re-normalized on
    read, so a hand-edited meta line can only ever yield a well-formed choice."""
    if meta.get("reply_style") or meta.get("reply_style_noticed"):
        from personalclaw.reply_style import normalize_choice

        session.reply_style = normalize_choice(meta.get("reply_style"))
        session._reply_style_noticed = normalize_choice(meta.get("reply_style_noticed"))
    if meta.get("explain"):
        from personalclaw import explanations

        session.explain = explanations.normalize_choice(meta.get("explain"))
    # Bring in helpers, kept only when she turned it off: anything else on the line is on.
    if meta.get("helpers") is False:
        session.helpers = False


def _voice_meta(session: _ChatSession) -> dict[str, str]:
    """What *session*'s meta line holds of its voice, each written only when the conversation
    states it, matching every other field: an inheriting session adds no key."""
    out: dict[str, str] = {}
    if session.reply_style:
        out["reply_style"] = session.reply_style
    noticed = getattr(session, "_reply_style_noticed", "")
    if noticed:
        out["reply_style_noticed"] = noticed
    if getattr(session, "explain", ""):
        out["explain"] = session.explain
    return out


def _helpers_meta(session: _ChatSession) -> dict[str, bool]:
    """What *session*'s meta line holds of Bring in helpers: ``False`` when she turned it off, and
    no key while it is on, as every other field is written only when it says something."""
    return {} if getattr(session, "helpers", True) else {"helpers": False}


def _place_meta(session: _ChatSession) -> dict[str, object]:
    """What *session*'s meta line holds of its place in the list and its looks there: the folder,
    the pin and the colours, each written only when set."""
    out: dict[str, object] = {}
    if session.folder_id:
        out["folder_id"] = session.folder_id
    if session.pinned:
        out["pinned"] = True
    if session.color_index is not None:
        out["color_index"] = session.color_index
    if session.color_theme:
        out["color_theme"] = session.color_theme
    return out


def continue_kept_chat(
    state: DashboardState, session: _ChatSession, history_key: str, meta: dict
) -> None:
    """Make *session* the kept chat whose record (*meta*) and transcript are under
    *history_key*: every field of the record a save writes back, and the whole transcript.

    THE one loader for a chat that comes back, whichever way it comes back.
    :meth:`DashboardState.get_or_create_session` calls it for every session it makes for a
    kept chat's name (the start's restore, opening a chat from the list, resume, and every
    caller that names its session: a loop's workers and planner, a client of the
    OpenAI-compatible endpoint, a schedule's chat), and resume calls it for a body that names
    another kept chat than its path. A save rebuilds the whole record and rewrites the whole
    transcript from the session it saves, so a field this leaves out is a field the next save
    drops, and a message it leaves out is a message the next save deletes. Each way back used
    to restore its own subset of the record (opening a chat from the list left out its colour
    theme and its voice choice, resume its tags, lifecycle, project, task mode and reasoning
    effort), and every caller that named its session restored none of it: a loop worker the
    watchdog re-armed after a restart started blank, and the stop's save replaced the kept
    transcript with the one turn since.
    """
    log = state.conversation_log
    if log is None:
        return
    from personalclaw.dashboard.chat_title import _title_without_a_model, keeps_to_its_own_model

    session.memory_mode = kept_mode(log._path(history_key))
    if not meta.get("title") and keeps_to_its_own_model(state, session):
        # A chat that keeps nothing is called by its mode, as its title chore calls it. One saved
        # before that chore ran (its gateway stopped or died in between) records no title, and
        # the chat list's fallback is its first message: the chat's words in its header and tab,
        # in the record the next save writes and in the line the restore logs.
        raw_title = _title_without_a_model(session)
    else:
        # The name the chat list shows (`history.listed_title`). Titles may have been
        # auto-generated by an LLM (_generate_title_via_provider) and are surfaced on the
        # dashboard, so apply the same redaction passes used on assistant content before
        # setting. Defence-in-depth — the title author is trusted-ish (our own agent process),
        # but the generation input is user content, so a prompt injection could craft a title
        # with an exfiltration URL or leaked credential.
        raw_title, _ = redact_exfiltration_urls(listed_title(log, history_key))
        raw_title, _ = redact_credentials(raw_title)
    session.title = raw_title
    session._titled = bool(raw_title)
    if meta.get("created_at"):
        session.created_at = meta["created_at"]
    if meta.get("agent"):
        session.agent = meta["agent"]
    if meta.get("model"):
        normalized = _normalize_model(meta["model"])
        if _model_matches_provider(normalized):
            session.model = normalized
        else:
            session.model = ""
    elif session.agent:
        try:
            cfg = AppConfig.load()
            pc = cfg.agents.get(session.agent)
            provider_name = pc.provider_agent if pc and pc.provider_agent else session.agent
            session.model = _build_agent_model_map().get(provider_name, "")
        except Exception:
            logger.debug("Failed to resolve model for kept chat %s", session.key, exc_info=True)
    if meta.get("reasoning_effort"):
        session.reasoning_effort = _validate_reasoning_effort(meta["reasoning_effort"])
    # Runtime binding: the ephemeral discovered-ACP override (per-session, never in
    # config), the workspace, the session mode and the task mode.
    _restore_runtime_binding(state, session, meta)
    if meta.get("folder_id"):
        session.folder_id = meta["folder_id"]
    if meta.get("pinned"):
        session.pinned = True
    if meta.get("color_index") is not None:
        session.color_index = meta["color_index"]
    if meta.get("color_theme"):
        session.color_theme = meta["color_theme"]
    _restore_voice(session, meta)
    raw_tags = meta.get("tags")
    if isinstance(raw_tags, list):
        session.tags = [str(t) for t in raw_tags if isinstance(t, str) and t]
    raw_bookmarks = meta.get("bookmarks")
    if isinstance(raw_bookmarks, list):
        session.bookmarks = [t for t in raw_bookmarks if isinstance(t, str) and t]
    # Session lifecycle. Tolerant: an old session has none of these keys and
    # reads as an active, never-yet-touched, non-exempt session.
    _lc = meta.get("lifecycle")
    if isinstance(_lc, str) and _lc in ("active", "archived"):
        session.lifecycle = _lc
    _la = meta.get("last_activity_at")
    if isinstance(_la, (int, float)):
        session.last_activity_at = float(_la)
    if meta.get("never_archive"):
        session.never_archive = True
    if meta.get("forked_from") is not None:
        session.forked_from = meta["forked_from"]
    # Restore the persisted side-chat buffer (transcript only; settled state).
    _side_meta = meta.get("side")
    if isinstance(_side_meta, dict) and _side_meta.get("messages"):
        from personalclaw.dashboard.side_state import SideState

        session._side = SideState.from_dict(_side_meta)
    _seed_transcript(state, session, history_key)
    # The turn a killed gateway left without an ending: the chat says what became of it.
    chat_phase.say_if_cut(session)
    # What waited in it when the gateway stopped: it waits again, sent by nothing on its own.
    chat_queue.rebuild(session, chat_record.read(log._path(history_key)))


def queue_keeper(state: DashboardState, session: _ChatSession) -> Callable[[dict[str, list]], bool]:
    """What writes what waits in *session* into its record (``chat_queue.keep_in_record``): under
    the key its transcript is saved under, once that transcript is there, and never for a chat a
    save would not write (:func:`save_session_to_history`): one that ended, one whose kept record
    could not be read, or a transcript that is another chat's. Says whether it wrote."""

    def keeper(waiting: dict[str, list]) -> bool:
        log = state.conversation_log
        if log is None or _has_ended(state, session) or getattr(session, "_kept_unread", False):
            return False
        key = persisted_history_key(log, session.key)
        if not log.has_log(key) or _another_chats_transcript(state, session, key):
            return False
        try:
            wrote = chat_record.update(log._path(key), waiting)
        except chat_record.ChatRecordUnreadable:
            logger.warning("the record of %s could not be read: its queue is not kept", key)
            return False
        log._invalidate_cache(key)
        return wrote

    return keeper


def resolve_session(state: DashboardState, name: str):
    """Return the in-memory session for *name*, rehydrating from disk on miss.

    Org actions (tag/folder/pin/color) target sessions chosen from the chat
    history list, which now surfaces disk-only sessions (not in memory after a
    restart). A bare ``state._sessions.get`` 404s on those, so editing tags on
    an older chat silently fails. Returns None only if never persisted.
    """
    return state._sessions.get(name) or _rehydrate_session_from_history(state, name)


def session_key_exists(state: DashboardState, name: str) -> bool:
    """THE owner of "does this session key exist, and may it be written?".

    ``True`` when *name* addresses a real chat session — resident in
    ``state._sessions``, or holding a conversation log FILE on disk. ``False`` when the
    key names nothing at all: never created, or hard-deleted by
    ``api_chat_session_delete`` (which unlinks that file).

    **Why a writer needs this and cannot just call get_or_create_session.**
    ``state.get_or_create_session`` mints a blank session on a name MISS — which is
    correct for the paths that own creation (``POST /api/chat/sessions``, a fork, a
    channel thread, a loop) and wrong for every path where the name arrived from a
    CLIENT. There, a miss means the client is addressing something that is not there,
    and creating it turns "delete" into "close": a stale tab, a retried request or a
    queued send re-materialises a conversation the user destroyed, minus everything
    the original carried. Measured before this helper existed: ``POST /api/chat``
    naming a hard-deleted key answered **200** and put the key back in
    ``GET /api/chat/sessions`` with an empty transcript.

    **The predicate is FILE PRESENCE, and deliberately neither of its two neighbours.**
    Not :func:`resolve_session` — that answers ``None`` for an ARCHIVED (``closed``)
    session, because a soft-closed chat is not resident; but archival is not deletion,
    ``api_chat_session_resume`` exists to reopen one, and refusing a write there would
    be a brand-new refusal on live user data. And not "has readable metadata" either:
    :func:`resolve_history_key` collapses "no metadata" and "I could not READ the
    metadata" into the same ``None``, so asking it would 404 a session whose file is
    right there the moment a read fails — measured with a ``get_metadata`` that raises
    ``OSError``. So the question is put to :meth:`ConversationLog.has_log`, a bare
    ``Path.exists()`` that no unreadable byte and no corrupt first line can defeat.
    A broken disk degrades to the old permissive behaviour; a hard-deleted key, whose
    file is gone, is still refused.

    Provider-agnostic without assuming a key SHAPE: both candidate keys are tried — the
    bare one (a channel-provider thread persists under its own key, exactly as the
    channel app wrote it) and the ``dashboard:`` form. The pair now comes from
    :func:`~personalclaw.dashboard.chat_utils.candidate_history_keys`, which
    :func:`resolve_history_key` reads too, so the two cannot disagree about which files
    belong to a key — it used to be built inline in both places.
    """
    if name in state._sessions:
        return True
    # A Temporary chat whose session ended exists no more, whatever is left on disk: a send to it
    # must not mint it again (`chat_forget.forget_if_ended` forgets what is left).
    if forget_if_ended(state, name):
        return False
    try:
        log = state.conversation_log
        if log is None:
            return True  # no log configured — absence is unprovable, so don't refuse
        return any(log.has_log(k) for k in candidate_history_keys(name))
    except Exception:  # noqa: BLE001 — an unreadable log must not refuse a live send
        logger.warning("session existence check failed for %s", name, exc_info=True)
        return True


def chat_has_ended(state: DashboardState, key: str) -> bool:
    """Whether *key* names a dashboard chat that is gone: deleted, or a Temporary chat, which ended
    with the gateway that ran it (:func:`session_key_exists`). The owner's own key, and any other
    (a channel's conversation), names none."""
    from personalclaw.session_keys import DASHBOARD_UI

    if not key.startswith(DASHBOARD_SESSION_PREFIX) or key == DASHBOARD_UI:
        return False
    return not session_key_exists(state, key.removeprefix(DASHBOARD_SESSION_PREFIX))


def why_no_report_reaches(state: DashboardState, key: str) -> str:
    """Why the dashboard chat *key* names cannot be handed the report of a helper a restart took
    back, or ``""`` when it can (``subagent_waiting.take_back``): no chat is kept under it any more
    (:func:`session_key_exists`: it was deleted, or it was a Temporary chat, which ended with the
    gateway that ran it). One kept but not open here is opened, so its report is handed to it; an
    archived one stays closed, and its report reaches the owner as a notification. Any other key
    (a channel's conversation) is answered where its report is delivered."""
    if not key.startswith(DASHBOARD_SESSION_PREFIX):
        return ""
    name = key.removeprefix(DASHBOARD_SESSION_PREFIX)
    if not session_key_exists(state, name):
        return "its chat no longer exists"
    _rehydrate_session_from_history(state, name)
    return ""


def restore_recent_sessions(
    state: DashboardState, window_minutes: int = 30, *, folders_only: bool = False
) -> int:
    """Restore sessions as chat sessions.

    The start's pass over the chats the last gateway left, so it first forgets every Temporary
    one: their sessions ended with that gateway, however it ended
    (``chat_forget.forget_ended_temporary_chats``).

    This decides which kept chats come back at the start; each is loaded, record and
    transcript, where every session is made (:meth:`DashboardState.get_or_create_session`,
    through :func:`continue_kept_chat`).
    """
    log = state.conversation_log
    if not log:
        return 0
    forget_ended_temporary_chats(state)
    cutoff = time.time() - (window_minutes * 60) if window_minutes > 0 else None
    restored = 0
    for s in log.list_sessions():
        key = s.get("key", "")
        if key.startswith("dashboard:"):
            session_name = key.removeprefix("dashboard:")
        elif key.startswith("dashboard_"):
            session_name = key.removeprefix("dashboard_")
        else:
            continue
        if session_name in state._sessions:
            continue
        meta = log.get_metadata(key)
        if meta.get("memory_mode") == TEMPORARY:
            continue  # forgotten above; one that could not be deleted is still not restored
        has_folder = bool(meta.get("folder_id"))
        has_pin = bool(meta.get("pinned"))
        if folders_only and not has_folder and not has_pin:
            continue
        if meta.get("closed"):
            continue
        if not has_folder and not has_pin:
            if cutoff is not None and s.get("modified", 0) < cutoff:
                continue
        # A chat comes back from the transcript its saves rewrite. A file the list names that
        # is not that one (a name an older version stacked `dashboard_` prefixes onto) is left
        # where it is, rather than restored into a chat whose saves would replace another file.
        if log._path(persisted_history_key(log, session_name)) != log._path(key):
            continue
        session = state.get_or_create_session(session_name)
        restored += 1
        logger.info("Restored session %s (%s)", session_name, session.title)
    return restored


def _where_and_whose(session: _ChatSession, history_key: str) -> dict:
    """What a save's meta line says of where the chat works and whose transcript it is: the folder
    on record (``memory_locality``), and the key it is (``history.recorded_key_of``), so a key with
    the same slug is given a file of its own (``ConversationLog._file_stem``) and a file an earlier
    version wrote is claimed by this save."""
    folder = memory_locality.folder_on_record(session.workspace_dir)
    return {
        **({memory_locality.CHAT_FOLDER: folder} if folder else {}),
        **recorded_key_of(history_key),
    }


def _read_so_far(
    state: DashboardState, history_key: str, outgoing: list[dict], existing: dict, force: bool
) -> object:
    """How many of the transcript's messages consolidation has read (``last_consolidated``), as a
    save of *outgoing* leaves it. A save that only adds keeps the count. A forced one rewrites the
    transcript (an /undo, a regenerate, an edit-and-resend), and the count then stops where its
    messages first differ from the file's: every message from there on, the edited one and each
    sent since, is read by the next consolidation once."""
    count = existing.get("last_consolidated", 0)
    log = state.conversation_log
    if not force or log is None:
        return count
    kept = messages_unchanged(log.read_messages(history_key), outgoing)
    return min(count, kept) if type(count) is int else 0


def _has_ended(state: DashboardState, session: _ChatSession) -> bool:
    """Whether *session* has ended, so a save still in flight for it (a stopped turn's end, a
    title request answering late, the flush loop's say) must not write its transcript back: a
    deleted chat (``_ChatSession._deleted``), or a Temporary one no longer running here, which
    is forgotten (``chat_forget``). Not any chat no longer loaded: ``/cleanup`` lets go of one
    and then saves it closed, on purpose."""
    if getattr(session, "_deleted", False):
        return True
    return session.memory_mode == TEMPORARY and state._sessions.get(session.key) is not session


def save_session_to_history(
    state: DashboardState,
    session: _ChatSession,
    messages: list[dict] | None = None,
    *,
    closed: bool = False,
    force: bool = False,
    final: bool = False,
) -> None:
    """Persist session messages to JSONL history.

    Public because it is re-exported as `personalclaw.sdk.channel.save_session_to_history`:
    a channel app that mutates a linked session out-of-band (an interactive option pick,
    a link/unlink) has to flush it, or the thread it just changed is lost on restart.

    ``final`` marks the last save this process makes (see
    :func:`save_all_sessions_to_history`): an answer still streaming is written as far as
    it got, since nothing will settle it afterwards.
    """
    msgs = messages if messages is not None else session.messages
    if not state.conversation_log:
        return
    # A deleted chat, or a Temporary one no longer running here, has ended (`_has_ended`): a
    # save still in flight for it must not write its transcript back, whatever `force` says.
    if _has_ended(state, session):
        return
    # Save back under the key this session is actually persisted under — the one owner
    # of on-disk identity (a channel-provider thread keeps its own bare key; a dashboard
    # session uses the dashboard: namespace; a brand-new session falls back to the
    # dashboard form). Resolved BEFORE the overwrite guard below, because that guard's
    # whole job is to compare against the file this key names.
    history_key = persisted_history_key(state.conversation_log, session.key)
    # 🔴 ANOTHER CHAT'S TRANSCRIPT IS NEVER WRITTEN, not its messages and not its record
    # (the archive flag included), whatever `force` says: `force` vouches for this chat's own
    # buffer, and says nothing about a transcript that is another chat's.
    if _another_chats_transcript(state, session, history_key):
        return
    # 🔴 A KEPT CHAT THIS SESSION DID NOT LOAD IS NEVER WRITTEN, whatever `force` says. A session
    # made for a kept chat holds its whole record and transcript (`continue_kept_chat`), except
    # when they could not be read as it was made (`open_kept_chat`): it then holds none of them,
    # and a save from it could only replace them with its own turns.
    if getattr(session, "_kept_unread", False):
        logger.error(
            "chat %s was not saved: what is kept as %s could not be read when it was opened, and"
            " it is kept as it is; this chat's turns are held in memory only",
            session.key,
            history_key,
        )
        return
    # 🔴 THE OVERWRITE GUARD. This function does not append — it REWRITES the whole
    # transcript file from `msgs`. So it must not run when `msgs` holds less than the
    # file does, or the difference is destroyed.
    #
    # It used to ask an IN-MEMORY question: `session._resumed_count > 0 and len(msgs) <=
    # session._resumed_count`. `_resumed_count` is set from `len(session.messages)` right
    # after a seed, so it means "this buffer was seeded from persisted content" — a fact
    # about the BUFFER, not about the file. For a session that was never seeded it is 0,
    # the predicate is false, and the guard does not fire *however much the file holds*.
    # That is the data loss: a send to an archived session was seeded by nothing (the
    # seed refuses `closed`), so a BLANK session was minted with `_resumed_count == 0`
    # and its empty buffer was written straight over a real transcript — measured at
    # 785 B / 2 turns → 693 B / 1 turn.
    #
    # The question is now put to the DISK. This is the same principle the `side` buffer
    # twenty lines below already applies (prefer the persisted copy when the in-memory
    # one was dropped) and the same comparison `chat_runner` already makes to decide
    # whether to re-inject a history prefix (`mem_count > disk_count`); `messages` simply
    # never got it. Counted over `_persistable` on both sides so the comparison is
    # apples-to-apples with what actually reaches the file.
    #
    # `force` is the ONE escape hatch, and it means "my buffer is authoritative, write
    # it even though it is shorter" — which is exactly what undo / regenerate /
    # edit-resend / switch-variant need. They used to get it by lying to the old
    # predicate (`session._resumed_count = 0`), which also corrupted the count
    # `chat_fork` reads off the same field; they now pass `force` and say so. Neither
    # side of that comparison is a WINDOW: every load path seeds the whole file
    # (`_seed_transcript`) and the buffer is never trimmed, so a buffer that holds less
    # than the file can only be an explicit, forced shrink.
    outgoing = _persistable(msgs, final=final)
    # The attempt a Retry or a Regenerate took out of the buffer stays in the file until the new
    # one shows something; the save that then leaves it out is a shrink the owner asked for.
    outgoing, replaced, left_out = replaced_attempt.for_the_file(session, outgoing)
    force = force or replaced is not None
    # 🔴 A CONVERSATION WITH NO TURNS YET IS STILL REAL STATE (#2969). This function used
    # to return on `not msgs` before it ever reached the meta line, so a brand-new chat's
    # title, pin, colour, folder, tags and `never_archive` were accepted `200 {"ok": true}`
    # and then lost on restart — and `force=True` could not reach past it either, so
    # /pin and /folder asking for an immediate write got nothing. `never_archive` was the
    # sharpest case: the one flag whose entire job is protection could not protect itself.
    #
    # The transcript-empty case now falls through to the single write below, which emits
    # the meta line and zero message lines — a metadata-only persist, no second write path.
    #
    # It is gated on the DISK holding no transcript either, and that gate is what makes it
    # safe under `force`. `force` means "my buffer is authoritative, write it even though it
    # is shorter"; it has never meant "write my EMPTY buffer over five persisted turns", and
    # `save_all_sessions_to_history` passes it for every resident session on shutdown. That
    # case returns without writing, exactly as `not msgs` did — and it now also covers a
    # buffer holding only rows `_persistable` holds back (a pending approval, a queued
    # placeholder), which `not msgs` let through to a forced full rewrite.
    if not outgoing and _persisted_message_count(state, history_key):
        logger.debug(
            "metadata-only save skipped for %s: buffer holds no transcript, disk does",
            history_key,
        )
        return
    if not force:
        _persisted = _persisted_message_count(state, history_key)
        if _persisted and len(outgoing) <= _persisted:
            if closed:
                # An archive still has to land its flag — but never by trading the
                # richer persisted transcript for this buffer. A metadata-only merge
                # leaves every message byte on disk untouched.
                try:
                    state.conversation_log.update_metadata(history_key, {"closed": True})
                except Exception:
                    logger.warning("archive flag write failed for %s", history_key, exc_info=True)
            else:
                logger.debug(
                    "save skipped for %s: buffer holds %d transcript message(s), disk holds %d",
                    history_key,
                    len(outgoing),
                    _persisted,
                )
            return
    try:
        existing_meta = state.conversation_log.get_metadata(history_key)

        path = state.conversation_log._path(history_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        meta_line: dict = {
            "_type": "metadata",
            "created_at": existing_meta.get("created_at") or session.created_at,
            "last_consolidated": _read_so_far(state, history_key, outgoing, existing_meta, force),
        }
        # UN-ARCHIVING IS EXPLICIT. This function rebuilds the whole meta line from the
        # in-memory session, so omitting `closed` silently CLEARED it on every save — a
        # normal send, a title write, a shutdown flush. None of those is a user asking to
        # un-archive; the shutdown flush in particular un-archived every still-resident
        # archived session with no user in the loop at all. `_ChatSession.append` already
        # draws this exact line on the `lifecycle` axis (state.py: a live turn
        # un-archives, a replay or a restore must not), and `closed` simply never got it.
        # The single explicit un-archiver is `api_chat_session_resume`, which has a
        # dedicated block that rewrites the meta line with `closed` popped.
        if closed or existing_meta.get("closed"):
            meta_line["closed"] = True
        meta_line["memory_mode"] = session.memory_mode
        if session.title and session.title != session.key:
            meta_line["title"] = session.title
        elif existing_meta.get("title"):
            # A chat with no title of its own keeps the one its file has: a channel names the
            # conversations it runs itself in the file (Slack's thread titles), and a chat opened
            # for one before that name was given would otherwise drop it on its next save.
            meta_line["title"] = existing_meta["title"]
        if session.agent:
            meta_line["agent"] = session.agent
        meta_line["model"] = session.model
        if session.reasoning_effort:
            meta_line["reasoning_effort"] = session.reasoning_effort
        if session.mode:
            meta_line["mode"] = session.mode
        meta_line.update(_where_and_whose(session, history_key))
        # The project this chat belongs to (issue 314). Omitted here, it was in-memory only, so
        # every project↔chat binding died on restart: `/api/projects/<id>/linked` scans
        # `state._sessions` rather than storage (`tasks/hierarchy_handlers.py`), so the project's
        # Chats list came back EMPTY — and a restored project chat also lost the context-dir access
        # the binding grants.
        #
        # Written beside `workspace_dir` deliberately: they are the same kind of fact (what this
        # session is scoped to), and the neighbour being persisted while this one was not is what
        # made the omission read as an oversight rather than a decision.
        #
        # The comment below applies with full force here — this function REBUILDS the whole meta
        # line from the in-memory session on every turn, so a field missing from this list is not
        # merely unsaved: it CLOBBERS any out-of-band write at the end of the next turn.
        if session.project_id:
            meta_line["project_id"] = session.project_id
        if session.project_defaults:
            meta_line["project_defaults"] = session.project_defaults
        # Runtime binding. The chat picker's bind endpoint already persists the
        # ephemeral ACP override with ``update_metadata`` — but this function REBUILDS
        # the whole meta line from the in-memory session on every turn, so omitting the
        # keys here CLOBBERED that write at the end of the very next turn. The binding
        # then read as "never set" and the session came back on the native axis after a
        # restart: different tools, different confinement, looking normal. Task mode is
        # written only when non-default, matching every field above, so an Agent-mode
        # session's meta line stays byte-identical.
        if session.acp_provider:
            meta_line["acp_provider"] = session.acp_provider
            if session.acp_provider_agent:
                meta_line["acp_provider_agent"] = session.acp_provider_agent
        _task_mode = getattr(session, "_task_mode", "agent") or "agent"
        if _task_mode != "agent":
            meta_line["task_mode"] = _task_mode
        meta_line.update(_place_meta(session))
        meta_line.update(_voice_meta(session))
        meta_line.update(_helpers_meta(session))
        if session.tags:
            meta_line["tags"] = list(session.tags)
        if session.bookmarks:
            meta_line["bookmarks"] = list(session.bookmarks)
        # Lifecycle. Written only when non-default, matching every field above —
        # an active, untouched, non-exempt session adds no keys, so existing meta lines
        # are byte-identical and the rollout is invisible until something changes.
        if session.lifecycle and session.lifecycle != "active":
            meta_line["lifecycle"] = session.lifecycle
        if session.last_activity_at:
            meta_line["last_activity_at"] = session.last_activity_at
        if session.never_archive:
            meta_line["never_archive"] = True
        if session.forked_from is not None:
            meta_line["forked_from"] = session.forked_from
        # Persist the side-chat buffer attached to the session (so it reloads with
        # it) — but only the transcript, never in `messages`. Falls back to the
        # existing persisted side if the in-memory buffer was dropped/closed.
        _side = getattr(session, "_side", None)
        if _side is not None and _side.messages:
            meta_line["side"] = _side.to_dict()
        elif existing_meta.get("side"):
            meta_line["side"] = existing_meta["side"]
        tab_id = getattr(session, "_tab_id", None) or existing_meta.get("tab_id")
        if tab_id:
            meta_line["tab_id"] = tab_id
        # Origin tag (loop/code/campaign worker vs manual chat) — persisted so the
        # history list can classify + filter a disk-only session without relying
        # solely on the key prefix.
        _app = getattr(session, "_app", "") or existing_meta.get("app", "")
        if _app:
            meta_line["app"] = _app
        # The app that started the conversation, which decides what an app may reach and how the
        # conversation's turns approve. Read back where every restore mints its session
        # (`DashboardState.get_or_create_session`), so a restart keeps an app's conversation the
        # app's, and never makes one of yours an app's.
        _creator = getattr(session, "created_by_app", "") or existing_meta.get(
            CREATED_BY_APP_META_KEY, ""
        )
        if _creator:
            meta_line[CREATED_BY_APP_META_KEY] = _creator
        # Where a chat brought over from another tool came from — written once by the importer,
        # and nothing a live chat does changes it. Setup reads it to know the chat is the one it
        # brought over (`onboarding_import.writers._plan_conversation`), so a pin, a folder or an
        # archive that dropped it made setup call the chat someone else's.
        if existing_meta.get("imported_from"):
            meta_line["imported_from"] = existing_meta["imported_from"]
        # A message-less session is only worth a file if something was written to it AFTER
        # it was created. Every key below is one the CREATE path itself populates, so a
        # meta line carrying nothing else describes a pristine empty tab — and minting a
        # file for each of those on every shutdown flush would resurrect them all on the
        # next restart. Derived from the meta line rather than a hand-listed set of session
        # attributes, so a newly persisted field counts as real state without this gate
        # having to learn about it.
        if not outgoing and not (set(meta_line) - _CREATE_TIME_META_KEYS):
            logger.debug("metadata-only save skipped for %s: nothing set since create", history_key)
            return
        lines = [json.dumps(_saved_row(m)) + "\n" for m in outgoing]
        # The REAL count, recorded with the lines it counts, so the chat list can show it
        # for a chat that is not in memory without guessing from the file size (it showed
        # `size / 200`: "8 messages" for a five-message chat). `message_bytes` lets the
        # reader prove the lines are still the ones counted: a writer that appends without
        # rewriting this line changes the size, and the reader then counts instead.
        meta_line["message_count"] = len(lines)
        meta_line["message_bytes"] = sum(len(line.encode("utf-8")) for line in lines)

        chat_record.write(path, meta_line, "".join(lines))
        if left_out:
            replaced_attempt.written(session, replaced)
        state.conversation_log._invalidate_cache(history_key)
        state.conversation_log.invalidate_tab_id_cache()
        # A queue that waited for its transcript to be there (a new chat's first turn) is kept now.
        chat_queue.keep(session)
        # Keep cross-session search current. Runs after the
        # cache invalidation so the re-read sees the file we just wrote, and after
        # the write so a search-index failure can never cost a transcript.
        # Restricted sessions, and a log rooted outside the home, are refused inside index_turn.
        try:
            from personalclaw import session_search

            session_search.index_turn(
                history_key,
                "",
                "",
                memory_mode=getattr(session, "memory_mode", ""),
                log=state.conversation_log,
            )
        except Exception:  # noqa: BLE001
            logger.debug("session search index skipped for %s", history_key, exc_info=True)
    except Exception:
        logger.error("Failed to save session %s to history", session.key, exc_info=True)
        raise


def in_flight_index(session: _ChatSession, in_flight: str, *, nested: bool = False) -> int | None:
    """Where in *session*'s buffer the turn now being sent was dispatched, or ``None``.

    Every dispatcher appends the turn's own message before starting it (the dashboard its
    user's bubble, a queue drain its row, a loop its nudge), so that message is the latest
    entry after the last assistant reply whose text is the message being sent; ``nested`` (a
    re-entered turn such as ``/prompts get``, whose text is the EXPANSION) takes the latest
    such entry instead, because that entry is this same user turn. ``None`` when the turn was
    started with no entry of its own.

    The ONE definition of "this turn's message": the history restore leaves it out, and the
    record of the skills that joined the turn is written on it.
    """
    msgs = session.messages
    for i in range(len(msgs) - 1, -1, -1):
        m = msgs[i]
        role = m.get("role", "")
        if role == "assistant":
            return None
        if role in TURN_STARTS and (nested or m.get("content", "") == in_flight):
            return i
    return None


def prior_turns_transcript(
    session: _ChatSession, in_flight: str, *, nested: bool = False
) -> list[dict]:
    """THIS session's conversation BEFORE the turn now being sent — the only history a
    fresh runtime is ever given back.

    Read from the session's own buffer, not from disk, and cut at the in-flight message.
    Both halves were once wrong, and each sent the user's message twice:

    * The in-flight message is appended to the buffer before the turn starts (the
      dashboard adds the user's bubble, a queue drain its row, a loop its nudge), and
      nothing on disk can say which line is the one being sent — the 5 s flush loop
      persists it whenever it happens to run. A history read that did not cut it off
      replayed the current request as "previous history" ahead of the request itself,
      on every brand-new chat.
    * A second, in-memory re-injection sat beside the disk bootstrap for messages "not
      yet flushed". It re-sent the WHOLE buffer — the in-flight message included —
      beneath the history the bootstrap had already sent, so an existing conversation
      reached a fresh runtime twice over.

    The buffer is the session's own transcript — seeded only from its own file, and a
    superset of what is on disk while the session is resident — so there is nothing to
    reconcile and no second path. The in-flight message is the one
    :func:`in_flight_index` finds.

    Returns ``[{role, content}]`` of the user/assistant turns only, oldest first — the
    roles the history bootstrap has always restored — each with what it records of where it came
    from (``turn_source.provenance``), so the history names who said each turn
    (``turn_source.turn_line``): a line someone other than the owner sent is shown as theirs.
    """
    from personalclaw.turn_source import provenance

    msgs = session.messages
    at = in_flight_index(session, in_flight, nested=nested)
    cut = len(msgs) if at is None else at
    return [
        {"role": m["role"], "content": m.get("content", ""), **provenance(m)}
        for m in msgs[:cut]
        if m.get("role") in ("user", "assistant")
    ]


#: What the channel view (:func:`channel_view`) shows of a turn the channel never showed: what
#: started it, by kind, and none of what it held.
_NOT_SHOWN_TURNS = {
    "subagent": "A helper's report arrived here",
    "inject": "A scheduled run's result arrived here",
    "nudge": "A loop's nudge arrived here",
}
#: The same for a row of words taken in from outside (``turn_source.FROM_OUTSIDE``), and for a
#: message of the owner's that no channel took in.
_FROM_OUTSIDE_TURN = "Words taken in from outside arrived here"
_OUTSIDE_THE_THREAD = "The owner wrote here outside this thread"
#: The same for an answer the channel thread was not shown (no ``turn_source.SHOWN_ON_CHANNEL``).
_REPLY_NOT_SHOWN = "A reply the channel was not shown was here"
#: The same for a message a channel took in on another thread than the one the view is for: a chat
#: moved from the owner's DM to a shared thread keeps what was said in her DM.
_ANOTHER_THREAD = "A message from another thread this chat ran in was here"


def channel_view(
    session: _ChatSession,
    in_flight: str,
    *,
    nested: bool = False,
    where: Mapping[str, str] | None = None,
) -> list[dict]:
    """THIS session's conversation before the turn now being sent, as the thread it is for showed
    it: the messages a channel took in on that thread, as they were sent, and the answers that
    thread was shown, masked as the channel's handle masks what it sends
    (``security.redact_for_display``), each with where it came from (``turn_source.provenance``).
    A turn the channel never showed (one a helper's report, a scheduled run's result or a loop's
    nudge started, words taken in from outside, a message of the owner's no channel took in), a
    message from another thread the chat ran in, and an answer the thread was not shown, is a stub
    that names what it was and holds none of it; tool rows, approvals and cards are not in it at
    all.

    The thread is the one *where* names (the source of whoever the turn is for:
    ``memory_writes.asker``), else the one the in-flight message came on; with none, every message
    and answer is a stub. What a turn someone other than the owner asked for is built with: such a
    turn is answered apart from the runtime's history (``NativeRuntime._history_for_turn``), whose
    earlier turns hold what the channel never showed them. Closed: a user row is shown only when
    its thread's channel took it in, and an answer only when the mark it carries names that thread
    (``turn_source.SHOWN_ON_CHANNEL``). Cut at the in-flight message, as
    :func:`prior_turns_transcript` is."""
    from personalclaw.turn_source import FROM_OUTSIDE, provenance

    msgs = session.messages
    at = in_flight_index(session, in_flight, nested=nested)
    here = _thread_of(where if where is not None else (msgs[at] if at is not None else None))
    out: list[dict] = []
    for m in msgs[: len(msgs) if at is None else at]:
        role = m.get("role")
        meta = m.get("meta")
        stub = _NOT_SHOWN_TURNS.get(str(role))
        if role == "user" and isinstance(meta, dict) and meta.get(FROM_OUTSIDE):
            stub = _FROM_OUTSIDE_TURN
        elif role == "user" and not source_of(m).get("source_channel"):
            stub = _OUTSIDE_THE_THREAD
        elif role == "user" and (not here or _thread_of(m) != here):
            stub = _ANOTHER_THREAD
        elif role == "assistant" and (not here or _shown_on(meta) != here):
            stub = _REPLY_NOT_SHOWN
        if stub:
            said = f"[{stub}. It is not shown: someone other than the owner asked for this turn.]"
            out.append({"role": "summary", "content": said})
        elif role == "user":
            out.append({"role": role, "content": m.get("content", ""), **provenance(m)})
        elif role == "assistant":
            shown = redact_for_display(str(m.get("content") or ""))
            out.append({"role": role, "content": shown, **provenance(m)})
    return out


def _thread_of(source: object) -> tuple[str, str] | None:
    """The channel and thread *source* (a row, or the source a turn's asker records) names, as
    ``(channel, thread)``; ``None`` when it names no channel's thread."""
    found = source_of(source)
    channel, thread = found.get("source_channel", ""), found.get("source_thread", "")
    return (channel, thread) if channel and thread else None


def _shown_on(meta: object) -> tuple[str, str] | None:
    """The channel and thread the answer row of *meta* was shown on, as its mark records it
    (``turn_source.SHOWN_ON_CHANNEL``); ``None`` for one that was not shown, or whose mark names
    no thread (one written before marks named it)."""
    from personalclaw.turn_source import SHOWN_ON_CHANNEL

    mark = meta.get(SHOWN_ON_CHANNEL) if isinstance(meta, Mapping) else None
    if not isinstance(mark, Mapping):
        return None
    channel, thread = str(mark.get("provider") or ""), str(mark.get("thread") or "")
    return (channel, thread) if channel and thread else None


def background_summary(state: DashboardState, session: _ChatSession) -> dict | None:
    """The background-compression record of *session*'s persisted transcript, or ``None``.

    Looked up under the key the session saves under, so a channel thread's record is found
    under its own bare key. Fails OPEN to ``None``: the record is derived data, and without
    it a fresh runtime is simply handed the turns themselves.
    """
    log = state.conversation_log
    if log is None:
        return None
    try:
        return log.read_summary(persisted_history_key(log, session.key))
    except Exception:  # noqa: BLE001 — a derived record must never cost a turn
        logger.debug("background summary unreadable for %s", session.key, exc_info=True)
        return None
