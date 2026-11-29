"""The standard-API doorway (`/v1/*`).

Any client that already speaks the de-facto `/v1` wire shape becomes a PersonalClaw
front-end: the `model` field names one of the user's own **agents**, and the turn runs
on this machine under the headless profile. Nothing here proxies a remote model.

Three things about this module are load-bearing and easy to undo by accident:

**`model` names an AGENT, and an unknown one is a 404 — not a fallback.**
``resolve_agent_bindings`` silently falls back to ``default_agent`` when handed a name
it does not know (loader.py's step 2). That is right for the dashboard and wrong here:
an external client asking for ``model="researcher"`` and quietly getting the default
agent has been answered by something it did not ask for, and it has no way to tell.
So this module checks membership in ``config.agents`` ITSELF and 404s, and only then
calls the resolver. Deleting that pre-check does not fail any obvious test — it turns
a 404 into a plausible wrong answer. The same holds for a session that already runs
another agent: the request's agent answers its turn on a runtime built for it (the
injected ``agent_mover``).

**A session answers one request at a time.** Its turn's rows reach the request through
one queue, read by one reader, so a request that arrives while the session is answering
another (a turn running, or its answer still being read out) is refused with a 409
``session_busy`` and not run beside it: two readers on one queue hand one caller the
other's answer.

**Tool calls execute server-side and are NEVER surfaced as `tool_calls` deltas.**
The caller is not the tool executor; the headless profile is. A dialect that
emitted `tool_calls` would be inviting the client to run PersonalClaw's tools in the
client's own trust domain, and would hang waiting for a `tool` message that a
one-shot HTTP caller is never going to send. Tool activity therefore reaches the wire
as content, and a run that stops on an approval is answered at once, ``409
needs_approval``, rather than holding the socket open for a human.

**Only an answer ends ``stop``.** The door reads how its turn ended from the turn's
document, as every headless door does (``run_result``): ``finish_reason: "stop"`` for a
turn that answered, ``"length"`` for a reply cut off part way (its text kept), and the
turn's error, ``502`` with its code, for every other ending.

**Zero provider names in this path.** The `/v1` shapes are a protocol many vendors
implement, not one vendor's API (`docs/architecture/provider-boundary.md` says so
explicitly for `/v1/audio`). ``tts-1``/``whisper-1``/``gpt-*`` are strings CLIENTS
send; this module accepts and discards them, and resolution goes through
``active_voice_params`` / ``transcribe_audio`` / ``resolve_provider_for_use_case`` so
the user's bound local provider is the truth. `tests/test_openai_dialect.py`
greps this module for bindable vendor names and fails if one appears — with a vacuity
case proving the grep can fail — because "the alias made me name a vendor" is the
specific way this tenet dies.

Statelessness is enforced HERE rather than by marking the ``inbound:`` kind stateless in
``session_keys`` — see ``_reset_session`` for why that is the wrong lever.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from personalclaw import run_result, session_keys
from personalclaw.http_errors import HTTP_ERROR_CODES
from personalclaw.inbound import auth, clients, tokens
from personalclaw.inbound.audit import audit
from personalclaw.inbound.gate import admission_problem
from personalclaw.providers.failure_copy import sentence_with_detail
from personalclaw.turn_source import arrived_on

logger = logging.getLogger(__name__)

#: This dialect's surface name. One of ``EXTERNAL_ACCESS_SURFACES`` (loader.py) — the
#: config, the token env var and the audit rows all key off this single spelling.
OPENAI_SURFACE = "openai"

ROUTE_CHAT = "/v1/chat/completions"
ROUTE_MODELS = "/v1/models"
ROUTE_SPEECH = "/v1/audio/speech"
ROUTE_TRANSCRIPTIONS = "/v1/audio/transcriptions"
ROUTE_VOICES = "/v1/audio/voices"

#: Accepted-and-stripped prefix on the ``model`` field. The bare ``<agent>`` form is
#: accepted too: clients with a fixed model dropdown cannot
#: always send a slash, and refusing them would make the doorway narrower than the
#: ecosystem it exists to admit.
MODEL_PREFIX = "personalclaw/"

#: Session-key family for this surface: ``inbound:<client_id>:<sha8>``, and
#: ``inbound:<client_id>`` for the client's speech and transcription, which belong to no
#: conversation. ``session_keys.INBOUND`` classifies the whole family as unattended, so all of
#: it resolves to HEADLESS by construction, and ``inbound.spend.spend_scope`` reads segment 1 —
#: the client_id — as the SpendMeter run scope, which is what makes the budget PER-CLIENT.
SESSION_PREFIX = session_keys.INBOUND.prefix

#: Session id used when the caller names none. The declared default.
DEFAULT_SESSION_TAG = "default"

#: Header escape hatch for clients that cannot set the `user` field.
SESSION_HEADER = "X-PersonalClaw-Session"

#: What a caller sees when its turn stopped on an approval nobody was there to give.
#: Deliberately actionable and deliberately terminal: the alternative is a socket held
#: open for a human who is not looking at this client.
#: What a request whose turn waits on an approval is answered with (``409 needs_approval``).
APPROVAL_NOTICE = (
    "The turn is waiting for an approval in PersonalClaw; answer it there, then read the turn."
)

#: How long one inbound turn may take before the caller is answered anyway. Matches
#: `cli_run`'s headless turn ceiling rather than the 30s request deadline, which
#: is scoped to time-to-first-byte for streaming surfaces, and an agent turn that
#: runs a tool legitimately exceeds it.
TURN_TIMEOUT_SECS = 600.0

#: Idle gap between transcript polls before a keepalive goes out on a stream.
_POLL_TIMEOUT_SECS = 15.0

#: the dedicated ceiling for `audio/transcriptions` uploads — the one route on this
#: surface that legitimately carries megabytes, hence its own constant rather than
#: `Caps.body_bytes` (64 KiB, which every voice clip would blow past).
AUDIO_UPLOAD_CAP_BYTES = 8 * 1024 * 1024

#: Transcript roles that are stream bookkeeping, never wire content. ``chunk`` IS the
#: content (see ``_content_of``); these are the ones that must produce nothing.
_SILENT_ROLES = frozenset({"user", "done"})

#: ``app`` key holding the injected turn runner. See ``register_routes`` for why this is
#: injected by the composition root instead of imported.
TURN_RUNNER_KEY = "inbound_openai_turn_runner"

#: ``app`` key holding the injected change of a session's agent, injected for the same reason.
AGENT_MOVER_KEY = "inbound_openai_agent_mover"
#: The app key the composition root injects the turn-document reader under (``turn_reader``).
TURN_READER_KEY = "inbound_openai_turn_reader"


# ── Wire shapes ───────────────────────────────────────────────────────────────


def openai_error(
    message: str,
    *,
    code: str,
    type_: str = "invalid_request_error",
    status: int = 400,
) -> web.Response:
    """An error in the dialect's own envelope, with the stable ``code`` preserved.

    This settles the collision between the shared ``{"error": {"code", ...}}``
    envelope and this wire format's ``{"error": {"message", "type", "code"}}``: the
    dialect's shape wins on this surface (an SDK parses it or raises something
    useless), and the stable machine-readable code survives in ``code``. So a caller
    gets a message its SDK can show AND a code a script can branch on.

    DELEGATES to ``http_errors.json_error`` rather than building the dict here, and that
    is not a style preference. Thirteen module-local ``_err``/``_bad_request`` clones
    each re-derived this envelope and drifted — a wrong status, an UPPER_SNAKE code
    where the wire wants lowercase_snake — invisibly, because each handler's tests
    asserted against that handler's own clone. ``json_error``'s ``error_extra`` already
    merges keys INSIDE the ``error`` object, which is exactly what the two extra wire
    fields need, so this surface's shape is expressible without a fourteenth clone.
    Delegating also puts every code below under the append-only registry rail
    (``tests/test_http_error_codes_append_only.py``), which is what makes "the stable
    code is preserved" a checked claim rather than an intention.
    """
    from personalclaw.http_errors import json_error

    return json_error(
        code,
        message=message,
        status=status,
        headers={"Cache-Control": "no-store"},
        error_extra={"type": type_, "param": None},
    )


def _completion_id() -> str:
    return "chatcmpl-" + uuid.uuid4().hex[:24]


def _usage_block(prompt_tokens: int, completion_tokens: int) -> dict[str, int]:
    """The `usage` object clients budget off, in the wire's own field names."""
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
    }


