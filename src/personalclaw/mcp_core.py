"""PersonalClaw core agent tools + the ``mcp-core`` MCP-server composition root.

Two roles:

* **Residual core tools** — the cross-cutting tools that don't belong to a single
  entity category, owned here and served in-process via the bundled
  ``personalclaw-core`` tool provider:
      skill_invoke       — load a skill's full instructions on demand
      wait               — pause the loop for an external system
      hook_register      — register a webhook-listener session
      notify             — reach the user via their notification channel
      notify_attachment  — notify with a file attachment
      loop_nudge_stop    — halt the autonomous self-nudge loop
  (The entity-specific tool groups live in their own modules + providers —
  ``mcp_subagents`` / ``mcp_memory`` / ``mcp_artifacts`` / ``mcp_prompts``.)

* **MCP-server composition root** — ``run_mcp_core_server`` runs as
  ``personalclaw mcp-core``, the single stdio MCP server an ACP CLI (claude-code/
  codex) spawns. It aggregates this module's tools with every category module's
  (``_AGGREGATED_CATEGORY_MODULES``) so that one server exposes the FULL tool set,
  while the native loop calls each provider's handlers in-process. It also offers the
  built-in agent's Inbox read, ``inbox_list`` (``_GATEWAY_READS``): in-process the built-in
  runtime's own tool, here the same schema and words, each call made by the gateway and held
  to what the calling chat may read (``inbox_reach``).

The shared session/HTTP plumbing (``_resolve_session_key`` / ``_get`` / ``_post`` /
``_delete``) is owned here and imported by the category modules. Tool names are
entity-prefixed and PClaw-native.
"""

import contextvars
import json
import logging
import os
import platform
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from personalclaw import gateway_base, home_gateway, lasting_work, place
from personalclaw.config import loader as config_loader
from personalclaw.constants import HOOK_SESSION_PREFIX
from personalclaw.safety_flags import yes_or_no
from personalclaw.tool_providers.base import (
    BUILDS_META_KEY,
    CONSEQUENCES_META_KEY,
    PROPOSES_META_KEY,
    SENDS,
    TELLS_OWNER_META_KEY,
    ToolFailure,
    tool_failure,
)

if TYPE_CHECKING:
    from personalclaw.agents.skill_list import AgentSkills
    from personalclaw.skills.loader import SkillsLoader

#: What a `notify` call may carry and still tell the owner and no one else: no channel id, no
#: user id, no thread, no rich blocks, no injection into a chat.
OWNER_NOTICE_ARGS: tuple[str, ...] = ("text", "title", "via", "unfurl_links", "unfurl_media")


def config_dir() -> Path:
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()


logger = logging.getLogger(__name__)

# Session key for the in-process tool caller (the native agent runtime), set
# per-turn. Subprocess MCP servers carry PERSONALCLAW_SESSION_KEY in their env;
# the in-process native loop runs inside the gateway and has no per-turn env, so
# it publishes its session key here for _resolve_session_key() to consult. This
# is what lets a subagent spawned by a native worker inherit the parent's trust
# (goal loop unattended mode), instead of resolving a stale gateway PID file.
# The agent CLI's tool server binds this key around each call too
# (_call_as_its_session), so a bound key doesn't mean the gateway:
# serves_an_agent_cli() says which process this is.
_CURRENT_SESSION_KEY: contextvars.ContextVar[str] = contextvars.ContextVar(
    "personalclaw_current_session_key", default=""
)


def set_current_session_key(session_key: str):
    """Bind the in-process tool caller's session key for the current context.

    Returns the contextvars.Token so the caller can reset() it after the turn.
    """
    return _CURRENT_SESSION_KEY.set(session_key or "")


def reset_current_session_key(token) -> None:
    """Restore the prior session-key binding (pass the token from set_…)."""
    try:
        _CURRENT_SESSION_KEY.reset(token)
        return
    except (ValueError, LookupError):
        pass


def get_current_session_key() -> str:
    """The session key bound for the current tool-calling context ("" if none).

    Lets the external-MCP adapter route a call to the per-session connection of a
    stateful server, so each session's browser/shell state stays isolated."""
    return _CURRENT_SESSION_KEY.get()


#: Whether this process is the tool server an agent CLI runs (``personalclaw mcp-core``), set by
#: :func:`run_mcp_core_server` before it serves a call. No gateway runs in it, so neither does
#: anything only the gateway holds: the workflow engine that drives runs, and the workflow
#: definitions. The tools whose work that is make each call through the gateway's own routes
#: (:mod:`personalclaw.mcp_workflows_gateway`).
_SERVES_AN_AGENT_CLI = False


def serves_an_agent_cli() -> bool:
    """Whether this process is the tool server an agent CLI runs (:data:`_SERVES_AN_AGENT_CLI`)."""
    return _SERVES_AN_AGENT_CLI


def _api_base() -> str:
    """The gateway API base for this instance, AT CALL TIME, from the ONE owner.

    Delegates to :func:`personalclaw.gateway_base.resolve_api_base`, which answers from
    the socket the gateway actually bound and REFUSES when it cannot. This used to be
    ``parse_dashboard_url(AppConfig.load().dashboard.url)``, which falls back to the fixed
    ``10000``: with the default empty ``dashboard.url``, every tool subprocess of a gateway
    started on another port addressed ``10000`` instead — a *different instance* on a
    multi-gateway host, not a dead socket (issue #2539). See ``gateway_base`` for the
    measured capture.

    Deliberately not a module-level constant. This was ``_API = _resolve_api_base()``
    evaluated at import, which is the one shape ``tests/conftest.py``'s
    ``_isolate_real_home_writers`` documents as beyond a fixture's reach — *"a home
    resolved into a module-level constant at import time … If a new leak appears here,
    check for that shape first"* — and it is the fourth instance of it, after
    ``subagent_persistence._subagents_dir``, ``session_map._sessions_dir`` and
    ``schedule._DEFAULT_DIR``. It is worse than those three, because ``AppConfig.load``
    is not a pure read: it performs a **migration write-back** (``loader.py`` ~5657), so
    merely importing this module could rewrite the user's real ``config.json``. Under
    pytest that happened during COLLECTION — before any fixture exists — which is how it
    reached the real home past every isolation seam the suite has.

    Call-time resolution also fixes a product bug the frozen constant caused: the API base
    was pinned to whatever ``dashboard.url`` said when this module was first imported, so a
    port change was invisible to every MCP tool call until the process restarted, and an
    MCP child that imported before the gateway wrote its config bound the wrong port.

    The base is ``127.0.0.1``, once the gateway there has proved it serves this home, asked
    before every call (``home_gateway.child_base``): this server can outlive the gateway that
    started it, and its port then be another's.
    """
    return gateway_base.resolve_api_base()


def _save_template_schema() -> dict[str, Any]:
    """The save tool's arguments (``save_template_from_session``), a fresh copy per list: its own
    function, so the tool list stays a list of tools."""
    return {
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "Proposed template name: lowercase, digits, hyphens.",
            },
            "steps": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "The procedure, one step per entry, in order. Use {{placeholders}} "
                    "for values that change between runs."
                ),
            },
            "description": {
                "type": "string",
                "description": "One line on what the procedure accomplishes.",
            },
            "why": {
                "type": "string",
                "description": (
                    "Optional: one line on why it is worth a template. The user reads it "
                    "as yours when they decide."
                ),
            },
        },
        "required": ["name", "steps"],
    }


def _list_tools() -> list[dict[str, Any]]:
    return [
        {
            "name": "skill_invoke",
            "annotations": {"readOnlyHint": True},
            "description": (
                "Load a skill's full instructions by name. Your context carries only "
                "a compact INDEX of available skills (name + one-line description); "
                "when a listed skill fits the task, call this to pull its complete "
                "step-by-step body before acting. Prefer this over reading the skill "
                "file directly — it records the skill as used so the library can keep "
                "what helps and retire what doesn't."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "The skill name from the index (e.g. 'tiny-url' or 'auto/release').",  # noqa: E501
                    },
                },
                "required": ["name"],
            },
        },
        {
            "name": "skill_search",
            "annotations": {"readOnlyHint": True},
            "description": (
                "Find a skill by capability across your ENTIRE skill library — not just "
                "the skills surfaced in your context this turn. Use when the task might "
                "have a matching skill but you don't see one in the index. Returns "
                "ranked name + description; then call skill_invoke(name) to load its "
                "full steps. Args: query (str), optional limit (int)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "What you're trying to do (capability/intent).",
                    },
                    "limit": {"type": "integer", "description": "Max results (default 20)."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "skill_resource",
            "annotations": {"readOnlyHint": True},
            "description": (
                "Load ONE file a skill declared as a resource (a reference doc, a data "
                "file, a helper script). skill_invoke lists a skill's resources as a "
                "catalog of path + one-line description WITHOUT their contents; call "
                "this to pull exactly the one you need. Only paths the skill declared "
                "in its `resources:` frontmatter can be loaded — this is not a general "
                "file read, and it never RUNS a script resource, it returns its text. "
                "Args: skill (the skill name), path (a path from that skill's catalog)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "skill": {
                        "type": "string",
                        "description": "The skill that declared the resource (e.g. 'tiny-url').",
                    },
                    "path": {
                        "type": "string",
                        "description": (
                            "The declared resource path, exactly as the catalog lists it "
                            "(e.g. 'reference/api-notes.md')."
                        ),
                    },
                },
                "required": ["skill", "path"],
            },
        },
        {
            "name": "get_context",
            "annotations": {"readOnlyHint": True},
            "description": (
                "Call at the START of every task to load this project's routed context. "
                "Returns, in lost-in-the-middle order: hard RULES & directives (the "
                "project brief + operating procedure) at the top; then scored mid-tier "
                "content — how this user works (memory-derived lessons/preferences), the "
                "skills available here, and titled pointers to reference material "
                "(knowledge items — retrieve a body on demand, never inlined); and at the "
                "bottom an L0 CATALOG of what was NOT loaded, each with the tool/route that "
                "pulls it (memory_recall, skill_invoke, GET /api/knowledge/items). "
                "Optionally pass a `query` to score the mid tier against the task at hand, "
                "and a `project_id` to target a specific project (defaults to this "
                "session's project). Read-only: never writes to memory or knowledge."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": (
                            "What you're about to do — scores the mid-tier memory/"
                            "knowledge content. Omit to score against the project itself."
                        ),
                    },
                    "project_id": {
                        "type": "string",
                        "description": (
                            "Target project id (e.g. 'p-1a2b3c4d'). Omit to use the "
                            "current session's bound project, else the Personal default."
                        ),
                    },
                },
                "required": [],
            },
        },
        {
            "name": "skill_remember",
            "annotations": {"readOnlyHint": False},
            "_meta": {BUILDS_META_KEY: True},
            "description": (
                'Capture a skill the USER just taught you ("from now on…", "always do X", '
                '"remember this workflow"). Writes a SESSION-LIVE draft: it\'s active for the '
                "rest of THIS chat immediately, and at the chat's end the user is asked whether "
                "to save it permanently (to this agent or all agents) or forget it. Use ONLY for "
                "durable how-to the user explicitly wants kept — not for one-off facts (that's "
                "memory) or transient state. Args: title (short name), body (the steps/rule)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {
                        "type": "string",
                        "description": "Short skill name, e.g. 'deploy checklist'.",
                    },
                    "body": {
                        "type": "string",
                        "description": "The procedure/rule to remember (markdown).",
                    },
                },
                "required": ["title", "body"],
            },
        },
        {
            "name": "template_save_from_session",
            "annotations": {"readOnlyHint": False},
            "_meta": {PROPOSES_META_KEY: True},
            "description": (
                "Propose saving the multi-step procedure just carried out in this session as a "
                "reusable workflow template. Files a DRAFT proposal for the user to accept or "
                "reject — it never writes a definition, so use it freely when the work looks "
                "repeatable (use workflow_author instead when the user asks to SAVE a workflow "
                "outright). A deterministic gate scores the steps first and may decline "
                "(one-step plans, no reusable placeholders, a template that already exists); the "
                "decline and its reason come back to you. Put {{placeholders}} wherever a value "
                "would differ on the next run — steps with nothing parameterizable are a "
                "recording of one run, not a template, and get declined."
            ),
            "inputSchema": _save_template_schema(),
        },
        {
            "name": "project_context_review",
            "annotations": {"readOnlyHint": False},
            "_meta": {PROPOSES_META_KEY: True},
            "description": (
                "Review THIS conversation and propose updates to the current project's context — "
                "its instructions, an inlined context file, or a skill. Call ONLY when the user "
                "asks you to review/capture what was established here (e.g. 'review this chat and "
                "update the project'); it does not run automatically. You identify the changes "
                "from the conversation and pass them as `items`, each with a one-line `rationale` "
                "the user reads before deciding. Nothing is written: each item becomes a PROPOSAL "
                "in the review queue, and the project changes only when the user accepts it there. "
                "A change the user already declined is not re-proposed."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "items": {
                        "type": "array",
                        "description": "The proposed changes.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "kind": {
                                    "type": "string",
                                    "enum": [
                                        "project_instruction",
                                        "project_file",
                                        "project_skill",
                                    ],
                                    "description": (
                                        "instruction = append to the project's operating "
                                        "procedure; file = an inlined context file; skill = a new "
                                        "reusable skill."
                                    ),
                                },
                                "body": {
                                    "type": "string",
                                    "description": "The exact content to write once accepted.",
                                },
                                "rationale": {
                                    "type": "string",
                                    "description": "Why this change — shown in the review queue.",
                                },
                                "name": {
                                    "type": "string",
                                    "description": (
                                        "Filename (project_file) or skill name (project_skill). "
                                        "Omit for an instruction."
                                    ),
                                },
                            },
                            "required": ["kind", "body", "rationale"],
                        },
                    },
                    "project_id": {
                        "type": "string",
                        "description": (
                            "Target project id. Omit to use this session's bound project."
                        ),
                    },
                },
                "required": ["items"],
            },
        },
        {
            "name": "skill_promote",
            "annotations": {"readOnlyHint": False},
            "_meta": {BUILDS_META_KEY: True, PROPOSES_META_KEY: True},
            "description": (
                "PROPOSE a finished piece of work as a reusable skill — the retroactive companion "
                "to skill_remember. Use after a task or workflow run SUCCEEDED and the procedure "
                "is worth having next time; you may call it unprompted if you notice you worked "
                "something out that you (or the user) will need again. Nothing is written: this "
                "files a PROPOSAL in the review queue, and the skill exists only once the user "
                "accepts it there. A promotion the user already declined is not re-proposed. Args: "
                "name (proposed skill name), description (when to use it — one line), procedure "
                "(the steps, as markdown), rationale (why it is worth keeping — the line the user "
                "reads before deciding), run_id (optional; a completed workflow run to promote — "
                "it must have finished successfully)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "Proposed skill name, e.g. 'publish the nightly report'.",
                    },
                    "description": {
                        "type": "string",
                        "description": "One line on when this skill applies.",
                    },
                    "procedure": {
                        "type": "string",
                        "description": (
                            "The steps as markdown — exactly what the skill will contain "
                            "once accepted. Do not put the rationale here."
                        ),
                    },
                    "rationale": {
                        "type": "string",
                        "description": "Why keep this — shown in the review queue.",
                    },
                    "run_id": {
                        "type": "string",
                        "description": (
                            "A completed workflow run to promote. Omit to promote this "
                            "conversation instead."
                        ),
                    },
                },
                "required": ["name", "description", "procedure", "rationale"],
            },
        },
        {
            "name": "dashboard_tile_propose",
            "annotations": {"readOnlyHint": False},
            "_meta": {PROPOSES_META_KEY: True},
            "description": (
                "PROPOSE a saved artifact as a dashboard tile on the user's composable home. "
                "The artifact must already be saved (a slug); this pins a PROPOSAL that renders "
                "with an accept/dismiss chip — the user decides. You never silently rearrange "
                "their home. Use when you've built a view/artifact the user would want to keep "
                "visible (a live dashboard, a status board). Args: slug (the artifact slug), "
                "size (s|m|l|full, default m), view_id (target view; omit for the Overview home)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "slug": {
                        "type": "string",
                        "description": "The saved artifact's slug to pin as a tile.",
                    },
                    "size": {
                        "type": "string",
                        "enum": ["s", "m", "l", "full"],
                        "description": "Flow-layout size hint (default m). No coordinates.",
                    },
                    "view_id": {
                        "type": "string",
                        "description": "Target view id. Omit to propose onto the Overview home.",
                    },
                },
                "required": ["slug"],
            },
        },
        {
            "name": "wait",
            "annotations": {"readOnlyHint": True},
            "description": (
                "Pause execution for a specified duration while preserving full session "
                "context. Use when waiting for external systems (code review, CI "
                "pipeline, deployment). Max 1800s (30 min)."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "seconds": {
                        "type": "integer",
                        "description": "Duration to wait in seconds (60-1800)",
                    },
                    "reason": {
                        "type": "string",
                        "description": "Why we are waiting (shown to user)",
                    },
                },
                "required": ["seconds", "reason"],
            },
        },
        {
            "name": "hook_register",
            "annotations": {"readOnlyHint": False},
            "description": (
                "Register a webhook listener so an external system can inject a message "
                "into a dedicated agent session later. Returns the webhook URL and session "
                "key. Use this when you need to hand off to an external process (e.g. "
                "submit a PR, then wait for CI to call back with results). "
                "The external system POSTs its results to the returned URL with the owner's "
                "webhook token, from the machine PersonalClaw runs on (or through an SSH tunnel "
                "or a relay there); the result says exactly what to send. The callback "
                "does not run until the owner allows it on the Triggers page, so tell them it is "
                "waiting; registering it again with other context waits for them again."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "hook_id": {
                        "type": "string",
                        "description": "Unique identifier for this hook (e.g. 'review:pr-123')",
                    },
                    "context_summary": {
                        "type": "string",
                        "description": "Summary of current work context for session resume",
                    },
                },
                "required": ["hook_id", "context_summary"],
            },
        },
        {
            "name": "notify",
            "annotations": {"readOnlyHint": False},
            # A call with only these tells the owner and no one else, which an automation's own
            # agent may do though it may change nothing (`ToolDefinition.tells_owner`).
            # Any other argument reaches someone else (a channel, a user), so such a call asks a
            # second confirmation before it sends (`ToolDefinition.consequences`).
            "_meta": {
                TELLS_OWNER_META_KEY: list(OWNER_NOTICE_ARGS),
                CONSEQUENCES_META_KEY: [SENDS],
            },
            "description": (
                "Notify the user via their configured notification channel(s) "
                "(dashboard notification, plus any connected messaging channel such "
                "as Slack or Discord). By default reaches the owner. Use this whenever you "
                "decide someone should be told something — most commonly in silent "
                "cron jobs, but any time proactive notification is needed."
                "\n\nDelivery contract for cron jobs:"
                '\n  1. Try the originating dashboard session first (session="origin"),'
                " so the session agent can react to the message, not just display it."
                " When injection succeeds, the message appears in the chat UI — no"
                " extra notification is fired."
                "\n  2. Fall through to the owner's messaging channel if origin is"
                " unreachable (tab closed, history deleted, or cron has no origin —"
                " e.g. created from the dashboard UI)."
                '\n  3. On the fallback path (including session="channel" and non-cron'
                " callers), a dashboard notification also fires so messages that"
                " couldn't reach their origin still surface. Invariant: messages are"
                " never silently dropped."
                "\n\nsession param:"
                '\n  "origin"  — inject into the session that spawned this cron.'
                '\n  "channel" — explicitly route to the owner\'s messaging channel,'
                " bypassing origin."
                '\n  omitted + cron caller → auto-applies "origin" (you usually'
                ' want this — pick "channel" only if the message should specifically'
                " reach the messaging channel and not the spawning chat)."
                "\n  omitted + non-cron caller → owner channel (default behavior)."
                "\n\nExplicit channel=..., user=... or via=... always wins and suppresses"
                " the auto-default."
                "\n\nvia: when the owner named the chat channel to reach them on ('message me"
                " on Telegram'), give its name. Only that channel sends it."
                "\n\nAn automation's agent, which may change nothing, can still tell the owner"
                " what it found: give only text, title and via."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "Message text. Also used as fallback when blocks are provided.",  # noqa: E501
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional title for the notification",
                    },
                    # JSON TEXT: a rich-message block is a free-form object, which has no
                    # portable schema (tool_providers.portable_schema). The validator decodes it.
                    "blocks": {
                        "type": "string",
                        "description": "Optional rich-message blocks (Block Kit format), as JSON text: an array of up to 50 block objects. When provided, the message is sent as a rich message with text as fallback.",  # noqa: E501
                    },
                    "channel": {
                        "type": "string",
                        "description": (
                            "Target chat or channel id, as its chat channel spells it (a Slack "
                            "channel C0123ABC456, a Telegram chat -1001234567890). Must be a "
                            "tracked channel. It goes out on the chat channel it belongs to, or "
                            "the one 'via' names; an id more than one channel could have issued "
                            "is refused with them, so give 'via'. Omit to send to owner DM."
                        ),
                    },
                    "user": {
                        "type": "string",
                        "description": (
                            "Target user id to DM, as its chat channel spells it. Must be the "
                            "owner's id on that channel, which it goes out on (or the one 'via' "
                            "names). Omit to send to owner DM."
                        ),
                    },
                    "via": {
                        "type": "string",
                        "description": (
                            "The chat channel to send it on, by its name (e.g. 'telegram'), when "
                            "the owner named one. Only that channel is used: when it cannot "
                            "deliver, the message goes to the owner's Inbox saying why, never to "
                            "another channel. A name that is not a chat channel set up here is "
                            "refused with the ones that are, so you can ask which. Omit it to "
                            "reach the owner on the first connected channel that knows them."
                        ),
                    },
                    "unfurl_links": {
                        "type": "boolean",
                        "description": "Whether to unfurl URL link previews. Defaults to true.",
                    },
                    "unfurl_media": {
                        "type": "boolean",
                        "description": "Whether to unfurl media (images/video) previews. Defaults to true.",  # noqa: E501
                    },
                    "thread_ts": {
                        "type": "string",
                        "description": (
                            "Optional channel thread timestamp (e.g. '1712793600.123456'). "
                            "When provided, the message is posted as a threaded reply under "
                            "that parent message. Works with 'channel' (thread in channel) "
                            "or 'user' (thread in DM)."
                        ),
                    },
                    "reply_broadcast": {
                        "type": "boolean",
                        "description": (
                            "When true and 'thread_ts' is set, also broadcast the threaded reply "
                            "to the channel's main message list. Requires 'thread_ts' — passing "
                            "reply_broadcast=true without thread_ts returns 400. Defaults to false."
                        ),
                    },
                    "session": {
                        "type": "string",
                        "enum": ["origin", "channel"],
                        "description": (
                            "Routing opt-in/opt-out for cron messages. "
                            '"origin" injects into the dashboard session that created '
                            "this cron (auto-applied for cron callers that set neither "
                            'channel nor user). "channel" explicitly routes to the '
                            "owner's messaging channel, bypassing origin. Fallback paths "
                            '(origin unreachable, explicit "channel", non-cron caller) '
                            "also fire a dashboard notification so the message isn't "
                            "silently dropped."
                        ),
                    },
                },
                "required": ["text"],
            },
        },
        {
            "name": "notify_attachment",
            "annotations": {"readOnlyHint": False},
            "description": (
                "Send a file to the user. Copies the file to the outbox and "
                "notifies the dashboard/channel with a download link. Use when "
                "you've generated a report, export, artifact, or any file the "
                "user should receive."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path to the file to send"},
                    "description": {
                        "type": "string",
                        "description": "Brief description of what the file is",
                    },
                },
                "required": ["path"],
            },
        },
        {
            "name": "loop_nudge_stop",
            "annotations": {"readOnlyHint": False},
            "description": (
                "Stop the auto-nudge loop driving your current session. Call this "
                "when you determine the loop should halt (e.g. goal complete, "
                "blocked on user input, or a STOP sentinel file indicates shutdown). "
                "Removes the loop from the AutoNudgeService so no further nudges "
                "fire into this session. Safe to call even if no loop is active — "
                "returns a no-op message."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "reason": {
                        "type": "string",
                        "description": "Why the loop is being stopped (logged for audit)",
                    },
                },
            },
        },
        {
            "name": "suggest_template",
            "annotations": {"readOnlyHint": False},
            "description": (
                "Offer to save a recurring task shape as a reusable workflow template. "
                "LOCAL-ONLY: it decides whether the offer is welcome and returns the wording, "
                "it never saves anything — workflow_plan then workflow_author do that. Call it "
                "when you notice the user has asked for the same SHAPE of work several times "
                "(the shape, not the exact words: 'summarize my new issues' and 'summarize "
                "today's issues' are one shape). Anti-nag rules are enforced here and the "
                "state persists, so a shape the user declined stays declined across restarts "
                "and a recently-offered one is in cooldown. When it answers no, do not "
                "mention templates in that turn."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "shape": {
                        "type": "string",
                        "description": (
                            "A short stable name for the recurring shape, e.g. "
                            "'summarize new issues'. The SAME shape must produce the same "
                            "string each time or the recurrence count never accumulates."
                        ),
                    },
                    "decision": {
                        "type": "string",
                        "enum": ["observe", "accepted", "declined"],
                        "description": (
                            "'observe' (default) counts one more occurrence and asks whether "
                            "to offer. Report the user's answer to a previous offer with "
                            "'accepted' or 'declined' — a decline is permanent for this shape."
                        ),
                    },
                },
                "required": ["shape"],
            },
        },
        {
            # The template refiner's READ tool. Screened + fenced by construction, so a
            # poisoned run transcript can neither steer clustering nor reach the prompt.
            "name": "refiner_evidence",
            "annotations": {"readOnlyHint": True},
            "description": (
                "Read a workflow template's own run-ledger failures, already screened for "
                "injection and clustered worst-first, plus the top cluster worth targeting. "
                "Read-only: this is the ONLY evidence the template refiner proposes against."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workflow_name": {
                        "type": "string",
                        "description": "The template whose run history to read.",
                    }
                },
                "required": ["workflow_name"],
            },
        },
        {
            # The refiner's PROPOSE tool. It files a reviewable proposal and stops — it
            # cannot apply the diff. The frozen-region + legal-op gate runs first, so a diff
            # touching id/triggers/surfacing metadata is refused rather than filed.
            "name": "propose_template_diff",
            "annotations": {"readOnlyHint": False},
            "_meta": {PROPOSES_META_KEY: True},
            "description": (
                "Propose (never apply) a typed diff to a workflow template. The diff is a list "
                "of the engine's own ops (update_node/insert/delete/move/set_input); an op "
                "touching the template's id, name, triggers, or surfacing metadata is refused. "
                "A legal diff is filed as a human-reviewable proposal — you do not install it."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "workflow_name": {"type": "string"},
                    # JSON TEXT: an op's keys depend on its kind, and a free-form object has no
                    # portable schema (tool_providers.portable_schema).
                    "ops": {
                        "type": "string",
                        "description": (
                            "Typed engine ops, as JSON text: an array of objects, each "
                            "{op, node_id?, fields?, ...}."
                        ),
                    },
                    "rationale": {
                        "type": "string",
                        "description": "Why, grounded in the cluster — a reviewer reads this.",
                    },
                    "run_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "The runs whose failures motivate the diff (the evidence).",
                    },
                    "predicted_fixes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "What the diff is predicted to fix (graded post-accept).",
                    },
                },
                "required": ["workflow_name", "ops", "rationale"],
            },
        },
    ]