# ── Admission ─────────────────────────────────────────────────────────────────


def _lookup_client(presented: str) -> Any | None:
    """The registered client behind ``presented``, or None.

    Unlike the capture proxy, a client record is not merely an upgrade here: the
    session key, the spend scope and the agent pin are all derived from
    ``client_id``, so an anonymous surface-token caller is admitted but attributed to
    the surface itself (``client_id == OPENAI_SURFACE``) rather than being handed a
    per-client budget it has no identity for.
    """
    if not presented:
        return None
    try:
        from personalclaw.inbound.clients import lookup_by_token

        client, _why = lookup_by_token(presented, OPENAI_SURFACE)
        return client
    except Exception:  # noqa: BLE001 — an unreadable registry means "no client record"
        logger.debug("openai dialect: client lookup failed", exc_info=True)
        return None


def _admit(request: web.Request, route: str) -> tuple[web.Response | None, Any | None, str]:
    """Every gate, in the order that leaks least. ``(refusal, client, client_id)``.

    Same order and the same reasoning as ``capture_proxy._admit`` — surface (404 so an
    off surface does not confirm its own existence) before peer (403) before bearer
    (401) — with one difference: the peer check goes through ``auth.peer_allowed``
    rather than a flat loopback test, because unlike capture this surface HAS a
    declared remote mode (the ``allow_remote`` + ``public_url`` pair) for the phone
    client the doorway exists to admit.

    Refusals answer in the dialect's error envelope, not the dashboard's, so an SDK
    pointed here raises a parsed API error instead of choking on an unknown shape.
    """
    problem, status = admission_problem(OPENAI_SURFACE)
    if problem:
        audit(OPENAI_SURFACE, route=route, status=status, refused=problem, unknown_caller=request)
        # Two explicit branches rather than one call with conditional arguments. Both
        # codes are LITERAL so the append-only registry check can read them statically —
        # a `code=... if ... else ...` expression is invisible to it, which
        # `test_every_dialect_error_code_is_a_registered_literal` caught on the first
        # draft of this function. A 503 also must not carry the 404's blank message: an
        # incident is temporary and the caller needs to know to come back.
        if status == 503:
            return (
                openai_error(problem, code="service_unavailable", type_="server_error", status=503),
                None,
                "",
            )
        # A 404 must not describe the surface whose existence it is denying.
        return (
            openai_error(
                "Not found.",
                code="not_found",
                type_="invalid_request_error",
                status=404,
            ),
            None,
            "",
        )

    allowed, why = auth.peer_allowed(request, OPENAI_SURFACE)
    if not allowed:
        audit(OPENAI_SURFACE, route=route, status=403, refused=why, unknown_caller=request)
        # The reason is the audit row's, not the caller's: with `allow_remote` on, a caller on
        # another machine reaches this check, and "Host 'x' does not match public_url" or
        # "public_url is unset" would tell it how this gateway is set up. The MCP and A2A
        # surfaces answer the same fixed sentence.
        return (
            openai_error(
                HTTP_ERROR_CODES["forbidden"],
                code="forbidden",
                type_="invalid_request_error",
                status=403,
            ),
            None,
            "",
        )

    presented = (request.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
    surface_ok = auth.verify_bearer(OPENAI_SURFACE, presented)
    # Run the client lookup even when the surface token already matched, so the two
    # admission paths cannot be told apart by timing.
    client = _lookup_client(presented)
    if not surface_ok and client is None:
        # A token this gateway issued that has since expired, or was revoked or replaced,
        # is told so; the code stays `unauthorized` for every refusal.
        ended = tokens.ending(OPENAI_SURFACE, presented)
        audit(
            OPENAI_SURFACE,
            route=route,
            status=401,
            refused=ended.reason if ended else "bad bearer",
            unknown_caller=request,
        )
        return (
            openai_error(
                ended.sentence if ended else "Incorrect API key provided.",
                code="unauthorized",
                type_="invalid_request_error",
                status=401,
            ),
            None,
            "",
        )
    client_id = getattr(client, "client_id", "") or OPENAI_SURFACE
    return None, client, client_id


def _rate_refusal(route: str, client: Any, client_id: str) -> web.Response | None:
    """The per-client token bucket, in this dialect's envelope."""
    try:
        from personalclaw.inbound import caps

        # `caps_for(client)` folds in this client's `rate_overrides`, and the bucket is
        # created per KEY with that key's caps — so a widened override does not widen
        # anyone else's ceiling.
        effective = caps.caps_for(client)
        if caps.check_rate_for_client(OPENAI_SURFACE, client_id, caps=effective):
            clients.admitted(client)
            return None
        retry = caps.retry_after_for_client(OPENAI_SURFACE, client_id, caps=effective)
    except Exception:  # noqa: BLE001 — a broken limiter must not become an open door
        logger.debug("openai dialect: rate check failed", exc_info=True)
        return None
    audit(OPENAI_SURFACE, route=route, status=429, client_id=client_id, refused="rate limited")
    resp = openai_error(
        "Rate limit reached for this client.",
        code="rate_limited",
        type_="rate_limit_error",
        status=429,
    )
    resp.headers["Retry-After"] = str(retry)
    return resp


# ── `model` → agent ───────────────────────────────────────────────────────────


def strip_model_prefix(model: str) -> str:
    """The agent name inside a ``model`` field, in either accepted spelling."""
    name = (model or "").strip()
    if name.startswith(MODEL_PREFIX):
        name = name[len(MODEL_PREFIX) :].strip()
    return name


def visible_agents(client: Any, cfg: Any) -> list[str]:
    """The agents this client may reach — its pin alone, or every configured agent.

    A pinned client sees exactly one row, so `GET /v1/models` doubles as the honest
    answer to "what can I ask for?" and a client cannot discover an agent it would
    only be 403'd for selecting.
    """
    pinned = str(getattr(client, "agent", "") or "")
    names = list(getattr(cfg, "agents", {}) or {})
    if pinned:
        return [pinned] if pinned in names else []
    return names


def resolve_agent(model: str, client: Any, cfg: Any) -> tuple[str, web.Response | None]:
    """``(agent_name, refusal)`` for a ``model`` field. Refusal is None when clear.

    Order matters: the binding pin is checked BEFORE existence, so a pinned client
    probing for other agents' names learns nothing from the difference between "that
    agent does not exist" and "you may not have it". The rule is that a request
    argument can never override a binding, and a 404 that leaks the agent list would
    be a soft override.
    """
    requested = strip_model_prefix(model)
    pinned = str(getattr(client, "agent", "") or "")
    if pinned and requested and requested != pinned:
        from personalclaw.inbound.clients import log_binding_violation

        client_id = str(getattr(client, "client_id", "") or "")
        violation = f"model={requested!r} but this client is bound to agent={pinned!r}"
        with _quiet():
            log_binding_violation(client_id, violation)
        return "", openai_error(
            "This API key is bound to a different agent.",
            code="agent_binding_violation",
            type_="invalid_request_error",
            status=403,
        )
    if pinned:
        requested = pinned
    if not requested:
        requested = str(getattr(cfg, "default_agent", "") or "")
    agents = getattr(cfg, "agents", {}) or {}
    if not requested or requested not in agents:
        # The pre-check this module exists to keep: `resolve_agent_bindings` would
        # answer with the default agent instead, which is a wrong answer wearing a 200.
        return "", openai_error(
            f"The model '{model}' does not exist.",
            code="unknown_agent",
            type_="invalid_request_error",
            status=404,
        )
    return requested, None


class _quiet:
    """Swallow bookkeeping failures. Audit/SEL writes must never fail a turn."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type, exc, tb) -> bool:  # noqa: ANN001
        if exc_type is not None:
            logger.debug("openai dialect: bookkeeping call failed", exc_info=(exc_type, exc, tb))
        return True


# ── Sessions ──────────────────────────────────────────────────────────────────


def session_key_for(client_id: str, tag: str, *, conversation_round: int = 0) -> str:
    """``inbound:<client_id>:<sha8(tag)>`` — the session key, hashed for a reason.

    ``tag`` is caller-supplied (`user`, or the `X-PersonalClaw-Session` header), so it
    is hashed rather than interpolated: a raw value would put an external string into
    a session key that becomes a filename, a log field and a guardrail identity, and
    ``inbound:c1:../../etc`` should not be expressible. The hash also bounds the key's
    length, which the raw form does not.

    ``conversation_round`` is the client's (``InboundClient.conversation_round``): from
    the second round on it follows the digest (``…:<sha8>.<round>``), so each round's
    sessions are named apart from every other round's by construction, never by a hash
    the caller could aim at; the first round's are named by the tag alone. The middle
    segment stays the client id, which is its spend scope.
    """
    tag = (tag or DEFAULT_SESSION_TAG).strip() or DEFAULT_SESSION_TAG
    digest = hashlib.sha256(tag.encode("utf-8")).hexdigest()[:8]
    if conversation_round > 0:
        digest = f"{digest}.{conversation_round}"
    return f"{SESSION_PREFIX}{client_id}:{digest}"


def session_tag_from(body: dict, request: web.Request, client: Any) -> tuple[str, bool]:
    """``(tag, persistent)`` for this request.

    The `user` field and the header derive the SAME key — the header exists only
    because some clients cannot set `user` — and the header loses a tie so a client
    that sends both gets the documented field honoured rather than a silent surprise.

    Both are ignored unless the client record sets ``persistent_sessions``. That is
    the declared-choice gate, and it is why a non-persistent client's `user` value
    cannot be used to accumulate context: continuity is a standing grant the owner
    makes for the client (when registering it, or later in Settings → External
    Access), not something a request field can mint.
    """
    persistent = getattr(client, "persistent_sessions", False) is True
    if not persistent:
        return DEFAULT_SESSION_TAG, False
    user = body.get("user")
    tag = user.strip() if isinstance(user, str) and user.strip() else ""
    if not tag:
        header = request.headers.get(SESSION_HEADER) or ""
        tag = header.strip()
    return (tag or DEFAULT_SESSION_TAG), True


def _reset_session(session: Any, key: str, state: Any) -> None:
    """Let go of everything *session* holds of the requests before this one: the one reset made
    before each turn of a client that keeps no conversation.

    Marking the ``inbound:`` kind stateless (``session_keys``) is the wrong lever: that axis
    is the PROVIDER resume/pool one, and ``inbound:cli:`` — headless ``personalclaw run``
    — shares this prefix, so it would silently break ``run --session``, whose entire
    purpose is to let a NAMED headless session continue a conversation. No narrower
    literal prefix separates them, because the middle segment is a client_id and ``cli``
    is one of the values it can take.

    So statelessness is enforced per-request, here, where the persistence decision
    actually lives, and it reaches every place an earlier request lives on:

    1. the conversation the session records (``session.messages``): what a fresh runtime
       is given back, with the rows still queued for a reader and the notes an earlier
       turn's subagents left for the next one;
    2. the runtime the session manager holds for the session, which keeps its own copy of
       every turn it answered (the in-process loop its message history, an agent CLI its
       session), and the id that loads that session back after an idle reap or a restart.
       ``SessionManager.forget_conversation`` lets both go, under the key the session's
       turns run under (``dashboard_history_key``).

    Clearing (1) alone passed a transcript assertion while the reused runtime handed the
    next request's model every earlier one, and the id was purged under the bare session
    name, which the session manager never writes, so a restarted agent CLI loaded the
    earlier conversation back.

    Fails closed: a failure here is raised, never swallowed, and the caller refuses the
    turn. A request that cannot be started apart from the ones before it is not started.
    """
    from personalclaw.constants import dashboard_history_key

    session.messages.clear()
    session._pending.clear()
    session._owed_subagent_endings.clear()
    state.sessions.forget_conversation(dashboard_history_key(key))


def _answered_by(session: Any, agent: str) -> bool:
    """Whether *agent* answers *session* as it stands: it is the session's agent, and no agent
    CLI picked for the session in the dashboard answers in its place."""
    return getattr(session, "agent", "") == agent and not getattr(session, "acp_provider", "")


def _busy(session: Any) -> bool:
    """Whether *session* is answering a request: a turn runs on it, or a reader still holds the
    queue its turns are delivered on (an answer being read out to its caller, or a dashboard page
    streaming one). A session has that one queue, so it answers one request at a time."""
    return bool(session.running or session._has_reader)


def _session_busy(client_id: str, persistent: bool) -> web.Response:
    """The refusal for a request that arrives while its session is answering another one.

    The sentence says what the caller can do. A client that keeps its conversation may send the
    request in another session; one that keeps none has a single session, so it can only wait.
    """
    audit(OPENAI_SURFACE, route=ROUTE_CHAT, status=409, client_id=client_id, refused="session busy")
    return openai_error(
        (
            "This session is busy with another request, and a session answers one at a time. "
            "Ask again when that one has finished, or send this one in another session "
            "(another value in its user field)."
            if persistent
            else "This client's requests share one session, which is busy with another "
            "request; a session answers one at a time. Ask again when that one has finished."
        ),
        code="session_busy",
        status=409,
    )


# ── The transcript → wire translation ─────────────────────────────────────────


def _content_of(msg: dict) -> str:
    """The wire content for one transcript message, or "" when it carries none.

    ``chunk`` is the assistant's streaming text. ``tool``/``permission`` rows are
    where a lesser dialect would emit `tool_calls`; they deliberately produce nothing
    on the wire (the caller is not the tool executor), and the approval case is
    handled by ``_is_approval_stop`` instead of by leaking a half-turn.
    """
    role = str(msg.get("role", ""))
    if role in _SILENT_ROLES or role in ("tool", "permission"):
        return ""
    if role == "chunk":
        return str(msg.get("content", "") or "")
    if role in ("assistant", "error", "system"):
        # `assistant` arrives once at flush time carrying text already streamed as
        # chunks; emitting it too would double every reply.
        return "" if role == "assistant" else str(msg.get("content", "") or "")
    return ""


def _is_approval_stop(msg: dict) -> bool:
    """Whether this row means "the run is waiting for a human"."""
    return str(msg.get("role", "")) == "permission"


def _is_done(msg: dict) -> bool:
    """The turn-complete marker ``chat_runner`` sends live readers via ``signal_done()``."""
    return str(msg.get("cls", "")) == "done" or str(msg.get("role", "")) == "done"


def _token_totals(session_key: str) -> tuple[int, int]:
    """``(input, output)`` tokens billed against this session so far, else ``(0, 0)``.

    Read from the usage ledger the ModelCallGuard writes, keyed by the
    DASHBOARD-WRAPPED provider key — the bare session name matches nothing there, and
    querying it would report a confident 0 on a turn that really billed.
    Snapshotted before and after the turn so the `usage` block is this
    turn's delta rather than the session's lifetime total.
    """
    try:
        from personalclaw import usage_ledger
        from personalclaw.constants import dashboard_history_key

        agg = usage_ledger.totals(session_key=dashboard_history_key(session_key))
        return int(agg.get("input_tokens", 0) or 0), int(agg.get("output_tokens", 0) or 0)
    except Exception:  # noqa: BLE001 — telemetry must never fail a completed turn
        return 0, 0


def _prompt_of(body: dict) -> str:
    """The turn's prompt: the last user message, with system messages prepended.

    A `/v1` client sends the whole conversation every request. For a NON-persistent
    client that array is the only context there is, so dropping everything but the
    last message would silently truncate a multi-turn client's history. For a
    persistent one PersonalClaw already holds the transcript. Both cases are served by
    sending the last user turn and letting the session own continuity — the array's
    earlier assistant turns are PersonalClaw's own words coming back, and replaying
    them as user input is how a dialect teaches an agent to talk to itself.
    """
    messages = body.get("messages")
    if not isinstance(messages, list):
        return ""
    system_parts: list[str] = []
    last_user = ""
    for entry in messages:
        if not isinstance(entry, dict):
            continue
        role = str(entry.get("role", ""))
        content = entry.get("content")
        if isinstance(content, list):
            # The multi-part content form: keep the text parts, drop the rest.
            content = " ".join(
                str(part.get("text", ""))
                for part in content
                if isinstance(part, dict) and part.get("type") == "text"
            )
        if not isinstance(content, str) or not content.strip():
            continue
        if role == "system":
            system_parts.append(content.strip())
        elif role == "user":
            last_user = content.strip()
    if system_parts and last_user:
        return "\n\n".join([*system_parts, last_user])
    return last_user or "\n\n".join(system_parts)


# ── POST /v1/chat/completions ─────────────────────────────────────────────────


async def handle_chat_completions(request: web.Request) -> web.StreamResponse:
    """The doorway. ``model`` names an agent; the turn runs here, headless."""
    started = time.monotonic()
    refusal, client, client_id = _admit(request, ROUTE_CHAT)
    if refusal is not None:
        return refusal
    limited = _rate_refusal(ROUTE_CHAT, client, client_id)
    if limited is not None:
        return limited

    body = await _read_json(request)
    if body is None:
        audit(OPENAI_SURFACE, route=ROUTE_CHAT, status=400, client_id=client_id, refused="bad json")
        return openai_error("Invalid JSON body.", code="invalid_json", status=400)

    from personalclaw.config.loader import AppConfig

    cfg = AppConfig.load()
    model = str(body.get("model", "") or "")
    agent, agent_refusal = resolve_agent(model, client, cfg)
    if agent_refusal is not None:
        audit(
            OPENAI_SURFACE,
            route=ROUTE_CHAT,
            status=agent_refusal.status,
            client_id=client_id,
            refused=f"model={model!r}",
        )
        return agent_refusal

    prompt = _prompt_of(body)
    if not prompt:
        return openai_error(
            "'messages' must contain at least one message with content.",
            code="empty_messages",
            status=400,
        )

    tag, persistent = session_tag_from(body, request, client)
    # In the client's current round of conversations: a change of its choice started a new one,
    # so nothing from before the change is continued (`clients.set_persistent_sessions`).
    key = session_key_for(
        client_id, tag, conversation_round=getattr(client, "conversation_round", 0)
    )
    stream = body.get("stream") is True

    state = request.app.get("state")
    if state is None:  # pragma: no cover — the app factory always installs it
        return openai_error("Gateway state unavailable.", code="service_unavailable", status=503)

    # A client that keeps its conversation continues it across a restart: its kept chat comes back
    # whole (`get_or_create_session`) and its model is given the earlier turns. One that keeps none
    # is let go of them below, before its turn (`_reset_session`).
    session = state.get_or_create_session(key, agent=agent)
    # One request at a time per session: its turns are delivered on one queue, to one reader. A
    # second request beside the first started a second turn, and the two readers took each
    # other's rows, so one caller was handed the other's answer while the other waited out the
    # turn deadline. Refused while a turn runs, and while the last answer is still being read out.
    if _busy(session):
        return _session_busy(client_id, persistent)
    # The session is this request's from here until its answer has been read out. The reader
    # slot is claimed in the same step as the check, before anything below awaits, so no other
    # request can start in between; `_ChatSession` then queues this turn's rows and chunks on
    # `_pending` for this request to drain; a dashboard page open on the chat still gets its rows
    # over the socket. Every way out of the request releases it (`_finish`).
    session._has_reader = True
    try:
        if not _answered_by(session, agent):
            # The request names an agent other than the one answering this existing session.
            # The change is made the way every door makes it (the injected mover): the
            # session's runtime is retired, so this turn runs on one built for the agent named —
            # its model and the instructions a runtime is given when it is built — instead of
            # on the one already running.
            mover = request.app.get(AGENT_MOVER_KEY)
            if mover is None:
                logger.error("openai dialect: no agent mover injected; refusing the turn")
                return openai_error(
                    "This surface is not wired to change a session's agent.",
                    code="service_unavailable",
                    type_="server_error",
                    status=503,
                )
            await mover(state, session, agent)
            # Read again after the wait: another door (the dashboard) may have started a turn
            # here meanwhile, or handed the session to another agent. Nothing awaits from here to
            # this turn's start, so what is checked now is what the turn starts with.
            if session.running or not _answered_by(session, agent):
                return _session_busy(client_id, persistent)
        if not persistent:
            try:
                _reset_session(session, key, state)
            except Exception:  # noqa: BLE001 — refused below: this control fails closed
                logger.error(
                    "openai dialect: could not let go of the earlier requests; refusing the turn",
                    exc_info=True,
                )
                return openai_error(
                    "This request could not be started apart from the ones before it, so it "
                    "was not run. Try again; if it keeps failing, check the gateway log.",
                    code="service_unavailable",
                    type_="server_error",
                    status=503,
                )

        session.drain()
        before_in, before_out = _token_totals(key)

        runner = request.app.get(TURN_RUNNER_KEY)
        if runner is None:
            # Nothing injected the turn runner, so this surface cannot run a turn. Honest
            # 503 rather than a crash — and it is a wiring bug, so it is logged loudly.
            logger.error("openai dialect: no turn runner injected; refusing the turn")
            return openai_error(
                "This surface is not wired to run turns.",
                code="service_unavailable",
                type_="server_error",
                status=503,
            )

        # The program that sent it, not the dashboard: this conversation and the client's id. Taken
        # in the one way a message enters a chat; the chat is idle (`_busy` refused it otherwise).
        receipt = session.take_in_at_door(state, prompt, source=arrived_on(key, client_id))
        turn = _Turn(session, receipt.turn_message_id, started, request.app[TURN_READER_KEY])
        task = asyncio.create_task(runner(state, session, prompt))
        session.task = task
        with _quiet():
            state._background_tasks.add(task)
            task.add_done_callback(state._background_tasks.discard)

        if stream:
            return await _stream_completion(
                request, turn, key, model, client_id, (before_in, before_out), started
            )
        return await _buffered_completion(
            turn, key, model, client_id, (before_in, before_out), started
        )
    finally:
        _finish(session)


async def _drain_turn(
    session: Any,
    *,
    on_text,
    deadline: float,
) -> tuple[bool, bool]:
    """Consume the turn's transcript rows until it is done, or until it waits on an approval,
    which a one-shot caller is answered for at once rather than held open for a human.
    ``(completed, needs_approval)``.

    ``on_text`` is awaited per content fragment, which is what makes one loop serve
    both the streaming and the buffered response: the difference between them is
    entirely in that callback.
    """
    while True:
        for msg in session.drain():
            if _is_approval_stop(msg):
                return False, True
            if _is_done(msg):
                return True, False
            text = _content_of(msg)
            if text:
                await on_text(text)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, False
        try:
            await asyncio.wait_for(session.event.wait(), timeout=min(remaining, _POLL_TIMEOUT_SECS))
        except (asyncio.TimeoutError, TimeoutError):
            continue
        finally:
            with _quiet():
                session.event.clear()


def _finish(session: Any) -> None:
    """Let go of the session: drop what is left in its queue and release the reader slot.

    Runs once, on every way out of a request that claimed the slot: an answer read out, a
    refusal after the claim, a client that hung up, a turn past its deadline. A turn still
    running then keeps the session busy (``_busy``) until it ends.
    """
    with _quiet():
        session.drain()
    with _quiet():
        session._has_reader = False


@dataclass(frozen=True)
class _Turn:
    """The turn a request started: its chat, the id of the message it started with, and when the
    request began."""

    session: Any
    message_id: str
    started: float
    #: The composition root's turn-document reader (:data:`TURN_READER_KEY`).
    read: Any

    async def result(
        self, *, completed: bool, needs_approval: bool
    ) -> tuple[run_result.RunResult | None, bool]:
        """The turn's result, read from its document (``run_result.of``), and whether its reply was
        cut off part way; ``(None, False)`` for a turn still running past the door's deadline. A
        turn seen done is read until its document says it settled, for a moment."""
        if not (completed or needs_approval):
            return None, False
        document = self.read(self.session, self.message_id)
        settle_by = time.monotonic() + _SETTLE_SECS
        while (
            completed
            and document is not None
            and document.get("state") == "running"
            and time.monotonic() < settle_by
        ):
            await asyncio.sleep(0.05)
            document = self.read(self.session, self.message_id)
        result = run_result.of(
            document,
            session=str(self.session.key),
            message_id=self.message_id,
            ending=run_result.NEEDS_APPROVAL if needs_approval else None,
            duration_ms=int((time.monotonic() - self.started) * 1000),
        )
        return result, _cut_off(document)


#: How long the door waits for a turn it saw end to be recorded as settled in its document.
_SETTLE_SECS = 3.0

#: The code a turn that ended without its answer is answered with, when its document names none.
_ENDING_CODES: dict[str, str] = {
    run_result.STOPPED: "turn_stopped",
    run_result.GATEWAY_INTERRUPTED: "turn_interrupted",
    run_result.ERROR: "turn_failed",
}


def _cut_off(document: Any) -> bool:
    """Whether *document*'s reply was cut off part way: its model ran out of room, or the reply
    was cut short (``turns.MessageFacts.finish_reason``, a ``cut_short`` notice)."""
    from personalclaw import turns

    reply = document.get("reply") if isinstance(document, dict) else None
    if not isinstance(reply, dict):
        return False
    said = turns.Message.from_dict(dict(reply))
    return said.facts.finish_reason in ("length", "incomplete") or any(
        isinstance(p, turns.NoticePart) and p.notice == "cut_short" for p in said.parts
    )


def _failure(result: run_result.RunResult) -> tuple[str, str]:
    """The code and the words a turn that ended without its answer is answered with: its
    ending's code (:data:`_ENDING_CODES`; a turn's own error is ``turn_failed``), and its error's
    words, else the code's meaning."""
    code = _ENDING_CODES.get(result.ending, "turn_failed")
    said = next((e.message for e in result.errors if e.message), "")
    return code, said or HTTP_ERROR_CODES[code]