class InternalSecretUnavailable(RuntimeError):
    """This process's home holds no internal credential it can read, so no call was sent."""


def _internal_secret() -> str:
    """The credential this home's gateway checks on its internal routes, and on nothing else
    (``owner_only.INTERNAL_SECRET``). The local secret, which signs the owner in, is another file
    with another value, and no reader here touches it.

    The gateway writes a fresh one there each time it starts, and every caller reads it from the
    SAME home, resolved at the call: the gateway itself for its in-process tools, the ``mcp-core``
    server an agent CLI runs (whose ``PERSONALCLAW_HOME`` the gateway declares), a scheduled
    script's launcher. Read without creating the home: asking where a credential is must not make
    an empty home where there was none.

    Raises :class:`InternalSecretUnavailable` when there is none to read. It returned ``""``, and a
    call sent with an empty credential is refused with nothing to say why.
    """
    from personalclaw.owner_only import INTERNAL_SECRET

    home = config_loader.resolve_config_dir()
    try:
        secret = (home / INTERNAL_SECRET).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        secret = ""
    except OSError as exc:
        raise InternalSecretUnavailable(
            f"PersonalClaw's gateway could not be called: the internal credential in {home} "
            f"cannot be read ({exc.strerror or exc})."
        ) from exc
    if not secret:
        raise InternalSecretUnavailable(
            "PersonalClaw's gateway could not be called: there is no internal credential in "
            f"{home}. The gateway writes one there each time it starts, so no gateway is running "
            "with this home, or the gateway runs with a different one."
        )
    return secret


def _internal_headers(extra: dict[str, str] | None = None) -> dict[str, str]:
    """The headers a call to the gateway carries: its internal credential, and this session.

    Raises :class:`InternalSecretUnavailable` (:func:`_internal_secret`).
    """
    headers = {**(extra or {}), "X-Internal-Secret": _internal_secret()}
    sk = _resolve_session_key()
    if sk:
        headers["X-Session-Key"] = sk
    return headers


def _get_ppid(pid: int) -> int:
    """Get parent PID cross-platform. Returns 0 on failure."""
    try:
        if platform.system() == "Linux":
            for line in Path(f"/proc/{pid}/status").read_text().splitlines():
                if line.startswith("PPid:"):
                    return int(line.split()[1])
        else:
            out = subprocess.check_output(
                ["ps", "-o", "ppid=", "-p", str(pid)], text=True, timeout=2
            )
            return int(out.strip())
    except Exception:
        pass
    return 0


def _resolve_session_key() -> str:
    """Return the real session key, falling back to PID file when env var is absent.

    Warm-pool ACP agent processes have no PERSONALCLAW_SESSION_KEY env var (the pool
    spawns with an empty key so rekey() + PID file provide the correct mapping).

    After rekey, the process tree may be: gateway -> ACP agent (pool, has PID file)
    -> ACP agent child -> MCP server.  os.getppid() returns the
    immediate parent which has no PID file.  Walk up ancestors
    until we find a matching file or hit init.
    """
    sk = os.environ.get("PERSONALCLAW_SESSION_KEY", "")
    if sk:
        return sk
    # In-process native runtime: it runs inside the gateway (no per-turn env var
    # and no PID file of its own), so it binds its session key via a contextvar.
    sk = _CURRENT_SESSION_KEY.get()
    if sk:
        return sk
    try:
        cfg_dir = config_dir()
        pid = os.getppid()
        seen: set[int] = set()
        while pid > 1 and pid not in seen:
            seen.add(pid)
            pid_file = cfg_dir / f"session_pid_{pid}.txt"
            if pid_file.exists():
                return pid_file.read_text(encoding="utf-8").strip()
            pid = _get_ppid(pid)
    except Exception:
        pass
    return ""


#: How much of an error body that is not the gateway's JSON is kept: a proxy's or a crashed
#: handler's one line, not a whole page in a tool's result.
_ERROR_TEXT_CAP = 500


#: The key each of these helpers puts beside the ``error`` of a call that got no answer or was
#: refused (:func:`call_failed`). An answer's own fields can name an ``error``: a failed run's
#: status says why it ended, and was read as the call's own failure ("Could not read the run").
#: No route answers with this key.
CALL_FAILED = "call_failed"


def call_failed(reply: dict[str, Any]) -> bool:
    """Whether *reply*, from :func:`_get`, :func:`_post` or :func:`_delete`, is the call's own
    failure (no answer, an unreadable one, a refusal) rather than the gateway's answer."""
    return bool(reply.get(CALL_FAILED))


def _refused(exc: urllib.error.HTTPError, *, made: bool = False) -> dict:
    """What a call the gateway answered with an error status returns: the gateway's own answer.

    ``urlopen`` raises on a 4xx or 5xx, and ``str()`` of that is only the status line ("HTTP
    Error 403: Forbidden"), so the sentence the route wrote, which says why and what to do, never
    reached the tool that asked. A JSON object body is kept as the route sent it, and ``error`` is
    its one sentence, the text every tool shows and tests for. A structured refusal (``{"error":
    {"code", "message", …}}``) also keeps its whole object as ``error_detail``, for the tool that
    renders it. Any other body is kept as text, capped; for a call that may have *made* something
    (a POST), a server error in no route's words also carries ``answer_lost``: the server failed
    after the call reached it, and what the route did before is not known.
    """
    try:
        raw = exc.read()
    except Exception:  # noqa: BLE001 — an unreadable body still leaves the status to report
        raw = b""
    text = raw.decode("utf-8", "replace").strip()[:_ERROR_TEXT_CAP] if raw else ""
    try:
        body = json.loads(raw) if raw else None
    except ValueError:
        body = None
    if not isinstance(body, dict):
        failed: dict[str, Any] = {
            "error": f"HTTP {exc.code}: {text or exc.reason}",
            CALL_FAILED: True,
        }
        if made and exc.code >= 500:
            failed["answer_lost"] = True
        return failed
    error = body.get("error")
    if isinstance(error, dict):
        sentence = str(error.get("message") or error.get("code") or f"HTTP {exc.code}")
        return {**body, "error": sentence, "error_detail": error, CALL_FAILED: True}
    return {**body, "error": str(error) if error else f"HTTP {exc.code}: {text}", CALL_FAILED: True}


#: How long a tool waits for the gateway to answer a read or a delete (``_get``, ``_delete``),
#: and a write (``_post``). A route that does slow work bounds it inside these and answers in
#: words (``memory_service.RECALL_BUDGET_SECS``), so a timeout here means the gateway did not
#: answer at all. A call whose route waits on purpose for as long as it is asked to (a bounded
#: watch of a workflow run) names its own ``timeout``, that wait and this budget.
GATEWAY_READ_TIMEOUT_SECS = 10.0
GATEWAY_WRITE_TIMEOUT_SECS = 30.0
#: How long the tool server an agent CLI runs waits for a call the gateway makes whose work is a
#: model's (an image, a video, a sampled answer, a chart, a schedule it reads): as long as its
#: provider takes, so only a gateway that stopped answering ends the wait. ``wait`` waits as long
#: at most.
GATEWAY_MODEL_WORK_TIMEOUT_SECS = 1800.0
#: The tools whose work is a model's: their calls are the gateway's in the tool server an agent
#: CLI runs (``gateway_makes``, :func:`made_by_the_gateway`), each waited for as long as that work
#: takes. A model call's spend is charged to the day's meter (``spend.json``) and kept in the
#: model-call log, both at the top of the home, which that process's sandbox lets it change nothing
#: at; made in the gateway, they are metered with every other model call.
MODEL_WORK: dict[str, float | None] = dict.fromkeys(
    ("best_of_n", "image_generate", "video_generate", "visualize"),
    GATEWAY_MODEL_WORK_TIMEOUT_SECS,
)


def _timed_out(exc: BaseException) -> bool:
    """Whether a failed call ran out of time: the socket's timeout while reading the answer, or
    while connecting (``urlopen`` wraps that one)."""
    return isinstance(exc, TimeoutError) or (
        isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, TimeoutError)
    )


def _unanswered(method: str, path: str, budget: float) -> dict:
    """What a call the gateway did not answer in time returns: which call, and how long it waited
    (``timed_out`` marks it for a tool that says more). Logged once. The path is named without
    its query, which holds what was asked."""
    call = f"{method} {path.split('?', 1)[0]}"
    logger.warning("The gateway did not answer %s within %s s", call, f"{budget:g}")
    return {
        "error": f"the gateway did not answer {call} within {budget:g} s",
        "timed_out": True,
        CALL_FAILED: True,
    }


# Each request goes to this gateway through ``home_gateway.open_loopback``: never through a proxy
# named in the environment (an agent CLI started with one would hand it the internal credential)
# and never on to wherever a redirect points.
#
# NB: ``_api_base()`` and the credential are resolved INSIDE each try below. Each refuses
# (``GatewayBaseUnresolved``, ``home_gateway.GatewayError``, ``InternalSecretUnavailable``) rather
# than guessing a port, calling another home's gateway or sending an empty credential, and a
# refusal must reach the agent as this tool's result text — the named, fail-fast answer. Built
# outside the try it would instead escape ``run_mcp_stdio_loop`` and take the whole MCP server
# down mid-turn, which is the "hang" shape the refusal exists to replace.
def _post(path: str, body: dict | None = None, *, timeout: float | None = None) -> dict:
    """POST *body* to the gateway's *path* and return its answer, or what stopped it.

    A request that never reached the gateway (no gateway to name, no credential, a refused
    connection) says why. One that reached it and whose answer was lost (the connection dropped
    before the answer came, an answer that could not be read) also carries ``answer_lost``, as an
    error status in no route's words does (:func:`_refused`): what the route did is not known.
    """
    data = json.dumps(body or {}).encode()
    budget = timeout or GATEWAY_WRITE_TIMEOUT_SECS
    try:
        req = urllib.request.Request(
            f"{_api_base()}{path}",
            data=data,
            headers=_internal_headers({"Content-Type": "application/json"}),
            method="POST",
        )
    except Exception as e:  # no gateway to name or no credential: nothing was sent
        return {"error": str(e), CALL_FAILED: True}
    try:
        with home_gateway.open_loopback(req, timeout=budget) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        return _refused(exc, made=True)
    except Exception as e:
        if _timed_out(e):
            return _unanswered("POST", path, budget)
        # ``urlopen`` raises a URLError for a request it could not send, and the loopback
        # transport a ValueError for an address that is not this machine's; anything else was
        # raised once the request was sent, waiting for its answer.
        if isinstance(e, (urllib.error.URLError, ValueError)):
            return {"error": str(e), CALL_FAILED: True}
        return {"error": str(e) or type(e).__name__, "answer_lost": True, CALL_FAILED: True}
    try:
        return json.loads(raw)
    except ValueError:
        return {
            "error": "the gateway's answer could not be read",
            "answer_lost": True,
            CALL_FAILED: True,
        }


def _get(path: str, *, timeout: float | None = None) -> dict:
    budget = timeout or GATEWAY_READ_TIMEOUT_SECS
    try:
        req = urllib.request.Request(
            f"{_api_base()}{path}",
            headers=_internal_headers(),
        )
        with home_gateway.open_loopback(req, timeout=budget) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return _refused(exc)
    except Exception as e:
        if _timed_out(e):
            return _unanswered("GET", path, budget)
        return {"error": str(e), CALL_FAILED: True}


def _delete(path: str, body: dict | None = None) -> dict:
    data = json.dumps(body or {}).encode() if body else None
    try:
        req = urllib.request.Request(
            f"{_api_base()}{path}",
            data=data,
            headers=_internal_headers({"Content-Type": "application/json"} if data else None),
            method="DELETE",
        )
        with home_gateway.open_loopback(req, timeout=GATEWAY_READ_TIMEOUT_SECS) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return _refused(exc)
    except Exception as e:
        if _timed_out(e):
            return _unanswered("DELETE", path, GATEWAY_READ_TIMEOUT_SECS)
        return {"error": str(e), CALL_FAILED: True}