#: The header an OpenAI client reads to know whether to send a failed request again.
SHOULD_RETRY_HEADER = "x-should-retry"


def _no_answer(result: run_result.RunResult, client_id: str) -> web.Response:
    """The buffered answer of a turn with no answer to give: ``409 needs_approval`` while it waits
    on an approval, else ``502`` with its ending's code.

    Each says not to send the request again (:data:`SHOULD_RETRY_HEADER`): the turn ran, and an
    OpenAI client sends a 409 or a 5xx again on its own unless told not to, so each try would be
    another turn on the same prompt, with its model calls and its tools."""
    code, message = _failure(result)
    if result.ending == run_result.NEEDS_APPROVAL:
        code, message = "needs_approval", APPROVAL_NOTICE
    status = 409 if code == "needs_approval" else 502
    audit(OPENAI_SURFACE, route=ROUTE_CHAT, status=status, client_id=client_id, refused=code)
    if code == "needs_approval":
        response = openai_error(message, code="needs_approval", status=409)
    elif code == "turn_stopped":
        response = openai_error(message, code="turn_stopped", type_="server_error", status=502)
    elif code == "turn_interrupted":
        response = openai_error(message, code="turn_interrupted", type_="server_error", status=502)
    else:
        response = openai_error(message, code="turn_failed", type_="server_error", status=502)
    response.headers[SHOULD_RETRY_HEADER] = "false"
    return response