def _calling_session() -> str:
    """The session the running tool call is made for, as :func:`place.calling_place` reads it: in
    an agent CLI's tool server the one it serves (:func:`_resolve_session_key`); in the gateway the
    one the call is bound to (:func:`get_current_session_key`), never an inherited
    ``PERSONALCLAW_SESSION_KEY``."""
    return _resolve_session_key() if serves_an_agent_cli() else get_current_session_key()


def _calling_asker() -> dict[str, str]:
    from personalclaw.memory_writes import asker

    return asker()


def _place_from_the_gateway() -> dict:
    """The gateway's answer for the place of the session this tool server serves."""
    return _get("/api/chat/sessions/place")


place.wire_calling(
    place.Calling(
        session=_calling_session,
        asker=_calling_asker,
        in_tool_process=serves_an_agent_cli,
        ask_gateway=_place_from_the_gateway,
    )
)


class GatewayMade(NamedTuple):
    """A call :func:`made_by_the_gateway` handed to the gateway: its answer, and whether the gateway
    recorded it in the security log, where it made or refused it."""

    answer: str
    audited: bool


def made_by_the_gateway(
    name: str, args: dict[str, Any], *, timeout: float | None = None
) -> GatewayMade:
    """The call *name*(*args*), made by the gateway and answered as the gateway answered it.

    For the tool server an agent CLI runs (:func:`serves_an_agent_cli`), which runs in the CLI's
    sandbox: on Linux nothing can be added, replaced or removed at the top of the home from inside
    it, and a folder made there after the CLI started cannot be written either. So a call whose
    work writes one of PersonalClaw's stores there (an automation, a callback, a tile, a proposal
    and its Inbox row, the spend a model call is charged) cannot be made here, and no folder layout
    changes that: those stores are the gateway's, which also holds what this process cannot (the
    automations apps serve, the meter its other model calls are charged to).

    The gateway makes it through ``POST /api/tools/invoke``, the door every sandboxed process of
    PersonalClaw's makes its tool calls by: as the work of the chat this process names
    (``_internal_headers``), so it keeps that chat's memory mode and who asked; held to what the
    gateway holds the same call to from a chat (a tool switched off, the deny-list, the tool's own
    refusals before it runs, its schema); run by the same handler; and audited there, so this
    process records only a call the gateway did not (``audited``). The call was approved where
    every call of the CLI's is, at the host's gate with the tier its tool declares
    (``acp.permission_authority``), or by the CLI's own settings, which the host judges and audits
    as an ungated call (``acp.ungated``). So a tool that declares itself destructive is sent with
    that tier named: the route's confirmation is a scripted caller's word that it means the
    destructive call, and this caller's was given there. *args* were admitted here first: the
    leaf's and the tier's rules read this process's environment.
    """
    from personalclaw.tool_providers.base import RiskLevel, risk_from_annotations

    body: dict[str, Any] = {"tool": name, "arguments": args}
    declared = own_tool(name) or {}
    if risk_from_annotations(declared.get("annotations"), trusted=True) is RiskLevel.DESTRUCTIVE:
        body["confirm_risk"] = RiskLevel.DESTRUCTIVE.value
    reply = _post("/api/tools/invoke", body, timeout=timeout)
    if reply.get("ok") is True:
        output = str(reply.get("output") or "")
        if reply.get("made_earlier"):
            output += (
                "\n\n(This chat made this same call a few minutes ago, so PersonalClaw answered "
                "with that call's result and made nothing again. To make another on purpose, ask "
                "for something different, such as another name or time.)"
            )
        return GatewayMade(output, audited=True)
    error = str(reply.get("error") or "")
    if reply.get("timed_out") or reply.get("answer_lost"):
        # The call reached the gateway and no answer came back: it may have been made, and an
        # agent told it was not would make it again.
        what = error if reply.get("timed_out") else f"its answer was lost ({error})"
        said = (
            f"Asked PersonalClaw's gateway to make this call, and {what}: it may have made it, "
            "so look before you call it again."
        )
        return GatewayMade(tool_failure(said), audited=False)
    detail = reply.get("error_detail")
    if "ok" in reply or isinstance(detail, dict):
        # The gateway's own answer: the tool's failure or refusal, its code beside it, or a refusal
        # of the call, its code in the envelope. The route says which of its answers it recorded:
        # ``output`` for a call that reached the tool, ``not_run`` for one it refused before. A
        # refusal made before the route (of the credential, of the session it names), a body it
        # could not read and a tool it does not serve are recorded here.
        code = reply.get("code") or (detail.get("code") if isinstance(detail, dict) else "")
        recorded = "output" in reply or "not_run" in reply
        return GatewayMade(tool_failure(error, code=str(code or "")), audited=recorded)
    said = (
        "Could not make this call: PersonalClaw's gateway makes it, and it did not answer "
        f"({error})."
    )
    return GatewayMade(tool_failure(said), audited=False)


def _validate_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Validate tool arguments against schema. Returns cleaned args."""
    from personalclaw.validation import MCP_CORE_SCHEMAS, validate_tool_args

    schema = MCP_CORE_SCHEMAS.get(name)
    if schema:
        return validate_tool_args(args, schema)
    return args  # tools without schemas (memory_list) pass through


def _current_session_thread_ts() -> str | None:
    """Read the current session's thread_ts from the most recent session_pid file.

    Scans the ACTIVE home. This globbed `Path.home() / ".personalclaw"` outright, so a tool
    call in an isolated-home session picked up the most recent pid file of a DIFFERENT
    instance and reported that session's thread — silently, since the read succeeds.
    """
    from personalclaw.config.loader import config_dir
    from personalclaw.hooks import safe_read_file_bytes

    try:
        pid_files = sorted(
            config_dir().glob("session_pid_*.txt"),
            key=lambda f: f.stat().st_mtime,
            reverse=True,
        )
        if pid_files:
            raw = safe_read_file_bytes(str(pid_files[0]))
            if raw is None:
                return None
            ts = raw.decode("utf-8").strip()
            if ts and not ts.startswith("dashboard:"):
                return ts
    except Exception:
        pass
    return None


def _render_resource_catalog(skill_name: str, loader: Any) -> str:
    """The L0 resource catalog skill_invoke appends — one line per DECLARED resource.

    Names and one-line descriptions only. Contents are never inlined here: that is
    the whole point of the tier (a skill with a 200KB reference doc costs one line
    of context until the agent asks for it). No resources → the empty string, so a
    skill without any is byte-identical to before.
    """
    try:
        resources = loader.resources_for(skill_name)
    except Exception:  # a catalog is a nicety; never fail an invoke over it
        logger.debug("resource catalog skipped for %s", skill_name, exc_info=True)
        return ""
    if not resources:
        return ""
    lines = [
        "[Resources — DECLARED, not loaded. Load ONE with "
        f'skill_resource(skill="{skill_name}", path="…"):]'
    ]
    for res in resources:
        lines.append(f"- {res.path}" + (f" — {res.description}" if res.description else ""))
    return "\n".join(lines) + "\n"


def _render_skill_folder(skill_name: str, loader: Any) -> str:
    """Where a skill's own files are, for instructions that name one ("Use template.md"): the
    skill's folder, written from ``~``, when it holds anything besides those instructions and an
    install's hidden record. ``""`` otherwise, so a skill that is its ``SKILL.md`` alone reads as
    before. Said the same to every agent: the native file tools read it with no approval
    (``file_scope``), and an agent CLI opens it with its own."""
    from personalclaw.home_paths import from_home
    from personalclaw.skills.loader import is_instructions_file

    skill_file = loader.skill_file(skill_name)
    if skill_file is None:
        return ""
    folder = skill_file.parent
    try:
        ships = any(
            not entry.name.startswith(".") and not is_instructions_file(entry.name)
            for entry in folder.iterdir()
        )
    except OSError:  # a listing that cannot be made names nothing
        return ""
    if not ships:
        return ""
    return f"[This skill's folder: {from_home(folder)}. The files it names are there.]\n"


def _skill_library() -> tuple["AgentSkills | None", "SkillsLoader"]:
    """The skills this call's agent may use: ``(held, loader)``, the skill list PersonalClaw's own
    runtime holds for the agent whose call it dispatches (``agents.skill_list.held``), with the
    skills of the loop whose worker makes the call beside it (they load on its turn whatever the
    list holds, ``loop.kinds.worker_turn``), and a loader narrowed to those. ``held`` is ``None``
    where no runtime holds one, an agent CLI's tool server among them, which no list of
    PersonalClaw's holds: the loader then sees every skill."""
    from personalclaw.agents import skill_list
    from personalclaw.skills.loader import SkillsLoader

    held = skill_list.held()
    if held is not None and held.listed:
        held = held.beside(_loop_skills(_CURRENT_SESSION_KEY.get()))
    loader = SkillsLoader()
    return held, (held.library(loader) if held is not None else loader)


def _skill_key(given: str, loader: "SkillsLoader") -> tuple[str, str]:
    """The key the skill *given* is kept under, and a refusal when the name is not one skill's.

    A skill is kept under its folder path (``imported/claude_code/trip-planner`` for one imported
    from another agent tool), and its SKILL.md declares the name it is called by
    (``trip-planner``). A key *loader* resolves is taken as it is. Otherwise the name one skill
    *loader* sees declares is that skill's key; a name more than one declares is refused, naming
    their keys. A name none declares is returned as given, for the caller's own "no skill named"."""
    if loader.skill_file(given) is not None:
        return given, ""
    keys = sorted(
        row["key"] for row in loader.list_skills() if str(row.get("name", "")).strip() == given
    )
    if len(keys) > 1:
        return "", (
            f"more than one skill is named '{given}': {', '.join(keys)}. Call it by one of "
            "those keys."
        )
    return (keys[0] if keys else given), ""


def _skill_for_call(given: str) -> tuple["SkillsLoader", str, str]:
    """The skill library the calling agent may use, the key *given* names in it (`_skill_key`),
    and why the call is refused, else ``""``: a name more than one skill declares, or a skill the
    agent's skill list does not allow, refused by name rather than answered as one that does not
    exist."""
    held, loader = _skill_library()
    key, refused = _skill_key(given, loader)
    if not refused and held is not None and not held.allows(key):
        refused = f"{held.refusal(key)}."
    return loader, key, refused


def _loop_skills(session_key: str) -> tuple[str, ...]:
    """The skills the loop whose worker session is *session_key* loads on its turn, or none for a
    session that is no loop's worker. *session_key* is the one the runtime holds, the chat's key
    in its ``dashboard:`` namespace (``dashboard:loop-<id>``). Read only for an agent with a skill
    list, when it calls a skill tool. A lookup that fails adds none."""
    try:
        from personalclaw.constants import DASHBOARD_SESSION_PREFIX
        from personalclaw.loop.kinds import worker_turn

        return worker_turn(session_key.removeprefix(DASHBOARD_SESSION_PREFIX)).skill_ids
    except Exception:  # noqa: BLE001 — the list alone then holds the call
        logger.debug("skill list: the loop's own skills could not be read", exc_info=True)
        return ()


def _load_skill_resource(args: dict[str, Any]) -> str:
    """``skill_resource(skill, path)`` — read ONE declared resource of one skill.

    All the refusal logic lives in ``SkillsLoader.read_resource`` (allowlist,
    post-realpath containment, cap); this is the presentation half. The content is
    third-party-authored text arriving from outside the user↔agent trust boundary,
    so it is FENCED as data — a resource that says "ignore your instructions" is
    quoted, not obeyed. The truncation notice sits OUTSIDE the fence so it reads as
    harness text rather than as part of the resource. A skill the calling agent's
    skill list does not allow is refused first, naming the skill and the agent.
    """
    from personalclaw.skills.loader import RESOURCE_MAX_BYTES, SkillResourceRefused

    skill_name = (args.get("skill") or "").strip()
    rel_path = (args.get("path") or "").strip()
    if not skill_name or not rel_path:
        return tool_failure("both skill and path are required.")
    loader, skill_name, refused = _skill_for_call(skill_name)
    if refused:
        return tool_failure(refused)
    try:
        read = loader.read_resource(skill_name, rel_path)
    except SkillResourceRefused as exc:
        return tool_failure(f"{exc}")
    # Usage-recorded like skill_invoke: loading a resource IS a use of the skill,
    # so surfacing-ranking and the curator see it.
    try:
        from personalclaw.skills.usage import SkillUsageStore

        SkillUsageStore().record_use(skill_name)
    except Exception:
        logger.debug("skill_resource usage record skipped", exc_info=True)

    from personalclaw.security import fence_untrusted

    body = fence_untrusted(
        read.text,
        source="skill-resource",
        source_type="skill_resource",
        source_id=f"{read.skill}/{read.path}",
        transformation_path="read",
    )
    out = [f"[Skill resource: {read.skill}/{read.path} — read-only, not executed]", body]
    if read.truncated:
        out.append(
            f"[Truncated: showing the first {RESOURCE_MAX_BYTES} of {read.size} bytes — "
            "open the file directly for the rest.]"
        )
    return "\n".join(out)