def _finish_reason(result: run_result.RunResult | None, cut: bool, said: bool) -> str | None:
    """How the answer ends (``finish_reason``), or ``None`` when the turn has no answer to give:
    ``stop`` only for a turn that answered, ``length`` for a reply cut off part way or one still
    running past the door's deadline, with the text that arrived."""
    if result is None:
        return "length"
    if result.ending == run_result.ANSWERED and not cut:
        return "stop"
    if result.ending != run_result.NEEDS_APPROVAL and cut and said:
        return "length"
    return None


async def _buffered_completion(
    turn: _Turn,
    key: str,
    model: str,
    client_id: str,
    before: tuple[int, int],
    started: float,
) -> web.Response:
    """Non-stream: wait for the whole turn, answer with one `chat.completion`, or the error the
    turn ended with: ``409 needs_approval`` while it waits on an approval, else ``502`` with its
    code."""
    parts: list[str] = []

    async def _collect(text: str) -> None:
        parts.append(text)

    completed, needs_approval = await _drain_turn(
        turn.session, on_text=_collect, deadline=time.monotonic() + TURN_TIMEOUT_SECS
    )

    content = "".join(parts).strip()
    if not completed and not needs_approval and not content:
        audit(
            OPENAI_SURFACE,
            route=ROUTE_CHAT,
            status=504,
            client_id=client_id,
            refused="turn timeout",
        )
        return openai_error(
            f"The agent did not finish within {TURN_TIMEOUT_SECS:.0f}s.",
            code="turn_timeout",
            type_="server_error",
            status=504,
        )
    result, cut = await turn.result(completed=completed, needs_approval=needs_approval)
    finish = _finish_reason(result, cut, bool(content))
    if finish is None and result is not None:
        return _no_answer(result, client_id)

    after_in, after_out = _token_totals(key)
    audit(
        OPENAI_SURFACE,
        route=ROUTE_CHAT,
        status=200,
        client_id=client_id,
        bytes_out=len(content),
        duration_ms=int((time.monotonic() - started) * 1000),
    )
    # The body is built AT the call site rather than in a `payload` local. The wire-
    # envelope census counts a `json_response(some_name, ...)` as a payload it cannot
    # resolve to a literal, and its ceiling exists so a response shape cannot drift
    # where no static reader can follow it. One less indirection, one less blind spot.
    return web.json_response(
        {
            "id": _completion_id(),
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model or key,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": finish,
                }
            ],
            "usage": _usage_block(
                max(after_in - before[0], 0),
                max(after_out - before[1], 0),
            ),
        },
        headers={"Cache-Control": "no-store"},
    )


async def _stream_completion(
    request: web.Request,
    turn: _Turn,
    key: str,
    model: str,
    client_id: str,
    before: tuple[int, int],
    started: float,
) -> web.StreamResponse:
    """SSE: `chat.completion.chunk` frames, a usage-bearing final frame, `[DONE]`. A turn that has
    no answer to give (it waits on an approval, or it ended without one) ends with an error frame
    in the dialect's envelope instead of a final one."""
    completion_id = _completion_id()
    created = int(time.time())
    resp = web.StreamResponse()
    resp.content_type = "text/event-stream"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Accel-Buffering"] = "no"
    await resp.prepare(request)

    def _frame(delta: dict, finish: str | None = None, usage: dict | None = None) -> bytes:
        chunk: dict[str, Any] = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model or key,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        if usage is not None:
            chunk["usage"] = usage
        return f"data: {json.dumps(chunk, separators=(',', ':'))}\n\n".encode()

    def _error_frame(code: str, message: str, type_: str) -> bytes:
        error = {"error": {"message": message, "type": type_, "code": code}}
        return f"data: {json.dumps(error, separators=(',', ':'))}\n\n".encode()

    written = 0
    try:
        await resp.write(_frame({"role": "assistant", "content": ""}))

        async def _emit(text: str) -> None:
            nonlocal written
            written += len(text)
            await resp.write(_frame({"content": text}))

        completed, needs_approval = await _drain_turn(
            turn.session, on_text=_emit, deadline=time.monotonic() + TURN_TIMEOUT_SECS
        )
        result, cut = await turn.result(completed=completed, needs_approval=needs_approval)
        finish = _finish_reason(result, cut, bool(written))
        if finish is not None:
            after_in, after_out = _token_totals(key)
            # The usage block rides the FINAL frame: clients budget off
            # it, and one carried on an earlier frame is one a client stops reading for.
            await resp.write(
                _frame(
                    {},
                    finish=finish,
                    usage=_usage_block(
                        max(after_in - before[0], 0),
                        max(after_out - before[1], 0),
                    ),
                )
            )
        elif result is not None and result.ending == run_result.NEEDS_APPROVAL:
            await resp.write(
                _error_frame("needs_approval", APPROVAL_NOTICE, "invalid_request_error")
            )
        elif result is not None:
            await resp.write(_error_frame(*_failure(result), "server_error"))
        await resp.write(b"data: [DONE]\n\n")
    except (ConnectionResetError, asyncio.CancelledError):
        # The caller hung up. The turn itself keeps running — it is the user's own
        # agent doing the user's own work, and killing it because an HTTP client
        # closed a socket would lose real work.
        pass
    finally:
        audit(
            OPENAI_SURFACE,
            route=ROUTE_CHAT,
            status=200,
            client_id=client_id,
            bytes_out=written,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
    return resp


# ── GET /v1/models ────────────────────────────────────────────────────────────


async def handle_models(request: web.Request) -> web.StreamResponse:
    """The agents this client may reach — and nothing else.

    No provider model is ever listed here. A `/v1/models` that answered with the
    user's bound models would turn the doorway into an outward proxy for them, which
    is the one thing this surface must never be.
    """
    refusal, client, client_id = _admit(request, ROUTE_MODELS)
    if refusal is not None:
        return refusal
    clients.admitted(client)
    from personalclaw.config.loader import AppConfig

    names = visible_agents(client, AppConfig.load())
    created = int(time.time())
    audit(OPENAI_SURFACE, route=ROUTE_MODELS, status=200, client_id=client_id)
    return web.json_response(
        {
            "object": "list",
            "data": [
                {
                    "id": f"{MODEL_PREFIX}{name}",
                    "object": "model",
                    "created": created,
                    "owned_by": "personalclaw",
                }
                for name in names
            ],
        },
        headers={"Cache-Control": "no-store"},
    )


# ── /v1/audio/* ───────────────────────────────────────────────────────────────


@contextmanager
def _as_the_clients_work(client_id: str) -> Iterator[None]:
    """Run the enclosed speech or transcription as the client's own work, in the spend scope its
    chat turns run in (``inbound.spend.spend_scope``): nobody watches it, so the day's caps and the
    run ceiling an inbound caller is held to weigh each call before it is made, and what it cost is
    counted where the client's turns count theirs, its Usage row naming the client
    (``inbound:<client_id>``). It is the client's whatever the request names in a header: this
    surface signs its own clients in, and the dashboard's sign-in proved nobody."""
    from personalclaw import memory_writes
    from personalclaw.inbound.spend import spend_scope

    key = session_keys.INBOUND.key(client_id)
    with memory_writes.as_work_of(key), spend_scope(key):
        yield


def resolve_voice(name: str = "", *, surface: str = "") -> dict | None:
    """The single seam a voice NAME resolves through. Profiles resolve through THIS.

    Returns the provider-neutral synthesis params (``provider``, ``voice``, ``speed``,
    ``speech_voice``, …) for ``name``, or None when the user has bound no TTS voice at
    all. ``name`` is honoured only as a profile id — profile machinery lives behind
    ``active_voice_params`` and the ``voice_profiles`` entity, so the seam's SHAPE is the
    deliverable and there is exactly one function for profiles to resolve through.

    The returned ``provider`` is whatever object the user bound. This function does
    not know or care which one that is, which is the whole point: a caller's
    ``model: "tts-1"`` reaches here as nothing at all.
    """
    from personalclaw.tts.registry import active_voice_params

    return active_voice_params(surface=surface or f"inbound:{OPENAI_SURFACE}", profile_id=name)


async def handle_speech(request: web.Request) -> web.StreamResponse:
    """POST /v1/audio/speech — a thin alias over the bound TTS provider.

    The request's ``model`` is read and DISCARDED. That is not laziness: the
    ``active_models.json`` binding is the truth, and a dialect that let a
    client's cosmetic model string select an engine would have handed an external
    caller a provider-routing control the owner never gave it.

    The speech is the client's work (:func:`_as_the_clients_work`): a request past a spend cap is
    refused before anything is spoken, ``tts_spend_refused`` in the cap's own words.
    """
    refusal, client, client_id = _admit(request, ROUTE_SPEECH)
    if refusal is not None:
        return refusal
    limited = _rate_refusal(ROUTE_SPEECH, client, client_id)
    if limited is not None:
        return limited
    body = await _read_json(request)
    if body is None:
        return openai_error("Invalid JSON body.", code="invalid_json", status=400)

    text = body.get("input")
    if not isinstance(text, str) or not text.strip():
        return openai_error("'input' is required.", code="missing_input", status=400)
    text = text.strip()

    from personalclaw.security import redact_credentials, redact_exfiltration_urls

    text, _ = redact_exfiltration_urls(text)
    text, _ = redact_credentials(text)

    voice = body.get("voice")
    params = resolve_voice(voice if isinstance(voice, str) else "")
    if params is None:
        audit(
            OPENAI_SURFACE,
            route=ROUTE_SPEECH,
            status=503,
            client_id=client_id,
            refused="no bound voice",
        )
        return openai_error(
            "No text-to-speech voice is selected. Choose one in Settings -> Models.",
            code="no_bound_voice",
            type_="server_error",
            status=503,
        )

    from personalclaw.guardrails.budgets import BudgetConfigUnreadable
    from personalclaw.guardrails.failure import BudgetExceededError
    from personalclaw.tts.registry import TtsNotReady
    from personalclaw.voice_reply import streaming_voice_reply

    chunks: list[bytes] = []
    try:
        with _as_the_clients_work(client_id):
            async for _idx, _sentence, wav in streaming_voice_reply(
                params["provider"],
                text,
                voice=params["voice"],
                speed=params["speed"],
                speech_voice=params["speech_voice"],
            ):
                chunks.append(wav)
    except (BudgetExceededError, BudgetConfigUnreadable) as capped:
        # A spend cap refused it before anything was spoken: an answer about this client's
        # spending, said in the cap's own words (which cap, and how to lift it), and never a
        # synthesis fault to retry.
        said = (
            capped.sentence()
            if isinstance(capped, BudgetExceededError)
            else f"{capped}, so nothing was spoken."
        )
        audit(
            OPENAI_SURFACE,
            route=ROUTE_SPEECH,
            status=503,
            client_id=client_id,
            refused="spend cap",
        )
        return openai_error(said, code="tts_spend_refused", type_="server_error", status=503)
    except TtsNotReady as refused:
        # A configuration answer, like `no_bound_voice` above, and not a fault to retry: the
        # bound voice cannot speak until the owner fixes it in Settings.
        audit(
            OPENAI_SURFACE,
            route=ROUTE_SPEECH,
            status=refused.status,
            client_id=client_id,
            refused="voice not ready",
        )
        return openai_error(
            refused.message, code="tts_not_ready", type_="server_error", status=refused.status
        )
    except Exception as exc:  # noqa: BLE001 — a synthesis fault is a 502, not a 500 page
        logger.warning("openai dialect: synthesis failed", exc_info=True)
        audit(
            OPENAI_SURFACE,
            route=ROUTE_SPEECH,
            status=502,
            client_id=client_id,
            refused="synthesis failed",
        )
        return openai_error(
            f"Speech synthesis failed: {exc}",
            code="synthesis_failed",
            type_="server_error",
            status=502,
        )

    audio = await _stitch(chunks)
    if not audio:
        return openai_error(
            "Speech synthesis produced no audio.",
            code="synthesis_empty",
            type_="server_error",
            status=502,
        )
    audit(
        OPENAI_SURFACE,
        route=ROUTE_SPEECH,
        status=200,
        client_id=client_id,
        bytes_out=len(audio),
    )
    return web.Response(
        body=audio,
        content_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )


async def _stitch(chunks: list[bytes]) -> bytes:
    """One WAV from the sentence-chunk stream, via the shared stitcher.

    Falls back to the first chunk rather than concatenating raw bytes on failure:
    concatenated WAVs play as one sentence followed by silence, which is a
    plausible-sounding wrong answer.

    ``async`` because ``stitch_wavs`` is — and that is not a detail. Calling it
    synchronously returns a coroutine, which is truthy, so ``out_path or ""`` would
    have passed the guard below and failed inside ``open()``; the broad except would
    then have swallowed it and returned the FIRST SENTENCE ONLY, as a 200 with valid
    audio. mypy caught it here. A multi-sentence reply that plays back truncated is
    exactly the plausible-sounding wrong answer this function's fallback exists to
    avoid, so the fallback must not be reachable by a bug in its own happy path.
    """
    if not chunks:
        return b""
    if len(chunks) == 1:
        return chunks[0]
    import os
    import tempfile

    paths: list[str] = []
    out_path = ""
    try:
        for chunk in chunks:
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            with open(path, "wb") as handle:
                handle.write(chunk)
            paths.append(path)
        from personalclaw.voice_reply import stitch_wavs

        out_path = await stitch_wavs(paths) or ""
        if out_path:
            with open(out_path, "rb") as handle:
                return handle.read()
    except Exception:  # noqa: BLE001
        logger.warning("openai dialect: stitching failed; returning the first chunk", exc_info=True)
    finally:
        for path in [*paths, out_path]:
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    return chunks[0]


async def handle_transcriptions(request: web.Request) -> web.StreamResponse:
    """POST /v1/audio/transcriptions — a thin alias over the bound STT provider.

    ``model`` is read and discarded for the same reason as ``/v1/audio/speech``. The transcription
    is the client's work (:func:`_as_the_clients_work`): a request past a spend cap is refused
    before anything is sent to be transcribed, in the cap's own words, as every reason there is no
    transcript is said (``transcription_failed``).
    """
    refusal, client, client_id = _admit(request, ROUTE_TRANSCRIPTIONS)
    if refusal is not None:
        return refusal
    limited = _rate_refusal(ROUTE_TRANSCRIPTIONS, client, client_id)
    if limited is not None:
        return limited

    from personalclaw.stt.provider import SttError
    from personalclaw.transcribe import is_available, transcribe_audio, unavailable_sentence

    if not await is_available():
        audit(
            OPENAI_SURFACE,
            route=ROUTE_TRANSCRIPTIONS,
            status=503,
            client_id=client_id,
            refused="stt unavailable",
        )
        # The bound provider's own reason when it gives one, else what is missing: install
        # advice is only true when nothing is bound.
        return openai_error(
            await unavailable_sentence(),
            code="stt_unavailable",
            type_="server_error",
            status=503,
        )

    ctype = request.headers.get("Content-Type", "")
    if not ctype.lower().startswith("multipart/"):
        return openai_error(
            "multipart/form-data with a 'file' field is required.",
            code="invalid_content_type",
            status=400,
        )
    try:
        reader = await request.multipart()
    except (ValueError, AssertionError, RuntimeError) as exc:
        return openai_error(f"Failed to parse the upload: {exc}", code="invalid_upload", status=400)

    import os
    import tempfile

    from personalclaw.uploads.spool import Spool

    limit = AUDIO_UPLOAD_CAP_BYTES
    saved = ""
    try:
        while True:
            field = await reader.next()
            if field is None:
                break
            # The wire calls it `file`; `audio` is accepted because the dashboard's own
            # route uses that name and a caller reading either doc should work.
            if getattr(field, "name", "") not in ("file", "audio"):
                continue
            fname = getattr(field, "filename", None) or "audio.webm"
            ext = os.path.splitext(fname)[1] or ".webm"
            fd, saved = tempfile.mkstemp(suffix=ext)
            os.close(fd)
            size = 0
            with open(saved, "wb") as handle:
                spool = Spool(handle)
                while True:
                    chunk = await field.read_chunk(8192)  # type: ignore[union-attr]
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > limit:
                        audit(
                            OPENAI_SURFACE,
                            route=ROUTE_TRANSCRIPTIONS,
                            status=413,
                            client_id=client_id,
                            refused="upload too large",
                        )
                        return openai_error(
                            f"The upload exceeds the {limit} byte limit for this surface.",
                            code="request_too_large",
                            status=413,
                        )
                    await spool.write(chunk)
                await spool.flush()
            break
        if not saved:
            return openai_error("Missing 'file' field.", code="missing_file", status=400)

        with _as_the_clients_work(client_id):
            transcript = await transcribe_audio(saved)
    except SttError as exc:
        # The provider's sentence already says what failed and what to do; "Transcription
        # failed: " in front of it said the first half twice. A spend cap's refusal is one of
        # them, so the request leaves its audit row, as every other refusal here does.
        logger.warning("openai dialect: transcription failed: %s", exc)
        audit(
            OPENAI_SURFACE,
            route=ROUTE_TRANSCRIPTIONS,
            status=502,
            client_id=client_id,
            refused="transcription failed",
        )
        return openai_error(str(exc), code="transcription_failed", type_="server_error", status=502)
    except Exception as exc:  # noqa: BLE001
        logger.warning("openai dialect: transcription failed", exc_info=True)
        audit(
            OPENAI_SURFACE,
            route=ROUTE_TRANSCRIPTIONS,
            status=502,
            client_id=client_id,
            refused="transcription failed",
        )
        return openai_error(
            sentence_with_detail(
                "The transcription failed. Try again; if it keeps failing, check the gateway log.",
                exc,
            ),
            code="transcription_failed",
            type_="server_error",
            status=502,
        )
    finally:
        if saved:
            try:
                os.unlink(saved)
            except OSError:
                pass

    # The transcript, empty only when there was no speech: a transcription that could not run
    # raised SttError above and answered 502 with its reason, instead of an empty "text".
    text = transcript
    if text:
        from personalclaw.security import redact_credentials, redact_exfiltration_urls

        text, _ = redact_exfiltration_urls(text)
        text, _ = redact_credentials(text)
    audit(
        OPENAI_SURFACE,
        route=ROUTE_TRANSCRIPTIONS,
        status=200,
        client_id=client_id,
        bytes_out=len(text),
    )
    return web.json_response({"text": text}, headers={"Cache-Control": "no-store"})


async def handle_voices(request: web.Request) -> web.StreamResponse:
    """GET /v1/audio/voices — what the BOUND provider offers. Not a catalog.

    Not part of the `/v1` wire standard; added because a client that cannot
    discover the local voices can only guess at the `voice` field.
    """
    refusal, client, client_id = _admit(request, ROUTE_VOICES)
    if refusal is not None:
        return refusal
    clients.admitted(client)
    params = resolve_voice()
    voices: list[dict[str, str]] = []
    if params is not None:
        provider = params.get("provider")
        active = str(params.get("voice", "") or "")
        listed: list[str] = []
        with _quiet():
            lister = getattr(provider, "list_models", None)
            if callable(lister):
                result = lister()
                if asyncio.iscoroutine(result):
                    result = await result
                for entry in result or []:
                    name = (
                        entry if isinstance(entry, str) else str(getattr(entry, "name", "") or "")
                    )
                    if name:
                        listed.append(name)
        if not listed and active:
            listed = [active]
        voices = [{"id": name, "object": "voice"} for name in dict.fromkeys(listed)]
    audit(OPENAI_SURFACE, route=ROUTE_VOICES, status=200, client_id=client_id)
    return web.json_response(
        {"object": "list", "data": voices}, headers={"Cache-Control": "no-store"}
    )


# ── Plumbing ──────────────────────────────────────────────────────────────────


async def _read_json(request: web.Request) -> dict | None:
    """The request body as an object, or None. Capped by the inbound caps."""
    from personalclaw.inbound.caps import DEFAULT_CAPS

    limit = int(getattr(DEFAULT_CAPS, "body_bytes", 0) or 64 * 1024)
    try:
        raw = await request.content.read(limit + 1)
    except Exception:  # noqa: BLE001
        return None
    if len(raw) > limit:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def register_routes(
    app: web.Application, *, turn_runner: Any, agent_mover: Any, turn_reader: Any
) -> None:
    """Mount `/v1/*`. ``turn_runner`` and ``agent_mover`` are INJECTED, never imported.

    Registered UNCONDITIONALLY and refusing per request, like the capture proxy and
    ``mcp_http.mount``: a mount-time gate freezes the decision at startup, so
    enabling this surface in Settings would need a gateway restart and disabling it
    would leave the route live. A disabled surface answers 404 either way, so nothing
    is disclosed by the route existing.

    Every path is fully literal, so no ``{...}`` pattern in ``dashboard/server.py``
    can shadow them.

    **Why ``turn_runner`` is a parameter.** Running a turn means calling
    ``chat_handlers._run_chat_scoped``, and importing it here would be an
    ``inbound/`` → ``dashboard/`` edge — the ``core-must-not-import-the-http-surface``
    inversion, which `scripts/gate_report.py` caught on the first draft of this module.
    The gate's rationale is the real argument, not the rule: a domain module that
    imports a handler can no longer be exercised without standing up the web app, which
    is how a feature ends up reachable through exactly one route and invisible to the
    CLI and the harness. So the composition root (``dashboard/server.py``, which
    legitimately faces downward) hands the callable in, and the dependency points the
    right way. Required keyword rather than an optional one with a fallback import: an
    optional injection point is one that silently stops being used.

    **Why ``agent_mover`` is one too.** A request may name another agent than the one its
    session runs, and the session must then be handed to that agent the way every door hands a
    chat to another agent (``dashboard.running_turn.move_to_agent``): its runtime is retired, so
    the turn is built for the agent named instead of running on the last one's model and
    instructions. Setting the session's agent here would be a second, partial copy of that
    change, and it was: the record said one agent while another one's runtime answered. Called
    as ``await agent_mover(state, session, agent)``, and only between turns.

    **And ``turn_reader``.** How the request's turn ended is read from its turn document, as every
    headless door reads it (``run_result``), and the document is built from the chat's rows
    (``dashboard.chat_turns.document``). Called as ``turn_reader(session, message_id)``.
    """
    app[TURN_RUNNER_KEY] = turn_runner
    app[AGENT_MOVER_KEY] = agent_mover
    app[TURN_READER_KEY] = turn_reader
    app.router.add_post(ROUTE_CHAT, handle_chat_completions)
    app.router.add_get(ROUTE_MODELS, handle_models)
    app.router.add_post(ROUTE_SPEECH, handle_speech)
    app.router.add_post(ROUTE_TRANSCRIPTIONS, handle_transcriptions)
    app.router.add_get(ROUTE_VOICES, handle_voices)