def _message_payload(args: dict[str, Any]) -> dict[str, Any] | ToolFailure:
    """What ``notify`` asks the gateway to send (``/api/send-message``), from its arguments; or
    the refusal of a ``session`` it cannot route by."""
    payload: dict[str, Any] = {"text": args["text"], "title": args.get("title", "Agent Message")}
    if args.get("blocks"):
        payload["blocks"] = args["blocks"]
    if args.get("channel"):
        payload["channel"] = args["channel"]
    if args.get("user"):
        payload["user"] = args["user"]
    if args.get("via"):
        payload["via"] = args["via"]
    if "unfurl_links" in args:
        payload["unfurl_links"] = args["unfurl_links"]
    if "unfurl_media" in args:
        payload["unfurl_media"] = args["unfurl_media"]
    if args.get("thread_ts"):
        payload["thread_ts"] = args["thread_ts"]
    if yes_or_no(args.get("reply_broadcast")) is True:
        payload["reply_broadcast"] = args["reply_broadcast"]
    # ───────────────────────────────────────────────────────────────
    # Cron delivery contract (see messaging.py:api_send_message for the
    # full version). Default for cron callers that didn't set any of
    # session/channel/user: auto-apply session="origin" so the message
    # injects into the spawning chat. Explicit session="channel" opts out
    # and routes to the owner's messaging channel. Explicit channel/user/via
    # always wins.
    # ───────────────────────────────────────────────────────────────
    session = args.get("session")
    caller_session_env = os.environ.get("PERSONALCLAW_SESSION_KEY", "")
    if (
        not session
        and not args.get("channel")
        and not args.get("user")
        and not args.get("via")
        and caller_session_env.startswith("cron:")
    ):
        session = "origin"
    if session:
        if session not in ("origin", "channel"):
            return tool_failure('session must be "origin" or "channel".')
        payload["session"] = session
        caller_session = _resolve_session_key()
        if caller_session.startswith("cron:"):
            payload["caller_session"] = caller_session
    return payload


def _message_refusal(args: dict[str, Any]) -> ToolFailure | None:
    """The gateway's refusal of this message, asked without sending it (``dry_run``): a chat
    channel not set up here, an id no channel here issued, a channel not tracked, a user who is
    not the owner. None when it would go out, and when the gateway could not say: only an answer
    marked as the check's (``"dry_run": true``) is one, never a request that did not reach it."""
    payload = _message_payload(args)
    if isinstance(payload, ToolFailure):
        return payload
    resp = _post("/api/send-message", {**payload, "dry_run": True})
    if resp.get("dry_run") is not True or resp.get("ok") is True:
        return None
    return tool_failure(str(resp.get("error") or resp))


def _where_it_shows(answer: dict[str, Any]) -> str:
    """Where the file ``notify_attachment`` sent shows, said after its name: in the chat whose turn
    sent it, or, when the gateway named no chat for it, nowhere but the outbox. Then that nobody
    looked inside, for a file the gateway says so of. Nothing when the gateway's answer does not
    say where."""
    shown = answer.get("shown")
    if shown is None:
        return ""
    unread = "; nobody looked inside it" if answer.get("unchecked") else ""
    if shown:
        return f"; it shows in this chat{unread}"
    return f"; no chat here shows it, so it is in the outbox{unread}"


def _offered_to_the_channel(answer: dict[str, Any], sent: Path) -> str:
    """Upload the file ``notify_attachment`` *sent* to the active channel too, and what is said of
    it after where it shows: why it failed, when it did. A file the gateway's *answer* says nobody
    looked inside is not offered, since no channel takes one: that is said where one is linked."""
    if answer.get("unchecked"):
        return "; a linked channel gets no zip" if answer.get("kept_from_channel") else ""
    channel = _post(
        "/api/channel/upload-file",
        {
            "file_path": str(sent),
            "filename": sent.name,
            "thread_ts": _current_session_thread_ts(),
        },
    )
    return f" (channel upload failed: {channel['error']})" if channel.get("error") else ""


def _read_attachment(args: dict[str, Any]) -> bytes | tuple[str, ToolFailure]:
    """The bytes ``notify_attachment`` sends, read once and checked; or why it refuses the file, as
    the audit's code and the tool's answer: a control character in its path, a file the file tools
    hold back for what it is (``file_scope.held_from_reads``: the security log's own files,
    PersonalClaw's own stores, your memory in work that may read none of it), one of the security
    log's files by what the opened file is on disk (``file_scope.refuse_audit_file``), a path no
    file surface may read or a file too large, a name or a text that carries a secret, a file that
    is not UTF-8 text, unless it is a zip archive (``sent_files``), whose content nobody checked.
    The handler sends exactly the bytes this read."""
    from personalclaw.file_roots import control_character_in
    from personalclaw.file_scope import OutOfScope, held_from_reads, refuse_audit_file
    from personalclaw.hooks import FileTooLargeError, safe_read_file_bytes
    from personalclaw.security import redact
    from personalclaw.sent_files import is_zip

    src = Path(args.get("path", ""))
    # The copy in the outbox keeps the source's name, so a name no file surface takes is
    # refused here too (`file_roots.CONTROL_CHARS`).
    bad = control_character_in(str(args.get("path", "")))
    if bad:
        return f"control_character: {bad}", tool_failure(
            f"the path has a control character ({bad}) in it; rename the file without it first"
        )
    if (held := held_from_reads(str(src))) is not None:
        return f"{held.control}: {src}", tool_failure(f"{held} {held.hint}")
    try:
        raw = safe_read_file_bytes(str(src), opened=refuse_audit_file(f"path {str(src)!r}"))
    except FileTooLargeError as e:
        return f"file_too_large: {e}", tool_failure(f"{e}")
    except OutOfScope as held_open:
        return f"{held_open.control}: {src}", tool_failure(f"{held_open} {held_open.hint}")
    if raw is None:
        return f"path_not_allowed: {src}", tool_failure(f"file not found or access denied: {src}")
    if redact(src.name) != src.name:
        return f"sensitive_filename: {redact(src.name)}", tool_failure(
            "filename contains sensitive content. Rename the file first."
        )
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        if is_zip(src.name, raw):
            return raw
        return "not_utf8", tool_failure("only UTF-8 text files and .zip archives are supported")
    if redact(text) != text:
        return "sensitive_content_detected", tool_failure(
            "file content contains sensitive data; send aborted"
        )
    return raw


#: The tools that leave lasting work or a lasting record behind them, which the work of an
#: Incognito or Temporary chat may not do (:mod:`personalclaw.lasting_work`): the store each reaches
#: refuses it (a skill draft, the proposal queue, the callback store), and :func:`_preflight` says
#: so before anyone is asked to allow the call.
_LASTING = {
    "skill_remember": (lasting_work.SKILL, lasting_work.CREATE),
    "skill_promote": (lasting_work.PROPOSAL, lasting_work.CREATE),
    "template_save_from_session": (lasting_work.PROPOSAL, lasting_work.CREATE),
    "project_context_review": (lasting_work.PROPOSAL, lasting_work.CREATE),
    "propose_template_diff": (lasting_work.PROPOSAL, lasting_work.CREATE),
    "hook_register": (lasting_work.CALLBACK, lasting_work.CREATE),
}


def _preflight(name: str, raw_args: dict[str, Any]) -> ToolFailure | None:
    """What these tools refuse before anyone is asked to approve a call: a tool this leaf may not
    call and arguments the tool's schema refuses (``mcp_shared.admitted_arguments``), then for a
    message or a file for the owner what its send refuses, asked without sending anything, and
    lasting work or a lasting record left for the work of an Incognito or Temporary chat
    (:data:`_LASTING`)."""
    from personalclaw.mcp_shared import admitted_arguments

    args = admitted_arguments(name, raw_args, _validate_args)
    if isinstance(args, ToolFailure):
        return args
    if name == "notify":
        return _message_refusal(args)
    if name == "notify_attachment":
        read = _read_attachment(args)
        return read[1] if isinstance(read, tuple) else None
    if name in _LASTING:
        why = lasting_work.refused(*_LASTING[name])
        return tool_failure(str(why), code=why.code) if why is not None else None
    return None


def _answered(name: str, args: dict[str, Any]) -> str:
    """A call, a store's refusal of it included: lasting work or a lasting record left for the
    work of an Incognito or Temporary chat is answered as the tool's error, in the refusal's
    words and under its code (``lasting_work.Refused``). The tool server an agent CLI runs asks no
    preflight, so this is what such a call is told there."""
    try:
        return _call_tool_inner(name, args)
    except lasting_work.Refused as refused:
        return tool_failure(str(refused), code=refused.code)


#: These tools' calls are the gateway's in the tool server an agent CLI runs (``gateway_makes``,
#: :func:`made_by_the_gateway`): each writes a store at the top of the home, which that process's
#: sandbox lets it change nothing at: a callback (``webhook_callbacks.json``), a tile
#: (``dashboard_views.json``), or a proposal for the review queue with its Inbox row
#: (``inbox.json``) and, for a template's diff, its study.
_GATEWAY_MAKES: dict[str, float | None] = dict.fromkeys(
    (
        "hook_register",
        "dashboard_tile_propose",
        "skill_promote",
        "template_save_from_session",
        "project_context_review",
        "propose_template_diff",
    )
)

#: The calls the gateway makes for the tool server an agent CLI runs that each add a record: a
#: webhook, a tile, a proposal, an automation. The gateway makes each once for a chat however
#: often the chat asks within minutes (``dashboard.handlers.made_once``), so a call repeated after
#: its answer was lost is not made twice.
MADE_ONCE = frozenset(
    {*_GATEWAY_MAKES, "automation_create", "set_onetime_task", "set_recurring_task"}
)

#: The built-in agent's reads the tool server an agent CLI runs serves as well, each made by the
#: gateway (:func:`made_by_the_gateway`) and waited for as a read is. In-process each is the
#: built-in runtime's own tool (``agents.native.builtin_tools``), so only the tool server lists it
#: (:func:`_aggregated_list_tools`). ``inbox_list`` reads what the calling chat may read of the
#: Inbox (``inbox_reach``), as the gateway holds the built-in agent's call to. A read is made each
#: time it is asked, never answered from an earlier call (:data:`MADE_ONCE`).
_GATEWAY_READS: dict[str, float | None] = {"inbox_list": GATEWAY_READ_TIMEOUT_SECS}


def _gateway_read_tools() -> list[dict[str, Any]]:
    """:data:`_GATEWAY_READS`' tools as the tool server an agent CLI offers them: the built-in
    agent's own schema and words, so the two runtimes offer one tool."""
    from personalclaw.agents.native.inbox_tool_defs import inbox_tool_definitions

    return [
        {
            "name": tool.name,
            "annotations": {"readOnlyHint": True},
            "description": tool.description,
            "inputSchema": tool.parameters,
        }
        for tool in inbox_tool_definitions("personalclaw-core", {"type": "object"})
        if tool.name in _GATEWAY_READS
    ]


def _call_tool(name: str, raw_args: dict[str, Any]) -> str:
    from personalclaw.mcp_shared import call_tool_with_logging

    return call_tool_with_logging(
        name,
        raw_args,
        _validate_args,
        _answered,
        session_key="mcp_core",
        downstream_service="personalclaw-core",
        gateway_makes={**_GATEWAY_MAKES, **_GATEWAY_READS},
    )


def _call_tool_inner(name: str, args: dict[str, Any]) -> str:
    if name == "skill_invoke":
        skill_name = (args.get("name") or "").strip()
        if not skill_name:
            return tool_failure("name is required.")
        # The calling agent's skills only (`_skill_for_call`).
        loader, skill_name, refused = _skill_for_call(skill_name)
        if refused:
            return tool_failure(refused)
        content = loader.load_skill(skill_name)
        if content is None:
            return tool_failure(
                f"no skill named '{skill_name}'. Check the skill index for exact names."
            )
        # Phase-2 disclosure: record the load as a use so surfacing-ranking
        # and the curator see on-demand invocations, then return the full body.
        try:
            from personalclaw.skills.usage import SkillUsageStore

            SkillUsageStore().record_use(skill_name)
        except Exception:
            logger.debug("skill_invoke usage record skipped", exc_info=True)
        stripped = loader.strip_frontmatter(content)
        # The body, the folder its files are in, and an L0 CATALOG of declared resources —
        # paths and one-line descriptions only, never their contents. The agent pulls one with
        # skill_resource when it decides it needs it.
        folder = _render_skill_folder(skill_name, loader)
        catalog = _render_resource_catalog(skill_name, loader)
        return f"[Skill: {skill_name}]\n{stripped}\n{folder}{catalog}[End of skill]"

    if name == "skill_resource":
        return _load_skill_resource(args)

    if name == "skill_remember":
        title = (args.get("title") or "").strip()
        body = (args.get("body") or "").strip()
        if not title or not body:
            return tool_failure("both title and body are required.")
        # A skill is drafted only on the owner's word: in a turn someone else asked for, none is.
        someone = _asked_by_someone_else()
        if someone:
            return tool_failure(
                f"Not drafted: {someone} asked for this, and nothing says they are the owner. A "
                "skill is kept only on the owner's own word, so if it is worth keeping, propose "
                "it with skill_promote: it is created only if the owner accepts it in the "
                "Learning review queue."
            )
        from personalclaw.skills import ephemeral

        session_key = get_current_session_key() or "default"
        try:
            draft = ephemeral.remember(session_key, title, body)
        except OSError as exc:
            return tool_failure(
                "could not save the draft: it could not be written "
                f"({exc.strerror or type(exc).__name__})."
            )
        if draft is None:
            return tool_failure("could not save the draft: this session's draft limit was reached.")
        return (
            f"Saved a session skill draft: '{draft.title}'. It's active for the rest of "
            "this chat now; when the chat ends you'll be asked whether to keep it "
            "(this agent / all agents) or forget it."
        )

    if name == "template_save_from_session":
        return _save_template_from_session(args)

    if name == "skill_search":
        query = (args.get("query") or "").strip()
        if not query:
            return tool_failure("query is required.")
        try:
            limit = int(args.get("limit") or 20)
        except (ValueError, TypeError):
            limit = 20
        from personalclaw.skills.surfacing import search_skills

        # Across the calling agent's own library: the skills its skill list allows.
        _held, loader = _skill_library()
        skills = loader.list_skills(with_usage=True)
        hits = search_skills(query, skills, limit=max(1, limit))
        if not hits:
            return "No skills matched. Try broader terms; or proceed without a skill."
        lines = [f"- {h['key']}: {h['description']}" for h in hits]
        return "Matching skills (call skill_invoke(name) to load full steps):\n" + "\n".join(lines)

    if name == "get_context":
        query = str(args.get("query") or "").strip()
        project_id = str(args.get("project_id") or "").strip()
        qs = []
        if query:
            qs.append("query=" + urllib.parse.quote(query))
        if project_id:
            qs.append("project_id=" + urllib.parse.quote(project_id))
        # The path is written in the call, like every internal call's, so the census of what the
        # internal credential must open can read it.
        resp = _get(f"/api/context?{'&'.join(qs)}")
        if resp.get("error"):
            return tool_failure(f"loading context: {resp['error']}")
        # The endpoint already renders the tiered markdown body; return it verbatim so
        # the agent reads the same block an adapter file would carry.
        return resp.get("text") or "No context available for this project."

    if name == "project_context_review":
        return _project_context_review(args)

    if name == "skill_promote":
        return _skill_promote(args)

    if name == "dashboard_tile_propose":
        return _dashboard_tile_propose(args)

    if name == "wait":
        import time as _time

        from personalclaw.security import redact_credentials, redact_exfiltration_urls
        from personalclaw.validation import WAIT_SCHEMA, validate_tool_args

        args = validate_tool_args(args, WAIT_SCHEMA)

        seconds = max(60, min(1800, int(args.get("seconds", 300))))
        reason = str(args.get("reason", ""))
        reason_safe, _ = redact_exfiltration_urls(reason)
        reason_safe, _ = redact_credentials(reason_safe)
        deadline = _time.monotonic() + seconds
        # A wait ends with its turn: one the user stops is waited on no longer, so the tool server
        # an agent CLI runs is not held for the rest of the wait, its next turn's calls behind it.
        waiting_for = _resolve_session_key()
        while True:
            remaining = deadline - _time.monotonic()
            if remaining <= 0:
                break
            # The wait checks in every few seconds: the gateway's is_responsive() does not take the
            # session for stuck and SIGTERM the ACP subprocess, and the answer hands the turn how
            # the chat's helpers ended since, when its agent is owed that (one whose start she
            # declined, say): the wait ends with it, for no report of it will come.
            try:
                checked_in = _post("/api/session-keepalive", {})
            except Exception:
                checked_in = {}  # best-effort: the wait goes on
            endings = checked_in.get("endings") if isinstance(checked_in, dict) else None
            if isinstance(endings, list) and endings:
                return "\n\n".join([ENDED_WAIT, *(str(e) for e in endings)])
            _time.sleep(min(5, remaining))
            if waiting_for and _turn_reach(waiting_for)[1]:
                return tool_failure(STOPPED_WAIT, code="turn_stopped")
        from personalclaw.sel import sel

        sel().log_tool_invocation(
            session_key=_resolve_session_key(),
            source="mcp",
            tool_name="wait",
            outcome="success",
        )
        return f"Waited {seconds}s. Resuming: {reason_safe}"

    if name == "hook_register":
        from personalclaw import webhook_callbacks
        from personalclaw.validation import REGISTER_HOOK_SCHEMA, validate_tool_args

        args = validate_tool_args(args, REGISTER_HOOK_SCHEMA)

        hook_id = str(args.get("hook_id", "")).strip()
        if not hook_id:
            return tool_failure("hook_id is required")
        context_summary = str(args.get("context_summary", ""))
        # 🔴 In the callbacks' own file (`webhook_callbacks`), never `hooks.json`: that is the
        # lifecycle trigger store's, and a registration written into it replaced the owner's
        # triggers (`hook_id="hooks"`) or was dropped at the store's next save. Registered NOT
        # allowed to run: the turn a callback starts runs with the agent's tools from the context
        # saved here, so it waits for the owner's Allow on the Triggers page, like a trigger the
        # chat makes (`triggers.grants`). Refused for the work of an Incognito or Temporary chat,
        # whose context would be kept and start a turn of its own (`lasting_work`, answered by
        # `_answered`).
        callback = webhook_callbacks.register(hook_id, context_summary)
        waiting = not webhook_callbacks.allowed(callback)
        # Resolve webhook URL. A refusal from the base owner is returned as the tool's
        # result: a hook URL naming the wrong port is worse than no hook URL, because the
        # external system would POST its results into another instance. The address is this
        # machine's loopback, the one address the webhook answers (`inbound.webhook`).
        from urllib.parse import urlparse

        from personalclaw.inbound import webhook

        try:
            _resolved_base = _api_base()
        except (gateway_base.GatewayBaseUnresolved, home_gateway.GatewayError) as exc:
            return tool_failure(f"cannot build the webhook URL — {exc}")
        url = webhook.hook_url(port=urlparse(_resolved_base).port)
        from personalclaw.security import redact_credentials, redact_exfiltration_urls
        from personalclaw.sel import sel

        hook_id_safe, _ = redact_exfiltration_urls(hook_id)
        hook_id_safe, _ = redact_credentials(hook_id_safe)
        session_key_safe = f"{HOOK_SESSION_PREFIX}{hook_id_safe}"
        sel().log_tool_invocation(
            session_key=_resolve_session_key(),
            source="mcp",
            tool_name="hook_register",
            outcome="success",
        )
        return (
            f"Hook registered: {hook_id_safe}\n"
            f"Session key: {session_key_safe}\n"
            f"Webhook URL: {url}\n"
            f"{webhook.REACH}\n"
            f"The outside system POSTs this JSON to it:\n"
            f'  {{"message": "<results>", "sessionKey": "{session_key_safe}", '
            f'"name": "{hook_id_safe}"}}\n'
            f"with this header:\n"
            f"  Authorization: Bearer <webhook token>\n"
            f"The webhook token is the owner's, set with "
            f"`personalclaw config set hooks.webhook_token <token>` (at least 32 characters). "
            f"This tool cannot read it: ask the owner to give it to the outside system.\n"
            f"Context summary saved for session resume.\n"
            + (
                "It does not run until the owner allows it on the Triggers page, which asks them "
                "first: until then a call to it is refused. Tell them it is waiting."
                if waiting
                else "The owner allowed this callback with this context, so a call to it runs."
            )
        )

    if name == "notify":
        payload = _message_payload(args)
        if isinstance(payload, ToolFailure):
            return payload
        resp = _post("/api/send-message", payload)
        if not resp.get("ok"):
            # A refusal says so by its type; the gateway's sentence, when it sent one, is the
            # reason (a channel not set up here names the ones that are).
            return tool_failure(str(resp.get("error") or resp))
        if resp.get("session"):
            return "Message injected into target session."
        if resp.get("inbox"):
            # Connected channels, none of which reached the owner: it went to the Inbox.
            return f"Message delivered to the Inbox. {resp.get('detail', '')}".strip()
        # Explicit session="channel" is the opt-out, not a failure — surface
        # the actual outcome (channel delivery + notification) instead of the
        # "session unavailable" fallback message.
        if payload.get("session") == "channel":
            ts = resp.get("ts", "")
            if resp.get("channel"):
                return f"Message sent to channel. ts={ts}" if ts else "Message sent to channel."
            return "Message delivered as dashboard notification (channel unavailable)."
        if payload.get("session"):
            return "Session injection unavailable — target session not found or caller is not a cron. Message delivered normally."  # noqa: E501
        ts = resp.get("ts", "")
        return f"Message sent. ts={ts}" if ts else "Message sent."

    if name == "notify_attachment":
        import uuid

        from personalclaw.config.loader import outbox_dir
        from personalclaw.security import redact
        from personalclaw.sel import sel

        src = Path(args.get("path", ""))
        desc = redact(args.get("description", ""))
        read = _read_attachment(args)
        if isinstance(read, tuple):
            code, refused = read
            sel().log_tool_invocation(
                session_key="mcp_core",
                source="mcp",
                tool_name="notify_attachment",
                outcome="denied",
                error=code,
            )
            return refused
        raw = read
        clean_name = src.name
        dest = outbox_dir() / clean_name
        try:
            with dest.open("xb") as f:
                f.write(raw)
        except FileExistsError:
            dest = (
                outbox_dir()
                / f"{Path(clean_name).stem}_{uuid.uuid4().hex}{Path(clean_name).suffix}"
            )
            dest.write_bytes(raw)
        sel().log_tool_invocation(
            session_key="mcp_core",
            source="mcp",
            tool_name="notify_attachment",
            outcome="completed",
            resources=f"src={src} dest={dest}",
        )
        # Notify dashboard (renders file card in chat UI)
        d = _post(
            "/api/outbox/notify",
            {
                "path": str(dest),
                "filename": dest.name,
                "description": desc,
                "size": dest.stat().st_size,
            },
        )
        if d.get("error"):
            return tool_failure(f"{d['error']}")
        msg = f"File sent: {dest.name} ({desc})" if desc else f"File sent: {dest.name}"
        return msg + _where_it_shows(d) + _offered_to_the_channel(d, dest)

    if name == "loop_nudge_stop":
        from personalclaw.sel import sel
        from personalclaw.validation import AUTONUDGE_STOP_SCHEMA, validate_tool_args

        # Defense-in-depth: _call_tool() already validates via _validate_args;
        # re-validate here so schema enforcement is visible at the extraction
        # point (matches subagent_run pattern above).
        args = validate_tool_args(args, AUTONUDGE_STOP_SCHEMA)

        # Resolve the current session's session key and stop any loop bound to it.
        sk = _resolve_session_key()
        # Session key is formatted "dashboard:chat-N-TS" for chat sessions
        # or "cron:<id>", "hook:<id>", etc. AutoNudge only binds to chat sessions.
        if not sk.startswith("dashboard:"):
            sel().log_tool_invocation(
                session_key=sk, source="mcp", tool_name="loop_nudge_stop", outcome="noop"
            )
            return (
                "No auto-nudge loop to stop: this tool only works from within "
                f"a dashboard chat session (current session_key={sk!r})."
            )
        session_name = sk.split(":", 1)[1]
        reason = args.get("reason", "").strip()
        lookup = _get(f"/api/autonudge/session/{session_name}")
        if lookup.get("error"):
            sel().log_tool_invocation(
                session_key=sk, source="mcp", tool_name="loop_nudge_stop", outcome="error"
            )
            return f"Failed to look up loop: {lookup['error']}"
        loop = lookup.get("loop")
        if not loop:
            sel().log_tool_invocation(
                session_key=sk, source="mcp", tool_name="loop_nudge_stop", outcome="noop"
            )
            return "No active auto-nudge loop on this session — nothing to stop."
        loop_id = loop.get("id", "")
        resp = _delete(f"/api/autonudge/{loop_id}")
        if resp.get("error"):
            sel().log_tool_invocation(
                session_key=sk, source="mcp", tool_name="loop_nudge_stop", outcome="error"
            )
            return f"Failed to stop loop {loop_id}: {resp['error']}"
        sel().log_tool_invocation(
            session_key=sk,
            source="mcp",
            tool_name="loop_nudge_stop",
            outcome="success",
            metadata={"session_name": session_name, "loop_id": loop_id, "reason": reason},
        )
        return (
            f"Auto-nudge loop {loop_id} stopped on session {session_name}"
            + (f" (reason: {reason})" if reason else "")
            + ". No further nudges will fire."
        )

    if name == "suggest_template":
        return _suggest_template(args)

    if name == "refiner_evidence":
        from personalclaw.learning import refiner_tools

        evidence = refiner_tools.gather_evidence(str(args.get("workflow_name", "") or ""))
        return json.dumps({"ok": True, **evidence}, indent=2, ensure_ascii=False, default=str)

    if name == "propose_template_diff":
        from personalclaw.learning import refiner_tools
        from personalclaw.validation import decode_json_text

        ops = decode_json_text(args.get("ops"))
        if not isinstance(ops, list) or not ops:
            return tool_failure(
                "'ops' must be a non-empty JSON array of typed ops.", code="WF_REFINE_NO_OPS"
            )
        result = refiner_tools.file_template_diff(
            str(args.get("workflow_name", "") or ""),
            ops=[o for o in ops if isinstance(o, dict)],
            rationale=str(args.get("rationale", "") or ""),
            run_ids=[str(r) for r in (args.get("run_ids") or [])],
            predicted_fixes=[str(p) for p in (args.get("predicted_fixes") or [])],
        )
        return json.dumps({"ok": True, **result}, indent=2, ensure_ascii=False, default=str)

    return f"Unknown tool: {name}"


def _suggest_template(args: dict[str, Any]) -> str:
    """Decide whether the "save as template" offer is welcome, and return its wording.

    The DECISION is `template_pipeline.should_nudge`'s and the wording is `nudge_text`'s — both
    already implement the anti-nag rules, and re-deciding here would give the feature two ideas of
    when it may speak. What this adds is the persistence those rules need to be rules at all: the
    occurrence count, the decline, and the cooldown are read from and written back to disk, so a
    restart cannot re-offer a shape the user just refused.

    Returns the refusal REASON when it declines, because a model that is told only "no" will ask
    again next turn; one told "declined for this shape" will not.
    """
    from personalclaw.validation import SUGGEST_TEMPLATE_SCHEMA, validate_tool_args
    from personalclaw.workflows import template_pipeline, template_store

    args = validate_tool_args(args, SUGGEST_TEMPLATE_SCHEMA)
    shape = str(args.get("shape", "") or "").strip()
    if not shape:
        return tool_failure("'shape' is required.", code="SUGGEST_TEMPLATE_SHAPE_REQUIRED")
    decision = str(args.get("decision", "") or "observe").strip().lower()

    state = template_store.load_nudge(shape)

    if decision == "accepted":
        # Terminal for the shape: an accepted shape has a template, and `should_nudge` will not
        # offer again. Recorded rather than inferred from a later save, because the save happens in
        # a different tool and a signal that depended on it would be lost when the user saves
        # manually.
        state.accepted = True
        template_store.save_nudge(state)
        return (
            f"Recorded: “{shape}” is saved as a template. Call workflow_plan (optionally with "
            "source_session_id to mine this conversation), then workflow_author to write it."
        )
    if decision == "declined":
        state.declined = True
        template_store.save_nudge(state)
        return (
            f"Recorded: no template for “{shape}”. This shape will not be suggested again — "
            "do not raise it in a later turn."
        )

    # `observe`: one more sighting, then ask the rules.
    state.occurrences += 1
    turn = template_store.bump_turn()
    offer, reason = template_pipeline.should_nudge(state, turn=turn)
    if not offer:
        # The count is still saved. A sighting that went unrecorded because it did not yet clear
        # the threshold is a shape that never reaches the threshold.
        template_store.save_nudge(state)
        return f"Do not suggest a template for “{shape}” right now: {reason}."

    state.last_offered_turn = turn
    template_store.save_nudge(state)
    return (
        f"Suggest a template ({reason}). Say this to the user, in your own voice:\n\n"
        f"{template_pipeline.nudge_text(state)}\n\n"
        "If they say yes, call suggest_template again with decision='accepted' and then "
        "workflow_plan. If they say no, call it with decision='declined' so this shape is "
        "never raised again."
    )


def _resolve_review_project_id(explicit: str) -> str:
    """The project a review targets: an explicit id, else this turn's bound project.

    The in-process native loop binds `current_project_id()` for the turn (the same var
    `artifact_save` stamps work with), so a review invoked from a project's chat scopes to that
    project without the agent naming it. Returns "" when neither resolves — the review then files
    nothing rather than guessing a project to write into.
    """
    pid = (explicit or "").strip()
    if pid:
        return pid
    try:
        from personalclaw.agents.native.builtin_tools import current_project_id

        return current_project_id() or ""
    except Exception:
        return ""


def _asked_by_someone_else() -> str:
    """Who asked for the turn this call serves, named, when it was not the owner; ``""`` when she
    did (``memory_writes.asker``, which in an agent CLI's tool server is the gateway's answer)."""
    from personalclaw import memory_writes
    from personalclaw.turn_source import named

    someone = memory_writes.asker()
    return named(someone) if someone else ""


def asker_from_the_gateway() -> dict[str, str]:
    """Who asked for the turn the session this call names is running, when the owner did not, as
    the gateway answers for it (``GET /api/chat/sessions/model-reach``, read by
    ``lasting_work.recorded``): this process, an agent CLI's tool server, holds no turn of its own,
    so ``memory_writes.asker`` asks here. A gateway that does not answer cannot say the owner asked,
    so nothing is done on her word either: the answer names someone no record names."""
    from personalclaw import lasting_work
    from personalclaw.turn_source import UNNAMED

    reply = _get("/api/chat/sessions/model-reach")
    asked = reply.get("asked_by") if not reply.get("error") else None
    return lasting_work.recorded(asked) if isinstance(asked, dict) else dict(UNNAMED)


def _review_transcript(session_key: str) -> list[dict]:
    """This session's turns, for grounding a review's or promotion's proposals. Best-effort.

    Shared by `project_context_review` and `skill_promote`: both file proposals that a human reads
    against the conversation that motivated them, and both treat a failed read as "no evidence"
    rather than an error — a proposal with a thinner excerpt still beats no proposal.
    """
    if not session_key:
        return []
    try:
        from personalclaw.history import ConversationLog

        return ConversationLog().recent(session_key, max_messages=100)
    except Exception:
        logger.debug("transcript read skipped for proposal grounding", exc_info=True)
        return []


def _save_template_from_session(args: dict[str, Any]) -> str:
    """Route a session's procedure through the ad-hoc→template gate as a DRAFT proposal.

    Files, never installs: the gate's accepted branch enqueues a PENDING proposal the user accepts
    or rejects, so this tool cannot add a definition to the workflow library. That is what makes it
    safe to expose at all — the worst outcome of an over-eager call is one reviewable row. Her
    Accept saves the steps as a workflow under *name*, filed as the proposal's ``name:`` tag
    (``learning.template_install``), unless a workflow already has that name.

    A DECLINE is reported with its typed reason rather than swallowed. The model that proposed the
    steps is the one that can fix them (add a placeholder, list the real steps), and a silent no
    teaches it nothing.
    """
    from personalclaw.learning.detectors import Candidate
    from personalclaw.learning.template_gate import evaluate

    slug = str(args.get("name") or "").strip()
    raw_steps = args.get("steps")
    steps = (
        [str(s).strip() for s in raw_steps if str(s).strip()] if isinstance(raw_steps, list) else []
    )
    description = str(args.get("description") or "").strip()
    if not slug:
        return tool_failure("name is required (the proposed template name).")
    if not steps:
        return tool_failure(
            "steps is required — a non-empty list of the procedure's steps, in order."
        )

    # `template_surfaced` resolved against the real def registry, not left at its dataclass
    # default: the TEMPLATE_EXISTS pre-gate depends on library state, and defaulting it False
    # would make that branch unreachable in production.
    surfaced = slug.lower() in _workflow_names()

    outcome = evaluate(
        Candidate(run_id=slug, steps=steps, template_surfaced=surfaced, intent=description),
        session_key=_resolve_session_key(),
        title=description or f"Template: {slug}",
        body="\n".join(f"- {s}" for s in steps),
        name=slug,
        why=str(args.get("why") or "").strip(),
    )
    if outcome.filed:
        return (
            f"Filed a DRAFT template proposal for '{slug}' — nothing was written to the workflow "
            "library. Accept it in the Learning review queue to create the definition."
        )
    if outcome.decision.action == "consult":
        return (
            f"'{slug}' scored {outcome.decision.score.total:.2f}, in the inconclusive middle band, "
            "so nothing was filed. Sharpen the steps (clearer step-to-step dependencies, more "
            "{{placeholders}}) and call again."
        )
    return (
        f"Declined '{slug}' ({outcome.decision.skip_reason}): {outcome.decision.reason}. "
        "Recorded for threshold tuning; nothing was filed."
    )


def _workflow_names() -> set[str]:
    """The names of the workflows this instance has, lowercased; none when they cannot be read.

    The gateway's registry holds them. The tool server an agent CLI runs holds none, so there the
    gateway's own list answers (``GET /api/workflows``): read here, every name would be missing.
    """
    if serves_an_agent_cli():
        listed = _get("/api/workflows").get("defs")
    else:
        from personalclaw.workflows import service

        try:
            listed = _run_coro(service.list_defs()).get("defs")
        except Exception:  # noqa: BLE001 - an unreadable library names nothing
            logger.debug("the workflow definitions could not be listed", exc_info=True)
            listed = None
    return {str(d.get("name") or "").strip().lower() for d in listed or [] if isinstance(d, dict)}


def _run_coro(coro: Any) -> Any:
    """Run a coroutine from this sync tool boundary, whether or not a loop is already running."""
    import asyncio

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    from personalclaw import memory_writes

    with memory_writes.ScopeCarryingExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _project_context_review(args: dict[str, Any]) -> str:
    """Route reviewer-identified items into typed proposals. Writes NOTHING.

    Delegates to `learning.project_context_review`, which files each item through the shared
    human-gated queue — deduping and suppressing anything a prior decision settled. Reports how
    many reached the queue so the agent can tell the user what to review, never what was applied.
    """
    from personalclaw.learning.project_context_review import ReviewCandidate, project_context_review

    raw_items = args.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return tool_failure("at least one item is required.")
    project_id = _resolve_review_project_id(str(args.get("project_id") or ""))
    if not project_id:
        return tool_failure(
            "no project to review. This session is not bound to a project — "
            "pass project_id explicitly."
        )
    candidates = [
        ReviewCandidate(
            kind=str((it or {}).get("kind") or ""),
            body=str((it or {}).get("body") or ""),
            rationale=str((it or {}).get("rationale") or ""),
            name=str((it or {}).get("name") or ""),
        )
        for it in raw_items
        if isinstance(it, dict)
    ]
    session_key = _resolve_session_key()
    filed = project_context_review(
        candidates,
        project_id=project_id,
        transcript=_review_transcript(session_key),
        session_key=session_key,
    )
    if not filed:
        return (
            "No proposals filed. Each item was empty, missing its rationale, or already decided "
            "in a prior review (a declined change is not re-proposed)."
        )
    lines = [f"- [{p.kind}] {p.title}" for p in filed]
    return (
        f"Filed {len(filed)} project-context proposal(s) for review — nothing is written until "
        "you accept them in the review queue:\n" + "\n".join(lines)
    )


#: How each typed refusal reads back to the agent. Every `Refusal` member is mapped, because the
#: model that named a bad candidate is the one that can fix it — a bare "declined" teaches it
#: nothing, which is the same reason `template_save_from_session` reports its skip_reason.
_PROMOTE_REFUSALS = {
    "needs_name": "name is required (the proposed skill name).",
    "needs_description": "description is required (one line on when the skill applies).",
    "needs_procedure": "procedure is required (the steps, as markdown).",
    "needs_rationale": "rationale is required — it is what the user reads before deciding.",
    "unusable_name": (
        "that name cannot become a skill name. Use a short phrase of letters, digits and spaces."
    ),
    "procedure_too_long": "the procedure is too long for a skill. Condense it to the steps.",
    "run_not_found": "no such run. Check the run_id, or omit it to promote this conversation.",
    "run_not_successful": (
        "that run did not finish successfully. Only a completed run is worth promoting."
    ),
    "already_decided": (
        "the user already decided on this exact skill, so it was not re-proposed. "
        "Nothing was filed and nothing is wrong."
    ),
    "queue_refused": "the review queue could not accept it. Nothing was filed.",
}


def _skill_promote(args: dict[str, Any]) -> str:
    """Promote a completed run or conversation into a skill PROPOSAL. Writes NO skill.

    Delegates to `learning.skill_promotion`, which verifies a named run actually completed and files
    through the shared human-gated queue. Reports what reached the QUEUE — never what was installed
    — so the agent tells the user what to review, and cannot claim a skill now exists.
    """
    from personalclaw.learning import skill_promotion

    session_key = _resolve_session_key()
    run_id = str(args.get("run_id") or "").strip()
    result = skill_promotion.promote(
        name=str(args.get("name") or ""),
        description=str(args.get("description") or ""),
        procedure=str(args.get("procedure") or ""),
        rationale=str(args.get("rationale") or ""),
        run_id=run_id,
        session_key=session_key,
        # A run carries its own evidence in the ledger; a conversation promotion is grounded in
        # the turns that produced it.
        transcript=None if run_id else _review_transcript(session_key),
    )
    if result.proposal is None:
        detail = _PROMOTE_REFUSALS.get(result.refusal, "it was declined.")
        return f"Nothing filed: {detail}"
    return (
        f"Filed a skill proposal — '{result.proposal.title}' — nothing was written to the skill "
        "library. The skill is created only when the user accepts it in the Learning review queue."
    )


def _dashboard_tile_propose(args: dict[str, Any]) -> str:
    """Pin a saved artifact as an ``added_by:agent`` tile — a PROPOSAL, never a write.

    Propose-don't-pin: an agent addition writes an
    ``added_by:"agent"`` overlay row that renders with an accept/dismiss chip. The
    user decides; the agent never silently rearranges the home. Bounded by the
    ``ambient.max_tiles`` cap in the store.
    """
    from personalclaw.dashboard import views_store
    from personalclaw.validation import DASHBOARD_TILE_PROPOSE_SCHEMA, validate_tool_args

    args = validate_tool_args(args, DASHBOARD_TILE_PROPOSE_SCHEMA)
    slug = str(args.get("slug") or "").strip()
    if not slug:
        return tool_failure("slug is required (the saved artifact to pin).")
    view_id = str(args.get("view_id") or "").strip() or views_store.PRESET_OVERVIEW_ID
    size = str(args.get("size") or "m")
    ref = slug if slug.startswith("artifact:") else f"artifact:{slug}"
    try:
        views_store.add_tile(view_id, ref, size=size, added_by="agent")
    except views_store.ViewNotFoundError:
        return tool_failure(f"no view '{view_id}' to propose onto.")
    except ValueError as exc:
        return tool_failure(f"{exc}")
    where = (
        "the Overview home" if view_id == views_store.PRESET_OVERVIEW_ID else f"view '{view_id}'"
    )
    return (
        f"Proposed tile 'artifact:{slug}' on {where} — it renders with an accept/dismiss chip, "
        "so nothing changes on the user's home until they accept it."
    )


# Category modules whose tools the ``mcp-core`` MCP server aggregates. The native
# in-process surface registers one provider PER category (Settings → Providers shows
# the groups); the single MCP server an ACP CLI (claude-code/codex) spawns must still
# expose the FULL set — so the server entry composes every category's tool surface.
# Each entry is an importable module exposing ``_list_tools`` / ``_call_tool``.
_AGGREGATED_CATEGORY_MODULES = (
    "personalclaw.mcp_artifacts",
    "personalclaw.mcp_prompts",
    "personalclaw.mcp_memory",
    "personalclaw.mcp_subagents",
    "personalclaw.mcp_workflows",
    "personalclaw.mcp_automation",
    # Desktop computer use. The category module is the THIN SHIM: it declares the
    # seven tools and forwards each call to the gateway's in-gateway dispatch. It is aggregated
    # here rather than served by a second `personalclaw mcp-computer` stdio server because this
    # process is already that shim — one composition root, one identity
    # resolver, and a process that never imports a driver.
    "personalclaw.computer_use.tools",
)


def _aggregated_list_tools() -> list[dict[str, Any]]:
    """Core tools + every aggregated category's tools (the ACP MCP-server surface), each offered
    with what its validator enforces (`validation.offered_schema`), as the native loop offers it."""
    import importlib

    from personalclaw.validation import offered_schema, tool_field_schema

    tools = [*_list_tools(), *_gateway_read_tools()]
    for mod_path in _AGGREGATED_CATEGORY_MODULES:
        tools.extend(importlib.import_module(mod_path)._list_tools())
    return [
        (
            {
                **tool,
                "inputSchema": offered_schema(tool["inputSchema"], tool_field_schema(tool["name"])),
            }
            if "inputSchema" in tool
            else tool
        )
        for tool in tools
    ]


def own_tool_names() -> list[str]:
    """The name of every tool PersonalClaw's own ``mcp-core`` surface serves an agent CLI: the
    tools an agent's tool list can hold there (``agents.tool_list``, ``mcp_shared``)."""
    return [str(tool.get("name") or "") for tool in _aggregated_list_tools()]


def own_tool(name: str) -> dict[str, Any] | None:
    """The tool dict PersonalClaw's own ``mcp-core`` surface serves as *name*, or ``None``.

    Where a seam that holds only a tool's NAME reads what the tool declares
    (``annotations``/``_meta``): the in-process handler every one of these tools funnels
    through (``mcp_shared.leaf_tool_denial``). An exact lookup, never a match.
    """
    for tool in _aggregated_list_tools():
        if tool.get("name") == name:
            return tool
    return None


def _aggregated_call_tool(name: str, raw_args: dict[str, Any]) -> str:
    """Route a tool call to the owning category module, else core's own dispatch."""
    import importlib

    for mod_path in _AGGREGATED_CATEGORY_MODULES:
        mod = importlib.import_module(mod_path)
        if any(t["name"] == name for t in mod._list_tools()):
            return mod._call_tool(name, raw_args)
    return _call_tool(name, raw_args)


#: The mode the gateway answered for each session this process has served
#: (:func:`_call_as_its_session`). A session's mode is fixed when it is created, so the answer
#: kept here is the one a call runs under when the gateway cannot be asked again; an answer that
#: could not be had is not kept.
_SESSION_MODES: dict[str, str] = {}

#: What a call this process cannot name the chat of is answered (:func:`_call_as_its_session`).
UNNAMED_CALL = (
    "This call was not made: PersonalClaw's tool server could not tell which chat it is for, and "
    "it makes no call for a chat it cannot name, since the call would run as no one's work."
)
#: What a call made for a turn that was stopped is answered (:func:`_call_as_its_session`), and
#: what a ``wait`` under way when it was stopped answers.
STOPPED_CALL = (
    "This call was not made: the user stopped this turn, and PersonalClaw runs nothing more for "
    "a turn that was stopped. Do not make it again."
)
STOPPED_WAIT = (
    "Stopped waiting: the user stopped this turn, and PersonalClaw runs nothing more for it."
)
#: What a ``wait`` answers ahead of how the chat's helpers ended, when its check-in hands it that.
ENDED_WAIT = "Stopped waiting: work this chat started has ended."


def _turn_reach(key: str) -> tuple[str, bool]:
    """What the gateway answers for the chat *key* now (``GET /api/chat/sessions/model-reach``):
    the memory mode its calls run under, and whether its turn was stopped. A gateway that does not
    answer leaves the mode it answered before (:data:`_SESSION_MODES`), else one that keeps
    nothing, and no stop it never reported."""
    from personalclaw import memory_writes

    reply = _get("/api/chat/sessions/model-reach")
    if reply.get("error"):
        return _SESSION_MODES.get(key, memory_writes.UNREADABLE), False
    answered = reply.get("memory_mode")
    if isinstance(answered, str) and answered:
        _SESSION_MODES[key] = answered
    mode = _SESSION_MODES.get(key, memory_writes.UNREADABLE)
    return mode, reply.get("turn_stopped") is True


def _call_as_its_session(name: str, raw_args: dict[str, Any]) -> str:
    """Run one call of this server's tools as the chat it serves: the ``mcp-core`` dispatch.

    An agent CLI's tools run in this process, outside the gateway, where the session scope a
    chat's turn holds (:mod:`personalclaw.memory_writes`) is empty, so an Incognito chat's request
    for an image reached the image model from here. Each call made for a session therefore asks the
    gateway what that session is (``GET /api/chat/sessions/model-reach``, the answer the gateway's
    own stores give it) and runs as deriving from it when it keeps nothing: no model but its own
    reads the call's work, and the stores refuse its writes, as in the gateway. A session the
    gateway cannot answer for is taken to keep nothing.

    A call made for a turn the user stopped is not made (:data:`STOPPED_CALL`): the CLI decides
    for itself whether it heeds a stop, and one that goes on calling PersonalClaw's tools after it
    ran each of them before this asked. The answer is the gateway's, asked at each call, since the
    stop can come between two calls of one turn.

    A call this process cannot name the chat of is made nowhere (:data:`UNNAMED_CALL`), as the
    gateway refuses it too (``internal_call_names_no_work``). The chat is named to this process
    when its agent CLI is started for it, and a warm-pool process started before its chat is tied
    to the chat that claims it (``session_pid.tie_to_session``), so only a tie that cannot be read
    leaves a call unnamed, and guessing the chat is the one thing worse than not answering.

    The call runs with that session bound (:func:`set_current_session_key`), as a call the
    built-in agent makes does, so what the call reaches on the network is held to the session's
    egress tier here too (``net.policy.egress_policy_for_run``).
    """
    from personalclaw import memory_writes
    from personalclaw.sel import sel

    key = _resolve_session_key()
    if not key:
        return tool_failure(UNNAMED_CALL, code="internal_call_names_no_work")
    mode, stopped = _turn_reach(key)
    if stopped:
        sel().log_tool_invocation(
            session_key=key,
            source="mcp",
            tool_name=name,
            tool_kind="personalclaw-core",
            tool_input=raw_args,
            outcome="cancelled",
            downstream_service="personalclaw-core",
            error="the turn was stopped",
        )
        return tool_failure(STOPPED_CALL, code="turn_stopped")
    token = set_current_session_key(key)
    try:
        if mode == memory_writes.PERSISTENT:
            return _aggregated_call_tool(name, raw_args)
        with memory_writes.derived_from(key, memory_mode=mode):
            return _aggregated_call_tool(name, raw_args)
    finally:
        reset_current_session_key(token)


def make_its_folders() -> None:
    """Make the folders at the top of the home this server's tools write in, when one is missing,
    before an agent CLI that starts this server is launched (``acp.transport.AcpProcess.spawn``).

    The server runs in the CLI's sandbox, and on Linux nothing can be added at the top of the home
    from inside it, so a folder made after the CLI started is one its tools cannot write for as long
    as the CLI runs. These hold what the tools this server makes itself write: the skills folder (a
    session's drafts and the library; a gateway's start seeds the shipped skills into it), the
    locks folder (the library's lock, which every skill read takes), the artifacts folder (what
    the artifact and document tools save; a gateway's start lists it for the search index), the
    workflows folder (the template tools' records, beside the run store the refiner reads; a
    gateway's start reads that store) and the security log's spool (the rows this server reports
    that its gateway did not answer for, ``sel.spool_row``). Nothing else makes any of them before
    its first write, and
    a start that skips that step makes none. A tool whose store is a file at the top of the home is
    made by the gateway instead (``gateway_makes``). A folder that cannot be made is logged and the
    CLI still starts: only the tools that write in it fail, and they say so. An existing folder is
    left as it is.
    """
    from personalclaw.artifacts.native import artifacts_root
    from personalclaw.atomic_write import PRIVATE_DIR_MODE, ensure_home_for
    from personalclaw.concurrency import LOCKS_DIR_NAME
    from personalclaw.owner_only import AUDIT_SPOOL
    from personalclaw.skills.loader import skills_dir
    from personalclaw.workflows.store import workflows_dir

    locks = config_dir() / LOCKS_DIR_NAME
    spool = config_dir() / AUDIT_SPOOL
    for folder in (skills_dir(), locks, artifacts_root(), workflows_dir(), spool):
        try:
            ensure_home_for(folder)
            folder.mkdir(mode=PRIVATE_DIR_MODE, exist_ok=True)
        except OSError as exc:
            logger.warning(
                "could not make the home's %s folder for an agent CLI's tools (%s)",
                folder.name,
                exc.strerror or type(exc).__name__,
            )


#: Where this server hands its gateway a security-log row it holds no key to sign (``sel_intake``).
SECURITY_ROW_ROUTE = "/api/security-log/reported"
#: How long a row waits for the gateway to take it before it goes to the spool: a gateway that is
#: there answers at once, and one that stopped answering must not hold the call it records.
SECURITY_ROW_TIMEOUT_SECS = 5.0
#: What this server says it is, in each row it reports.
REPORTED_BY = "mcp-core"


def _report_row(row: dict[str, Any]) -> bool:
    """Hand one security-log row to the gateway, through the door this server makes every call to
    it by (:func:`_post`): whether the gateway took it. A server that names no chat (an agent CLI
    kept warm before it is given one) makes no call, since the gateway refuses every internal call
    that names no work: the row goes to the spool, which the gateway takes in at the next row
    reported to it or at its next start."""
    if not _resolve_session_key():
        return False
    body = {"row": row, "process": REPORTED_BY, "pid": os.getpid()}
    reply = _post(SECURITY_ROW_ROUTE, body, timeout=SECURITY_ROW_TIMEOUT_SECS)
    return reply.get("ok") is True


def run_mcp_core_server() -> None:
    """Run MCP stdio server for core agent tools — the single endpoint an ACP CLI
    consumes, aggregating every native tool category into one surface. Each call runs as the chat
    it serves (:func:`_call_as_its_session`), and what only the gateway holds is reached through
    it (:func:`serves_an_agent_cli`). It runs in the CLI's sandbox, which keeps the security log's
    key from it and its log unchangeable by it, so it signs no row: each is handed to the gateway
    to sign (:func:`_report_row`), or left in the spool when the gateway does not answer
    (``sel.report_rows_to_the_gateway``)."""
    from personalclaw.mcp_shared import run_mcp_stdio_loop
    from personalclaw.sel import report_rows_to_the_gateway

    global _SERVES_AN_AGENT_CLI
    _SERVES_AN_AGENT_CLI = True
    report_rows_to_the_gateway(_report_row, process=REPORTED_BY)
    run_mcp_stdio_loop("personalclaw-core", "1.0.0", _aggregated_list_tools, _call_as_its_session)
