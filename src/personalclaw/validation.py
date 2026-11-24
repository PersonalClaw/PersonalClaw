"""Centralized input/output validation for MCP tools and API endpoints.

All tool inputs from untrusted sources (LLM, end user, other MCP tools)
are validated here before execution.  Responses are sanitized and
truncated before returning to callers.

Provides:
- Schema validation with type enforcement
- Length and size limits
- Unicode normalization and hidden character stripping
- Allow-list approach for enums and key patterns
- Semantic/business logic checks (positive numbers, valid timestamps, etc.)
- Response truncation to prevent resource exhaustion
"""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from personalclaw.errors import AgentError
from personalclaw.safety_flags import yes_or_no

# ── Constants ──

# Max lengths for string inputs
MAX_TOOL_NAME_LEN = 256
MAX_SHORT_STRING = 500  # names, IDs, categories
MAX_MEDIUM_STRING = 5_000  # messages, rules
MAX_LONG_STRING = 50_000  # task specs, inline content
MAX_RESPONSE_LEN = 100_000  # truncate tool responses

# The scopes a lesson can be saved under: every workspace, or the one working directory it
# names. The lessons endpoint resolves the pair (``memory_service.resolve_lesson_scope``); this
# is the shape an agent's call must have to get there.
ALLOWED_LESSON_SCOPES = frozenset({"global", "workspace"})

# Allowed cron schedule kinds
ALLOWED_SCHEDULE_KINDS = frozenset({"every", "cron", "at"})

# Allowed hook events — must match HOOK_EVENTS in backend/hooks.py.
# All events are accepted at the API layer so the UI dropdown matches reality.
# Some events have firing sites in backend/dashboard/chat_runner.py
# (SessionStart, AgentSpawn, UserPromptSubmit, PreToolUse, PostToolUse, Stop, Error);
# the rest are reserved for future firing sites and currently never trigger
# but are valid to register.
ALLOWED_HOOK_EVENTS = frozenset(
    {
        "AgentSpawn",
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PreResponse",
        "PostResponse",
        "MemoryWrite",
        "ContextCompact",
        "SubagentSpawn",
        "TaskComplete",
        "ApprovalRequest",
        "Error",
        "SessionEnd",
        "Stop",
    }
)

# Valid agent name pattern (alphanumeric, hyphens, underscores)
_AGENT_NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}[a-zA-Z0-9]$|^[a-zA-Z0-9]$")

# A chat, channel or user id a message is addressed to, in the shape every platform's shares: no
# space or control character, and no longer than any platform's. What it looks like on one platform,
# and which platform it is, the channels answer (`channel_delivery.channel_of_id`): a Slack-shaped
# pattern here refused every other channel's ids.
CHAT_TARGET_ID_RE = re.compile(r"^[^\s\x00-\x1f\x7f-\x9f]{1,256}$")

# Channel-thread message timestamp: digits.digits (the abstract thread
# addressing format used across channel tool schemas)
_MESSAGE_TS_RE = re.compile(r"^\d+\.\d+$")

# Hidden Unicode categories to strip (control chars, format chars, etc.)
# Keeps: letters, numbers, punctuation, symbols, separators (space/newline)
_HIDDEN_CATEGORIES = frozenset(
    {
        "Cc",  # control (except \n \r \t)
        "Cf",  # format (zero-width, BOM, directional overrides)
        "Co",  # private use
        "Cs",  # surrogate
    }
)

# Specific chars to always allow even if in a hidden category
_ALLOWED_CONTROL = frozenset({"\n", "\r", "\t"})


# ── Exceptions ──


class ValidationError(Exception):
    """Raised when input validation fails.

    Optionally carries an :class:`~personalclaw.errors.AgentError`
    so a tool-arg rejection reaches the model as WHAT/WHY/FIX + did-you-mean
    ``suggestions`` (the allowed set) instead of an opaque one-liner. When present,
    the string form of the exception IS the envelope's ``render()`` — one message,
    no divergence. Absent → the plain ``field: message`` string as before.
    """

    def __init__(self, field: str, message: str, agent_error: "AgentError | None" = None) -> None:
        self.field = field
        self.message = message
        self.agent_error = agent_error
        super().__init__(agent_error.render() if agent_error is not None else f"{field}: {message}")


# ── Field Validators ──

#: The builtin, aliased at module scope. `FieldSpec` has a FIELD named `type`, which shadows the
#: builtin for every annotation later in the class body — so `item_type: type | ...` reads as "the
#: field named type", which is not a valid type. The alias is the annotation-safe spelling.
_Type = type

#: What a list field's items may be: one class, or a tuple of them for a field accepting more than
#: one item shape (`tasks` takes a plain string OR a leaf-contract object).
ItemType = _Type | tuple[_Type, ...]


@dataclass
class FieldSpec:
    """Declarative field specification for validation."""

    name: str
    type: ItemType  # expected Python type(s)
    required: bool = False
    max_len: int = 0  # 0 = no limit
    min_val: float | None = None  # for numeric fields
    max_val: float | None = None
    allowed: frozenset[str] | None = None  # enum allow-list
    # The AgentError code for an out-of-``allowed`` value.
    # Defaults to the generic tool-arg code; a field whose enum has a dedicated
    # failure surface (the hook-provider allow-list) overrides it so an agent can
    # branch on the specific code, not the catch-all.
    enum_error_code: str = "ERR_TOOL_ARG_INVALID"
    pattern: re.Pattern[str] | None = None  # regex pattern
    default: Any = None
    # For list fields: the type(s) each element may be. A tuple accepts more than one item shape.
    item_type: ItemType | None = None
    item_max_len: int = 0  # for list fields: max length of each string element
    item_pattern: re.Pattern[str] | None = None  # for list fields: regex for each string element
    max_items: int = 0  # for list fields: max number of items (0 = no limit)


@dataclass
class ToolSchema:
    """Schema for a tool's input arguments."""

    tool_name: str
    fields: list[FieldSpec] = field(default_factory=list)


def decode_json_text(value: Any) -> Any:
    """A tool argument declared as JSON TEXT, decoded to the value it carries.

    The portable tool-schema profile (:mod:`personalclaw.tool_providers.portable_schema`) has no
    form for a free-form object, a map, or an untyped value — a strict provider rejects the whole
    request over one — so such a parameter is declared a ``string`` of JSON text, and a model sends
    text. A caller that is not a model (the Tools page's invoke route, a workflow node, a test) may
    still pass the structured value itself, which passes through untouched. Text that does not
    parse is returned as-is, so the caller's own type check names what was wrong with it.
    """
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text.startswith("```"):
        # ```json\n{...}\n``` — the fence models add to JSON they were asked for as text.
        body = text.split("\n", 1)[1] if "\n" in text else ""
        text = body.rsplit("```", 1)[0].strip()
    if not text:
        return value
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return value


def _is_container_type(expected: ItemType) -> bool:
    kinds = expected if isinstance(expected, tuple) else (expected,)
    return bool(kinds) and all(k in (dict, list) for k in kinds)


def validate_field(value: Any, spec: FieldSpec) -> Any:
    """Validate and normalize a single field value. Returns cleaned value."""
    if value is None:
        if spec.required:
            raise ValidationError(spec.name, "required")
        return spec.default

    # Numeric coercion for int/float-typed fields. Models and ACP dialects emit
    # numbers inconsistently — a JSON number may deserialize to float ("seconds":
    # 300.0), or a model may quote it ("seconds": "300"). A strict isinstance(int)
    # check then rejects a perfectly valid value ("expected int, got float"), which
    # is what made the `wait` tool reject integer arguments. Coerce a value that
    # cleanly represents the target numeric type before the type check; leave
    # everything else to fail the check below.
    _wants_int = spec.type is int or (isinstance(spec.type, tuple) and spec.type == (int,))
    _wants_num = _wants_int or spec.type in (float, (int, float), (float, int))
    if _wants_num and not isinstance(value, bool):
        if isinstance(value, float) and _wants_int and value.is_integer():
            value = int(value)
        elif isinstance(value, str):
            _s = value.strip()
            try:
                if _wants_int:
                    value = int(_s, 10) if _s.lstrip("-").isdigit() else int(float(_s))
                else:
                    value = float(_s)
            except (ValueError, TypeError):
                pass  # fall through to the type check, which will raise cleanly

    # Container coercion, for the same reason: a free-form object or list has no portable schema,
    # so its tool declares it JSON text and a model sends a string (`decode_json_text`). Decode it
    # into the container this field wants; text that decodes to anything else falls through to
    # the type check, which names the real mismatch.
    if isinstance(value, str) and _is_container_type(spec.type):
        decoded = decode_json_text(value)
        if isinstance(decoded, spec.type):
            value = decoded

    # Type check
    if not isinstance(value, spec.type):
        raise ValidationError(
            spec.name,
            f"expected {spec.type.__name__ if isinstance(spec.type, type) else spec.type}, "
            f"got {type(value).__name__}",
        )

    # String validation
    if isinstance(value, str):
        value = sanitize_string(value)
        if not value and spec.required:
            raise ValidationError(spec.name, "required (empty after sanitization)")
        if spec.max_len and len(value) > spec.max_len:
            raise ValidationError(spec.name, f"exceeds max length {spec.max_len}")
        if spec.allowed and value not in spec.allowed:
            allowed = tuple(sorted(spec.allowed))
            # An out-of-set enum is the archetypal
            # burns-a-turn opaque failure (e.g. the ALLOWED_HOOK_PROVIDERS reject).
            # Hand the model the allowed set as did-you-mean suggestions so it
            # self-corrects on the next turn instead of guessing.
            raise ValidationError(
                spec.name,
                f"must be one of: {', '.join(allowed)}",
                AgentError(
                    code=spec.enum_error_code,
                    what=f"the {spec.name!r} argument value {value!r} is not allowed",
                    why=f"{spec.name!r} accepts only a fixed set of values",
                    fix=f"set {spec.name!r} to one of the allowed values",
                    suggestions=allowed,
                ),
            )
        if spec.pattern and value and not spec.pattern.match(value):
            raise ValidationError(spec.name, "invalid format")

    # Numeric validation
    if isinstance(value, (int, float)):
        if spec.min_val is not None and value < spec.min_val:
            raise ValidationError(spec.name, f"must be >= {spec.min_val}")
        if spec.max_val is not None and value > spec.max_val:
            raise ValidationError(spec.name, f"must be <= {spec.max_val}")

    # List item validation
    if isinstance(value, list):
        if spec.max_items and len(value) > spec.max_items:
            raise ValidationError(spec.name, f"exceeds max items {spec.max_items}")
        if spec.item_type:
            for i, item in enumerate(value):
                if not isinstance(item, spec.item_type):
                    wanted = (
                        spec.item_type if isinstance(spec.item_type, tuple) else (spec.item_type,)
                    )
                    names = " or ".join(t.__name__ for t in wanted)
                    raise ValidationError(
                        spec.name,
                        f"item[{i}]: expected {names}, got {type(item).__name__}",
                    )
                if isinstance(item, str):
                    item = sanitize_string(item)
                    value[i] = item
                    if spec.item_max_len and len(item) > spec.item_max_len:
                        raise ValidationError(
                            spec.name, f"item[{i}]: exceeds max length {spec.item_max_len}"
                        )
                    if spec.item_pattern and item and not spec.item_pattern.fullmatch(item):
                        raise ValidationError(spec.name, f"item[{i}]: invalid format")

    return value


def validate_tool_args(args: dict[str, Any], schema: ToolSchema) -> dict[str, Any]:
    """Validate all tool arguments against a schema. Returns cleaned args dict."""
    if not isinstance(args, dict):
        raise ValidationError("args", "must be a JSON object")

    cleaned: dict[str, Any] = {}
    known_fields = {s.name for s in schema.fields}

    # Reject unknown fields — naming the ones the tool takes. A model that called a tool from its
    # catalog line, without the schema, can correct the call from this alone; told only "unknown
    # field", it guessed another name, or another spelling of the same one, turn after turn.
    for key in args:
        if key not in known_fields:
            takes = ", ".join(s.name for s in schema.fields) or "no arguments"
            raise ValidationError(
                key, f"unknown field for tool '{schema.tool_name}' — it takes: {takes}"
            )

    for spec in schema.fields:
        # Only process fields that are explicitly in args OR are required
        if spec.name in args:
            raw = args[spec.name]
            cleaned[spec.name] = validate_field(raw, spec)
        elif spec.required:
            # Required field missing - validate_field will raise error
            cleaned[spec.name] = validate_field(None, spec)
        elif spec.default is not None:
            # Field not in args, but has a default - include it
            cleaned[spec.name] = spec.default

    return cleaned


# ── String Sanitization ──


def strip_hidden_unicode(text: str) -> str:
    """Remove hidden Unicode characters (zero-width, directional overrides, etc.).

    Preserves normal whitespace (\\n, \\r, \\t) and all visible characters.
    """
    return "".join(
        ch
        for ch in text
        if ch in _ALLOWED_CONTROL or unicodedata.category(ch) not in _HIDDEN_CATEGORIES
    )


def normalize_unicode(text: str) -> str:
    """NFC-normalize Unicode text to canonical form."""
    return unicodedata.normalize("NFC", text)


def sanitize_string(text: str) -> str:
    """Full sanitization pipeline: normalize → strip hidden chars → strip edges."""
    text = normalize_unicode(text)
    text = strip_hidden_unicode(text)
    return text.strip()


# ── Response Sanitization ──


def validate_tool_name(tool_name: str, tool_kind: str = "") -> str:
    """A tool call's display name, sanitized for hook matching. Raises ``ValueError`` for an empty
    name, and for one past :data:`MAX_TOOL_NAME_LEN` unless it is a shell call's (``execute``),
    whose title is its command."""
    sanitized = sanitize_string(tool_name)
    if not sanitized:
        raise ValueError("Tool name cannot be empty")
    if tool_kind != "execute" and len(sanitized) > MAX_TOOL_NAME_LEN:
        raise ValueError(f"Tool name exceeds max length {MAX_TOOL_NAME_LEN}")
    return sanitized


def sanitize_response(text: str, max_len: int = MAX_RESPONSE_LEN) -> str:
    """Sanitize and truncate a tool response before returning to caller."""
    text = sanitize_string(text)
    if len(text) > max_len:
        text = text[:max_len] + "\n…[response truncated]"
    return text


# ── JSON-RPC Envelope Validation ──


def validate_jsonrpc_request(req: dict[str, Any]) -> tuple[str, Any, dict[str, Any]]:
    """Validate a JSON-RPC 2.0 request envelope.

    Returns (method, id, params). Raises ValidationError on invalid structure.
    """
    if not isinstance(req, dict):
        raise ValidationError("request", "must be a JSON object")
    if req.get("jsonrpc") not in ("2.0", None):
        raise ValidationError("jsonrpc", "must be '2.0'")

    method = req.get("method")
    if method is not None and not isinstance(method, str):
        raise ValidationError("method", "must be a string")

    req_id = req.get("id")
    params = req.get("params", {})
    if not isinstance(params, dict):
        params = {}

    return method or "", req_id, params


# ── Tool Schemas (MCP Core) ──

SPAWN_RUN_SCHEMA = ToolSchema(
    tool_name="subagent_run",
    fields=[
        FieldSpec("task", str, max_len=MAX_MEDIUM_STRING),
        # A batch item is a plain string OR a leaf-contract object (task + objective +
        # output_format + boundary, which `batch_compile.contract_lint` requires of an N>=2
        # batch). Both shapes are accepted here because the compiler — not the schema — owns
        # which declarations a batch needs, and reads each one by its type
        # (`batch_compile.leaf_from_item`); rejecting objects here would make the contract
        # unexpressible through the tool that needs it.
        FieldSpec(
            "tasks",
            list,
            item_type=(str, dict),
            item_max_len=MAX_MEDIUM_STRING,
        ),
        FieldSpec("agent", str, max_len=MAX_SHORT_STRING, pattern=_AGENT_NAME_RE),
        FieldSpec(
            "agents",
            list,
            item_type=str,
            item_max_len=MAX_SHORT_STRING,
            item_pattern=_AGENT_NAME_RE,
        ),
        # 0 = "not set" → falls through to config default via `0 or config_value`
        FieldSpec("max_turns", int, min_val=0, max_val=200),
        # Optional working directory for the subagent subprocess. Must be
        # absolute, exist, and be under subagent_cwd_allowed_roots. Validated
        # in SubagentManager.spawn.
        FieldSpec("cwd", str, max_len=MAX_MEDIUM_STRING),
    ],
)

LEARN_ADD_SCHEMA = ToolSchema(
    tool_name="memory_remember",
    fields=[
        FieldSpec("rule", str, required=True, max_len=MAX_SHORT_STRING),
        FieldSpec("negative", str, max_len=MAX_SHORT_STRING),
        FieldSpec("scope", str, allowed=ALLOWED_LESSON_SCOPES),
        FieldSpec("workspace", str, max_len=MAX_MEDIUM_STRING),
    ],
)

LEARN_REMOVE_SCHEMA = ToolSchema(
    tool_name="memory_forget",
    fields=[
        FieldSpec("query", str, required=True, max_len=MAX_SHORT_STRING),
    ],
)

MEMORY_RECALL_SCHEMA = ToolSchema(
    tool_name="memory_recall",
    fields=[
        FieldSpec("query", str, required=True, max_len=MAX_SHORT_STRING),
        FieldSpec("deep", bool),
    ],
)

CHAT_SEARCH_SCHEMA = ToolSchema(
    tool_name="chat_search",
    fields=[
        FieldSpec("query", str, required=True, max_len=MAX_SHORT_STRING),
        # The route's own bound (`chat_recall.MAX_CHATS`), offered so a call asks within it.
        FieldSpec("limit", int, min_val=1, max_val=10),
    ],
)

TRIAGE_RULES_LIST_SCHEMA = ToolSchema(tool_name="triage_rules_list")

TRIAGE_RULES_SCHEMA = ToolSchema(
    tool_name="triage_rules",
    fields=[
        FieldSpec("action", str, required=True, allowed=frozenset({"add", "revoke"})),
        FieldSpec("pattern", str, max_len=MAX_SHORT_STRING),
        # `suppressed` is deliberately NOT accepted: a cooldown is something the
        # digest derives from declines, not a verdict a caller may assert. `approve` is
        # accepted but not advertised: the tool refuses it in words (only the owner teaches
        # an approve rule), where an unknown-value error would not say why.
        FieldSpec("verdict", str, allowed=frozenset({"approve", "deny"})),
        FieldSpec("id", str, max_len=MAX_SHORT_STRING),
        FieldSpec("scope", str, allowed=frozenset({"global", "workspace"}), default="global"),
        FieldSpec("expires_at", str, max_len=MAX_SHORT_STRING),
    ],
)

SPAWN_STATUS_SCHEMA = ToolSchema(
    tool_name="subagent_status",
    fields=[
        FieldSpec("agent_id", str, required=True, max_len=64),
    ],
)

SPAWN_LIST_SCHEMA = ToolSchema(tool_name="subagent_list")

FILE_SEND_SCHEMA = ToolSchema(
    tool_name="notify_attachment",
    fields=[
        FieldSpec("path", str, required=True, max_len=MAX_SHORT_STRING),
        FieldSpec("description", str, max_len=MAX_SHORT_STRING),
    ],
)

AUTONUDGE_STOP_SCHEMA = ToolSchema(
    tool_name="loop_nudge_stop",
    fields=[
        FieldSpec("reason", str, max_len=MAX_SHORT_STRING),
    ],
)

#: The nudge decisions a caller may report. `observe` is the default and the only one that counts an
#: occurrence; the other two are answers to an offer already made.
_SUGGEST_TEMPLATE_DECISIONS = frozenset({"observe", "accepted", "declined"})

SUGGEST_TEMPLATE_SCHEMA = ToolSchema(
    tool_name="suggest_template",
    fields=[
        # The shape is the STORE KEY, so its length is capped short: an unbounded key would let one
        # verbose call bloat the nudge file, and a shape long enough to be unique per phrasing never
        # accumulates a recurrence count anyway.
        FieldSpec("shape", str, required=True, max_len=MAX_SHORT_STRING),
        FieldSpec("decision", str, max_len=16, allowed=_SUGGEST_TEMPLATE_DECISIONS),
    ],
)

# ── Tool Schemas (MCP Artifacts) ──

# Derive from the artifact model's own ALLOWED_KINDS so the tool validator can never
# drift from what the store actually accepts (artifacts.models is stdlib-only — no cycle).
from personalclaw.artifacts.models import ALLOWED_KINDS as _ALLOWED_KINDS  # noqa: E402

_ARTIFACT_KINDS = frozenset(_ALLOWED_KINDS)

#: Room for a base (``v<version>-<16 hex>``) with the quotes or spaces a model may add around it;
#: a longer value is no base, and the tool says so in its own words.
MAX_ARTIFACT_BASE = 80

ARTIFACT_SAVE_SCHEMA = ToolSchema(
    tool_name="artifact_save",
    fields=[
        FieldSpec("name", str, required=True, max_len=200),
        # content OR content_file (the handler enforces one is present).
        FieldSpec("content", str, max_len=MAX_LONG_STRING),
        FieldSpec("kind", str, max_len=20, allowed=_ARTIFACT_KINDS),
        FieldSpec("slug", str, max_len=80),
        FieldSpec("description", str, max_len=2000),
        FieldSpec("tags", list, item_type=str, item_max_len=64, max_items=16),
        FieldSpec("content_file", str, max_len=MAX_SHORT_STRING),
        # Bound mirrors the store's own clamp (artifacts.models.MAX_NAME_LEN), same as
        # ``name`` above: the schema refuses what the store would silently truncate.
        FieldSpec("collection", str, max_len=200),
        FieldSpec("force", bool),
        # The base of the version read (`artifacts.bases`): `v<version>-<16 hex>`, so short.
        FieldSpec("base", str, max_len=MAX_ARTIFACT_BASE),
    ],
)

ARTIFACT_GET_SCHEMA = ToolSchema(
    tool_name="artifact_get",
    fields=[
        FieldSpec("slug", str, required=True, max_len=80),
        FieldSpec("version", int, min_val=1),
        FieldSpec("offset", int, min_val=0),
        FieldSpec("base", str, max_len=MAX_ARTIFACT_BASE),
    ],
)

ARTIFACT_UPDATE_SCHEMA = ToolSchema(
    tool_name="artifact_update",
    fields=[
        FieldSpec("slug", str, required=True, max_len=80),
        FieldSpec("content", str, max_len=MAX_LONG_STRING),
        FieldSpec("description", str, max_len=2000),
        FieldSpec("tags", list, item_type=str, item_max_len=64, max_items=16),
        FieldSpec("content_file", str, max_len=MAX_SHORT_STRING),
        FieldSpec("collection", str, max_len=200),
        FieldSpec("base", str, max_len=MAX_ARTIFACT_BASE),
    ],
)

ARTIFACT_LIST_SCHEMA = ToolSchema(
    tool_name="artifact_list",
    fields=[
        FieldSpec("tag", str, max_len=64),
        FieldSpec("kind", str, max_len=20, allowed=_ARTIFACT_KINDS),
        FieldSpec("q", str, max_len=MAX_SHORT_STRING),
        FieldSpec("collection", str, max_len=200),
    ],
)

# ── Image generation (image_generate tool over the image_gen capability) ──
IMAGE_GENERATE_SCHEMA = ToolSchema(
    tool_name="image_generate",
    fields=[
        FieldSpec("prompt", str, required=True, max_len=MAX_SHORT_STRING),
        FieldSpec("size", str, max_len=32),  # "1024x1024" / "auto" — provider validates
        FieldSpec("name", str, max_len=200),  # artifact display name (else derived from prompt)
        # The existing kind:image artifact this image becomes the next version of.
        FieldSpec("slug", str, max_len=80),
        # With slug: the model is sent that image to change, rather than making a new one.
        FieldSpec("edit", bool),
    ],
)

# ── visualize (the agency-free data→genui primitive) ──
# `data` is any JSON shape (object/array/scalar/text), so the type tuple is
# deliberately wide; the visualize primitive coerces it to text for the prompt.
VISUALIZE_SCHEMA = ToolSchema(
    tool_name="visualize",
    fields=[
        FieldSpec("data", (dict, list, str, int, float, bool), required=True),
        FieldSpec("hint", str, max_len=MAX_MEDIUM_STRING),
        FieldSpec("title", str, max_len=200),
    ],
)

PROMPT_RENDER_SCHEMA = ToolSchema(
    tool_name="prompt_render",
    fields=[
        FieldSpec("prompt_id", str, required=True, max_len=128),
        FieldSpec("vars", dict, default={}),  # variable name → value
    ],
)

# ── Project-context review ──
# `items` is checked as a list of objects here; each item's kind/body/rationale shape is validated
# in `project_context_review` where the typed sink lives (the same container-here, meaning-there
# split the workflow schemas use). Bounded so one review cannot flood the proposal queue.
PROJECT_CONTEXT_REVIEW_SCHEMA = ToolSchema(
    tool_name="project_context_review",
    fields=[
        FieldSpec("items", list, required=True, item_type=dict, max_items=20),
        FieldSpec("project_id", str, max_len=128),
    ],
)

# The agent-propose tile tool. `size` is the flow-layout hint
# (no coordinates); `view_id` targets a view (omit → the Overview home). Arg shapes
# only; the store enforces the tile cap + artifact-ref rule.
_TILE_SIZES = frozenset({"s", "m", "l", "full"})
DASHBOARD_TILE_PROPOSE_SCHEMA = ToolSchema(
    tool_name="dashboard_tile_propose",
    fields=[
        FieldSpec("slug", str, required=True, max_len=200),
        FieldSpec("size", str, max_len=8, allowed=_TILE_SIZES),
        FieldSpec("view_id", str, max_len=64),
    ],
)

# ── Workflows (the 19-tool chat surface) ──────────
#
# Argument-shape validation only. The SPEC's own validity (acyclicity, resolvable
# bindings, branch coverage) is `workflows.validator`'s job and returns an issue
# LIST the author can act on — collapsing that into one arg-validation error would
# throw away the actionable half. So `root`/`ops` are checked as containers here and
# validated for real downstream.
_WF_RUN_ID_RE = re.compile(r"^[a-f0-9]{8}$")
_WF_DEF_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
#: An on-disk session id, which is a FILENAME COMPONENT (`sessions/<sid>.jsonl`). Word chars,
#: hyphens and dots only, and it may not start with a dot — no separator and no `..` can reach the
#: path join. Mirrors `history._safe_key`'s output alphabet, which is what writes those names.
_SESSION_ID_RE = re.compile(r"^[\w\-][\w\-.]{0,127}$")
_WF_MODES = frozenset({"blocking", "background"})

#: The spec `workflow_author` saves and `workflow_check` checks, bounded the same way.
_WORKFLOW_SPEC_FIELDS = [
    # Structural bounds only. Name VOCABULARY and root PRESENCE are the def
    # layer's rules, answered with its structured errors (WF_DEF_NAME_INVALID,
    # WF_DEF_ROOT_REQUIRED — pinned by test_workflows_tools.TestErrorContract);
    # duplicating them here would preempt those answers with this boundary's
    # generic ones (issue 592's enforcement wiring surfaced exactly that).
    FieldSpec("name", str, required=True, max_len=63),
    FieldSpec("root", dict),
    FieldSpec("description", str, max_len=2000),
    FieldSpec("inputs", dict, default={}),
    FieldSpec("tags", list, item_type=str, item_max_len=64, max_items=16),
]

WORKFLOW_AUTHOR_SCHEMA = ToolSchema(tool_name="workflow_author", fields=list(_WORKFLOW_SPEC_FIELDS))

WORKFLOW_CHECK_SCHEMA = ToolSchema(tool_name="workflow_check", fields=list(_WORKFLOW_SPEC_FIELDS))

WORKFLOW_PLAN_SCHEMA = ToolSchema(
    tool_name="workflow_plan",
    fields=[
        # NOT required: `source_session_id` alone is a complete request — the transcript's own
        # first user turn is the goal. The handler rejects the both-absent case with
        # WF_PLAN_GOAL_REQUIRED, which is where that rule belongs: a schema-level `required`
        # here would reject the mining-only call before the handler ever saw it.
        FieldSpec("goal", str, max_len=MAX_LONG_STRING),
        # No allowed= list: an unknown rigor FALLS BACK to "standard" in the planner
        # (pinned by TestPlan.test_an_unknown_rigor_falls_back_to_standard) — a closed
        # vocabulary here would reject what the handler deliberately accepts.
        FieldSpec("rigor", str, max_len=16),
        FieldSpec("template", str, max_len=63, pattern=_WF_DEF_NAME_RE),
        FieldSpec("project_id", str, max_len=MAX_SHORT_STRING),
        # A session id is a filename component. The pattern is the fence: an id reaching
        # `session_map.transcript_path` cannot traverse, and the resolver refuses again anyway —
        # a path-building parameter gets checked at both ends.
        FieldSpec("source_session_id", str, max_len=128, pattern=_SESSION_ID_RE),
    ],
)

WORKFLOW_LIST_DEFS_SCHEMA = ToolSchema(
    tool_name="workflow_list_defs",
    fields=[
        FieldSpec("tag", str, max_len=64),
        FieldSpec("source", str, max_len=16),
    ],
)

WORKFLOW_GET_DEF_SCHEMA = ToolSchema(
    tool_name="workflow_get_def",
    fields=[FieldSpec("name", str, required=True, max_len=63, pattern=_WF_DEF_NAME_RE)],
)

WORKFLOW_DELETE_DEF_SCHEMA = ToolSchema(
    tool_name="workflow_delete_def",
    fields=[FieldSpec("name", str, required=True, max_len=63, pattern=_WF_DEF_NAME_RE)],
)

WORKFLOW_START_SCHEMA = ToolSchema(
    tool_name="workflow_start",
    fields=[
        FieldSpec("name", str, required=True, max_len=63, pattern=_WF_DEF_NAME_RE),
        FieldSpec("inputs", dict, default={}),
        FieldSpec("mode", str, max_len=16, allowed=_WF_MODES),
        FieldSpec("project_id", str, max_len=MAX_SHORT_STRING),
        FieldSpec("idempotency_key", str, max_len=128),
    ],
)

WORKFLOW_STATUS_SCHEMA = ToolSchema(
    tool_name="workflow_status",
    fields=[FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE)],
)

WORKFLOW_OBSERVE_SCHEMA = ToolSchema(
    tool_name="workflow_observe",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        # Bounds mirror the service clamp. Validated here too so an out-of-range value is
        # a named argument error rather than a silently different window than requested.
        FieldSpec("duration_ms", int, min_val=100, max_val=30_000),
    ],
)

WORKFLOW_OUTPUT_SCHEMA = ToolSchema(
    tool_name="workflow_output",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        FieldSpec("node_id", str, required=True, max_len=128),
    ],
)

WORKFLOW_EDIT_SCHEMA = ToolSchema(
    tool_name="workflow_edit",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        FieldSpec("ops", list, required=True, item_type=dict, max_items=50),
        FieldSpec("expect_version", int, min_val=1),
        FieldSpec("confirm_cascade", bool, default=False),
    ],
)

WORKFLOW_EDIT_PREVIEW_SCHEMA = ToolSchema(
    tool_name="workflow_edit_preview",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        FieldSpec("ops", list, required=True, item_type=dict, max_items=50),
    ],
)

WORKFLOW_SKIP_SCHEMA = ToolSchema(
    tool_name="workflow_skip",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        FieldSpec("node_ids", list, required=True, item_type=str, item_max_len=128, max_items=50),
    ],
)

WORKFLOW_REWIND_SCHEMA = ToolSchema(
    tool_name="workflow_rewind",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        FieldSpec("node_id", str, required=True, max_len=128),
        FieldSpec("redo_effects", bool, default=False),
        FieldSpec("confirm_cascade", bool, default=False),
        FieldSpec("force", bool, default=False),
    ],
)

WORKFLOW_RUN_FROM_SCHEMA = ToolSchema(
    tool_name="workflow_run_from",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        FieldSpec("node_id", str, required=True, max_len=128),
        FieldSpec("confirm_cascade", bool, default=False),
    ],
)

WORKFLOW_FORK_SCHEMA = ToolSchema(
    tool_name="workflow_fork",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        FieldSpec("checkpoint_id", str, max_len=16),
        FieldSpec("note", str, max_len=2000),
    ],
)

WORKFLOW_START_DRAFT_SCHEMA = ToolSchema(
    tool_name="workflow_start_draft",
    fields=[FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE)],
)

WORKFLOW_PAUSE_SCHEMA = ToolSchema(
    tool_name="workflow_pause",
    fields=[FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE)],
)

WORKFLOW_CANCEL_SCHEMA = ToolSchema(
    tool_name="workflow_cancel",
    fields=[FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE)],
)

WORKFLOW_RESUME_SCHEMA = ToolSchema(
    tool_name="workflow_resume",
    fields=[
        FieldSpec("run_id", str, required=True, max_len=16, pattern=_WF_RUN_ID_RE),
        # An agent's `workflow_resume` lifts a pause and answers no gate: only the owner answers
        # one (`approval_answer`). These three are validated but no longer advertised, so an
        # answer an agent still sends reaches the service, which refuses it with the sentence
        # saying who answers and an audit row. An unknown-field error would say neither.
        # `answer` stays UNTYPED (`object`), because an approval is a bool, a choice a string,
        # and a form or a `revise` an object.
        FieldSpec("answer", object),
        FieldSpec("resume_token", str, max_len=64),
        FieldSpec("always_allow", bool, default=False),
    ],
)

WORKFLOW_AUDIT_SCHEMA = ToolSchema(tool_name="workflow_audit")

WORKFLOW_REPAIR_SCHEMA = ToolSchema(tool_name="workflow_repair")

WORKFLOW_MANIFEST_SCHEMA = ToolSchema(tool_name="workflow_manifest")

#: Keyed by live tool name so `_validate_args`' lookup finds them (same contract as
#: MCP_SCHEDULE_SCHEMAS — the key MUST match the schema's own tool_name).
MCP_WORKFLOW_SCHEMAS: dict[str, ToolSchema] = {
    "workflow_author": WORKFLOW_AUTHOR_SCHEMA,
    "workflow_check": WORKFLOW_CHECK_SCHEMA,
    "workflow_plan": WORKFLOW_PLAN_SCHEMA,
    "workflow_list_defs": WORKFLOW_LIST_DEFS_SCHEMA,
    "workflow_get_def": WORKFLOW_GET_DEF_SCHEMA,
    "workflow_delete_def": WORKFLOW_DELETE_DEF_SCHEMA,
    "workflow_start": WORKFLOW_START_SCHEMA,
    "workflow_status": WORKFLOW_STATUS_SCHEMA,
    "workflow_observe": WORKFLOW_OBSERVE_SCHEMA,
    "workflow_output": WORKFLOW_OUTPUT_SCHEMA,
    "workflow_edit": WORKFLOW_EDIT_SCHEMA,
    "workflow_edit_preview": WORKFLOW_EDIT_PREVIEW_SCHEMA,
    "workflow_skip": WORKFLOW_SKIP_SCHEMA,
    "workflow_rewind": WORKFLOW_REWIND_SCHEMA,
    "workflow_run_from": WORKFLOW_RUN_FROM_SCHEMA,
    "workflow_fork": WORKFLOW_FORK_SCHEMA,
    "workflow_start_draft": WORKFLOW_START_DRAFT_SCHEMA,
    "workflow_pause": WORKFLOW_PAUSE_SCHEMA,
    "workflow_cancel": WORKFLOW_CANCEL_SCHEMA,
    "workflow_resume": WORKFLOW_RESUME_SCHEMA,
    "workflow_audit": WORKFLOW_AUDIT_SCHEMA,
    "workflow_repair": WORKFLOW_REPAIR_SCHEMA,
    "workflow_manifest": WORKFLOW_MANIFEST_SCHEMA,
}


SKILL_INVOKE_SCHEMA = ToolSchema(
    tool_name="skill_invoke",
    fields=[
        FieldSpec("name", str, required=True, max_len=128),
    ],
)

# The resource tier's read tool. Length caps only — WHICH path is
# loadable is decided by the skill's declared allowlist in
# ``SkillsLoader.read_resource``, never by a shape check here.
SKILL_RESOURCE_SCHEMA = ToolSchema(
    tool_name="skill_resource",
    fields=[
        FieldSpec("skill", str, required=True, max_len=128),
        FieldSpec("path", str, required=True, max_len=256),
    ],
)

ARTIFACT_VERSIONS_SCHEMA = ToolSchema(
    tool_name="artifact_versions",
    fields=[FieldSpec("slug", str, required=True, max_len=80)],
)

ARTIFACT_DELETE_SCHEMA = ToolSchema(
    tool_name="artifact_delete",
    fields=[FieldSpec("slug", str, required=True, max_len=80)],
)

# ── Tool Schemas (MCP Cron) ──


# ── Tool Schemas (Hooks) ──

# bash/webhook/run-script are self-contained; the native actions reach in-process
# services via the action service accessor. Mirrors the registered action-provider
# catalog (action_providers.registry) — every provider a schedule trigger can run,
# a lifecycle trigger can run too. run-prompt MUST be here or the lifecycle-trigger
# create path rejects it even though the UI offers it.
#
ALLOWED_HOOK_PROVIDERS = frozenset(
    {
        "bash",
        "webhook",
        "run-script",
        "notify",
        "send-message",
        "create-task",
        "invoke-agent",
        "run-prompt",
        # The self-verification loop's triage and finding-filing steps. Both follow the rule
        # that a provider added by a later revision MUST appear here or hook
        # create/update rejects it. Neither is a dedicated `qa-run` provider, which stays absent:
        # the QA run still fires through `run-workflow`. `selfqa-triage` classifies commits at zero
        # tokens and writes its verdicts to the run ledger; `selfqa-file-finding` files one
        # Inbox item + one Task through the existing native sinks, adding no inbox source and
        # no task provider.
        "selfqa-triage",
        "selfqa-file-finding",
        # The evidence-sealing step: it derives the contact-sheet
        # and GIF, computes the SHA256 manifest, registers the bundle as one Artifact, and runs
        # the required-kinds gate — following the same rule as the two above (a new action
        # provider MUST appear here or hook create/update rejects it), and still not a `qa-run`
        # provider.
        "selfqa-evidence",
        # The vcs trigger's action — commit delta + a start
        # delegated to `run-workflow`. Same rule as its two siblings above; added here
        # in the SAME commit that registers it and lists it write-capable in
        # `triggers/screen.py`.
        "selfqa-commit-watch",
        # The triage digest. Added here in the SAME commit
        # that registers it in `action_providers.registry` — a provider in one set but not the
        # other is the mismatch that makes a trigger save and then fail to run.
        "triage-digest",
        # The triage tier's hands — archive / mark-read /
        # mute-thread / dismiss / reply-draft against the inbox, every one reversible. Added
        # here in the SAME commit that registers it in `action_providers.registry` and that
        # lists it in `triggers/screen.py`'s write-capable set: a provider in one set but not
        # the others is the mismatch that makes a trigger save and then fail to run. Listed
        # for ALL trigger kinds on purpose — once an inbox operation is a first-class action,
        # a hand-written lifecycle hook may perform one too, not only the triage digest.
        "inbox-op",
        # Re-added in the SAME commit that re-registers the v2
        # provider. Listing a provider that cannot be dispatched is worse than omitting
        # it — the trigger would validate, save, and then fail at run time.
        "run-workflow",
        # Drive any enabled app's declared agentCallable
        # backend route (the ONE app-route action provider; per-app providers can't
        # be enumerated in a static frozenset).
        "call-app-route",
        # Drains the queued `digest`-mode notifications into one grouped
        # inbox item. Registered here because the system cron that runs it goes through
        # the same trigger validation as a user-authored hook — a registered provider
        # missing from this set is one the scheduler would refuse to dispatch.
        "notification-digest",
        # Renders the closed month's spend recap and emits it through the rules engine.
        # Registered here for the same reason as `notification-digest` directly above — the
        # system cron that runs it goes through the same trigger validation as a user-authored
        # hook, so a registered provider missing from this set is one the scheduler refuses to
        # dispatch.
        "usage-recap",
        # The health-scored remediation engine, re-homed off the
        # heartbeat onto one adaptive-clock trigger. Same reason as the two directly above — the
        # system trigger that runs it goes through this validation, so a registered provider missing
        # from this set is one the scheduler refuses to dispatch. Added in the SAME commit that
        # registers it in `action_providers.registry` and lists it in `triggers/screen.py`'s
        # write-capable set.
        "self-remediation",
        # The HEARTBEAT.md task queue's system trigger (`heartbeat_tasks_provider.py`). Same reason
        # as `self-remediation` directly above: the system trigger that runs it goes through this
        # validation, so a registered provider missing from this set is one the scheduler refuses
        # to dispatch.
        "heartbeat-tasks",
        # The morning source digest. Registered here for
        # the same reason as the two directly above — the bundled system trigger that runs it
        # goes through this same validation, so a registered provider missing from this set is
        # one the scheduler refuses to dispatch. A registered-but-refused trigger is exactly the
        # "registered and never fired" defect one level up from the missing caller.
        "source-digest",
        # The periodic identity report. Registered here for the
        # same reason as the three directly above — the system clock trigger that runs it goes
        # through this validation, so a registered provider missing from this set is one the
        # scheduler refuses to dispatch. The report's delivery function shipped with a POST route
        # as its only caller; this is the set that makes the CRON caller real.
        "identity-report",
        # Writes resolved content into an artifact with upsert
        # semantics — the zero-token refresh a dashboard-style template does instead of spawning
        # a subagent to paste text. Registered in the action-provider registry in the same
        # commit as this line.
        "artifact-update",
        # The knowledge write/read pair. Registered in the
        # action-provider registry in the same commit as these lines — the registry's own
        # comment records why: a provider in one set but not the other validates, saves, and
        # then fails at run time.
        # The scheduled research report runner. The report's SCHEDULE is an ordinary
        # trigger, so its action goes through this same validation — a provider registered in the
        # registry but missing here validates nowhere and is silently dropped from the workflow
        # bundle (`workflows/grounding.py`), which is the "registered but unreachable" shape the
        # comments above are all about. Added in the same commit that registers it.
        "knowledge-report",
        "knowledge-persist",
        "knowledge-retrieve",
        "knowledge-health",
        "knowledge-consolidate",
        "knowledge-gaps",
        # Persists the typed edges a model tier
        # proposed. Registered in the action-provider registry in the same commit as this
        # line, for the reason stated above — and it is the consuming half of a pair, so a
        # judging node left with no reachable consumer is precisely the "computed then
        # discarded" shape this provider was added to end.
        "knowledge-relate",
        # Renders a declarative spec into a sanitized,
        # self-contained artifact export. Registered in the action-provider registry in the same
        # commit as this line, for the reason stated above.
        "render-report",
        # Files a knowledge draft into the
        # learning loop's proposal queue rather than writing it. Registered in the
        # action-provider registry in the same commit as this line, for the reason stated above.
        "knowledge-propose",
        # The read half of output-offloading — pulls a `{{nodes.x.artifact}}`
        # body on demand, confined to the run's own `artifacts/`. Registered in the action-provider
        # registry in the same commit as this line; a provider in one set but not the other
        # validates, saves, and then fails at run time.
        "artifact_inspect",
        # The autonomous web-interaction provider. Registered in
        # the action-provider registry in the SAME commit as this line, for the reason every
        # comment above states — and here it is the load-bearing half of the change's contract:
        # without this entry a hook, trigger or workflow naming `browse` is rejected at
        # create time, so the provider would be dispatchable by nothing at all.
        "browse",
        # The dispatchable HTTP-egress action (one bounded,
        # guarded, fenced GET). This entry is the load-bearing half of the change, exactly as it
        # is for `browse`
        # above: without it a hook, trigger or workflow naming `net-fetch` is rejected at CREATE
        # time, so the provider would be dispatchable by nothing at all and the four monitor/ingest
        # templates would stay blocked on a provider that exists. Registered in
        # `action_providers.registry` in the SAME commit as this line.
        "net-fetch",
        # The stalled-node handoff to a DIFFERENT cataloged
        # runner. A workflow gate's `on_stall: second_opinion` policy is an ordinary trigger
        # action, so it goes through this same validation — registered in the action-provider
        # registry in the same commit as this line, for the reason stated above.
        "second-opinion",
        # The engine-native halves of best-of-N and
        # check-work — thin wrappers over the `sampling.best_of_n` and
        # `check_work.derive_and_run` cores the bundled skills already call, so template
        # and skill cannot drift. Registered in `action_providers.registry` in the SAME
        # commit as these lines; the bundled `best-of-n` and `check-work` templates name
        # them, and a provider a bundled template names must be allowlisted here or
        # `test_every_action_node_names_a_registered_provider` reds — the registered
        # catalog and this mirror moving together is that test's whole premise.
        "best-of-n",
        "check-work",
        # The bundled `optimize-harness` template's scoring step and its filing step, each
        # registered in `action_providers.registry` in the SAME commit as its line, for the rule
        # stated above.
        "optimize-score",
        "optimize-file",
        # The outbound A2A half: sends ONE A2A task to an external agent.
        # Unlike every name above it, the provider behind this one is NOT in core's registry —
        # it is delivered by the `a2a-action` first-party app, exactly as `webhook` is. So the
        # usual "same commit as the registry entry" rule cannot apply and the cross-repo form
        # of it does: this line is only correct while the `a2a-action` bundle exists in
        # PersonalClawApps, because the name resolves through the app provider registry at
        # dispatch. Land the bundle FIRST — an app without this line is merely unreachable,
        # while this line without the app is a hook that validates, saves, and then fails at
        # fire time, which is strictly worse. Classified write-capable in `triggers/screen.py`
        # in the same commit: an A2A task POSTed to somebody else's agent cannot be recalled.
        "a2a-call",
    }
)

HOOK_CREATE_SCHEMA = ToolSchema(
    tool_name="hook_create",
    fields=[
        FieldSpec("name", str, required=True, max_len=200),
        FieldSpec(
            "provider",
            str,
            required=True,
            allowed=ALLOWED_HOOK_PROVIDERS,
            enum_error_code="ERR_HOOK_PROVIDER_UNKNOWN",
        ),
        FieldSpec("provider_config", dict, required=True),
        FieldSpec("event", str, required=True, allowed=ALLOWED_HOOK_EVENTS),
        FieldSpec("matcher", str, max_len=500, default=""),  # optional: empty = match all
        FieldSpec("timeout", int, min_val=1, max_val=300, default=30),
        FieldSpec("enabled", bool, default=True),
    ],
)

HOOK_UPDATE_SCHEMA = ToolSchema(
    tool_name="hook_update",
    fields=[
        FieldSpec("name", str, max_len=200),  # optional on update
        FieldSpec(
            "provider",
            str,
            allowed=ALLOWED_HOOK_PROVIDERS,
            enum_error_code="ERR_HOOK_PROVIDER_UNKNOWN",
        ),
        FieldSpec("provider_config", dict),
        FieldSpec("event", str, allowed=ALLOWED_HOOK_EVENTS),
        FieldSpec("matcher", str, max_len=500),  # optional: empty = match all
        FieldSpec("timeout", int, min_val=1, max_val=300),
        FieldSpec("enabled", bool),
    ],
)

# ── Tool Schemas (File I/O) ──

#: A dashboard/tool file path: rooted at `/` or `~`, and bounded.
#:
#: 🔴 NO CHARSET ALLOWLIST (#296). This used to be `^[~/][-\w.@~/ ]+$`, which is the
#: SAME namespace the create/rename/upload/list endpoints govern with `_reject_name` +
#: `_validate_dashboard_path` — and those two contracts disagreed. `POST /api/file-create`
#: happily wrote `notes (draft).md`, then `file-read`/`file-write`/`file-watch` answered
#: 400 for that exact path, so the explorer produced files it could never reopen, edit,
#: watch or download. It hit ordinary ASCII (`( ) % ' & # + , [ ] = :`), not just emoji.
#:
#: Loosening this side rather than tightening create is the only direction that can be
#: right: the allowlist was never the traversal defence (it permits `.` and `/`), the real
#: defence is `_validate_dashboard_path`'s realpath + root-allowlist + secret-name checks
#: which run on BOTH the lax and the strict endpoints, and `sanitize_string` has already
#: stripped control/format/surrogate characters before this pattern is consulted. Files
#: with such names also arrive from git checkouts, uploads and agent writes, so tightening
#: create would have left them permanently unopenable rather than merely uncreatable.
#:
#: What the pattern still enforces, and why each half is the same rule the create side
#: applies to a NAME (`files._reject_name`) — so the two ends now express one contract:
#:   1. **Rooted** at `/` or `~`. A bare relative path is refused before it can be joined
#:      against anything; `file-read`/`file-watch` resolve relative paths explicitly via
#:      `resolve=1` → `_resolve_relative_path`, so arriving here un-rooted is a caller bug.
#:   2. **No control characters** (C0 + DEL). `sanitize_string` deliberately PRESERVES
#:      `\n`/`\r`/`\t`, and a path carrying them reaches SEL's `resources=` field and every
#:      log line built from it. `_reject_name` refuses them on the create side for the same
#:      reason, so this is the shared rule rather than a stricter one.
#: `NUL` in particular must never reach `os.*`, which raises `ValueError` on it.
_FILE_PATH_RE = re.compile(r"^[~/][^\x00-\x1f\x7f]+$")


def _file_path_spec() -> FieldSpec:
    """The one `path` contract shared by every file-I/O schema.

    A function rather than a shared instance so the two schemas cannot end up aliasing
    one mutable spec, and rather than two literals so they cannot drift apart again.
    """
    return FieldSpec("path", str, required=True, max_len=4096, pattern=_FILE_PATH_RE)


FILE_READ_SCHEMA = ToolSchema(
    tool_name="file_read",
    fields=[_file_path_spec()],
)

FILE_WRITE_SCHEMA = ToolSchema(
    tool_name="file_write",
    fields=[
        _file_path_spec(),
        FieldSpec("content", str, required=True, max_len=512000),
    ],
)

#: A chat channel's name as a tool is given it (``via``): its key or the name it is shown under.
CHAT_CHANNEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")

SEND_MESSAGE_SCHEMA = ToolSchema(
    tool_name="notify",
    fields=[
        FieldSpec("text", str, required=True, max_len=MAX_MEDIUM_STRING),
        FieldSpec("title", str, max_len=MAX_SHORT_STRING),
        FieldSpec("blocks", list, item_type=dict, max_items=50),
        FieldSpec("channel", str, max_len=256, pattern=CHAT_TARGET_ID_RE),
        FieldSpec("user", str, max_len=256, pattern=CHAT_TARGET_ID_RE),
        FieldSpec("via", str, max_len=64, pattern=CHAT_CHANNEL_NAME_RE),
        FieldSpec("unfurl_links", bool),
        FieldSpec("unfurl_media", bool),
        FieldSpec("thread_ts", str, max_len=30, pattern=_MESSAGE_TS_RE),
        FieldSpec("reply_broadcast", bool),
        FieldSpec(
            "session", str, max_len=MAX_SHORT_STRING, pattern=re.compile(r"^(origin|channel)$")
        ),
        FieldSpec(
            "caller_session",
            str,
            max_len=MAX_SHORT_STRING,
            pattern=re.compile(r"^(cron:[a-zA-Z0-9]+)?$"),
        ),
    ],
)

WAIT_SCHEMA = ToolSchema(
    tool_name="wait",
    fields=[
        FieldSpec("seconds", int, required=True, min_val=60, max_val=1800),
        FieldSpec("reason", str, required=True, max_len=MAX_SHORT_STRING),
    ],
)

REGISTER_HOOK_SCHEMA = ToolSchema(
    tool_name="hook_register",
    fields=[
        FieldSpec("hook_id", str, required=True, max_len=MAX_SHORT_STRING),
        FieldSpec("context_summary", str, required=True, max_len=MAX_MEDIUM_STRING),
    ],
)

# ── best_of_n (N-sample + judge, N capped in the core) ──
BEST_OF_N_SCHEMA = ToolSchema(
    tool_name="best_of_n",
    fields=[
        FieldSpec("prompt", str, required=True, max_len=MAX_MEDIUM_STRING),
        # No numeric ceiling here on purpose: `sampling.MAX_N` clamps N in the CORE, so
        # the cap holds for the workflow template and the skill too, not just this tool.
        FieldSpec("n", int),
        FieldSpec("criteria", str, max_len=MAX_MEDIUM_STRING),
    ],
)

# ── Schema Registry ──

MCP_CORE_SCHEMAS: dict[str, ToolSchema] = {
    "best_of_n": BEST_OF_N_SCHEMA,
    "subagent_run": SPAWN_RUN_SCHEMA,
    "subagent_list": SPAWN_LIST_SCHEMA,
    "subagent_status": SPAWN_STATUS_SCHEMA,
    "memory_remember": LEARN_ADD_SCHEMA,
    "memory_forget": LEARN_REMOVE_SCHEMA,
    "memory_recall": MEMORY_RECALL_SCHEMA,
    "chat_search": CHAT_SEARCH_SCHEMA,
    "triage_rules_list": TRIAGE_RULES_LIST_SCHEMA,
    "triage_rules": TRIAGE_RULES_SCHEMA,
    "notify": SEND_MESSAGE_SCHEMA,
    "wait": WAIT_SCHEMA,
    "hook_register": REGISTER_HOOK_SCHEMA,
    "notify_attachment": FILE_SEND_SCHEMA,
    "loop_nudge_stop": AUTONUDGE_STOP_SCHEMA,
    "suggest_template": SUGGEST_TEMPLATE_SCHEMA,
    "artifact_save": ARTIFACT_SAVE_SCHEMA,
    "artifact_get": ARTIFACT_GET_SCHEMA,
    "artifact_update": ARTIFACT_UPDATE_SCHEMA,
    "artifact_list": ARTIFACT_LIST_SCHEMA,
    "artifact_versions": ARTIFACT_VERSIONS_SCHEMA,
    "artifact_delete": ARTIFACT_DELETE_SCHEMA,
    "image_generate": IMAGE_GENERATE_SCHEMA,
    "visualize": VISUALIZE_SCHEMA,
    "prompt_render": PROMPT_RENDER_SCHEMA,
    "skill_invoke": SKILL_INVOKE_SCHEMA,
    "skill_resource": SKILL_RESOURCE_SCHEMA,
    "project_context_review": PROJECT_CONTEXT_REVIEW_SCHEMA,
    "dashboard_tile_propose": DASHBOARD_TILE_PROPOSE_SCHEMA,
}

# Keyed by the live MCP tool names (schedule_*). The schema objects already
# carry tool_name="schedule_*"; the dict keys must match so _validate_args'
# MCP_SCHEDULE_SCHEMAS.get(name) lookup actually finds them.

MCP_HUB_SCHEMAS: dict[str, ToolSchema] = {}

# Keyed by the live `automation_*` tool names. `patch` and `spec` are free-form objects
# validated for TYPE only here — `triggers/tools.py` owns the allowlist of which patch keys may
# actually apply (a schema-level allowlist would duplicate that logic and drift from it). `when` is
# NL and gets the medium-string cap rather than a pattern, since its whole job is to accept the
# sentence a user would type.
MCP_AUTOMATION_SCHEMAS: dict[str, ToolSchema] = {
    # The self-scheduling pair. Same field bounds as `automation_create`, because they
    # reach the same constructor — a tool absent from this table skips validation entirely, so
    # adding the tools without adding the schemas would have let an agent-supplied `name` or
    # `message` past every length and pattern check on the way to the store.
    "set_onetime_task": ToolSchema(
        tool_name="set_onetime_task",
        fields=[
            FieldSpec("name", str, required=True, max_len=MAX_SHORT_STRING),
            FieldSpec("when", str, required=True, max_len=MAX_MEDIUM_STRING),
            FieldSpec("message", str, required=True, max_len=MAX_MEDIUM_STRING),
            # The park-and-wake pair: a run id (or 'self') this task resumes, and the
            # mandatory-TTL override. Bounds mirror tools.py's clamp window so validation and
            # the constructor agree about what a sane TTL is.
            FieldSpec("resume_run_id", str, max_len=MAX_SHORT_STRING),
            FieldSpec("ttl_secs", (int, float), min_val=0, max_val=90 * 86400),
        ],
    ),
    "set_recurring_task": ToolSchema(
        tool_name="set_recurring_task",
        fields=[
            FieldSpec("name", str, required=True, max_len=MAX_SHORT_STRING),
            FieldSpec("cadence", str, required=True, max_len=MAX_MEDIUM_STRING),
            FieldSpec("message", str, required=True, max_len=MAX_MEDIUM_STRING),
            FieldSpec("resume_run_id", str, max_len=MAX_SHORT_STRING),
            FieldSpec("ttl_secs", (int, float), min_val=0, max_val=90 * 86400),
        ],
    ),
    "automation_create": ToolSchema(
        tool_name="automation_create",
        fields=[
            FieldSpec("name", str, required=True, max_len=MAX_SHORT_STRING),
            FieldSpec("when", str, max_len=MAX_MEDIUM_STRING),
            FieldSpec("message", str, max_len=MAX_MEDIUM_STRING),
            FieldSpec("say", str, max_len=MAX_MEDIUM_STRING),
            FieldSpec("via", str, max_len=64, pattern=CHAT_CHANNEL_NAME_RE),
            # A chat on that channel, by the channel's own id: the channel checks its shape.
            FieldSpec("to", str, max_len=256),
            FieldSpec("kind", str, max_len=32, pattern=re.compile(r"^[a-z_]*$")),
            FieldSpec("spec", dict),
            FieldSpec("changes", list, item_type=str, item_max_len=1024, max_items=10),
            FieldSpec("catch_up", bool),
        ],
    ),
    "automation_list": ToolSchema(
        tool_name="automation_list",
        fields=[
            FieldSpec("kind", str, max_len=32, pattern=re.compile(r"^[a-z_]*$")),
            FieldSpec("state", str, max_len=10, allowed=frozenset({"", "active", "paused"})),
        ],
    ),
    "automation_update": ToolSchema(
        tool_name="automation_update",
        fields=[
            FieldSpec("id", str, required=True, max_len=96),
            FieldSpec("patch", dict, required=True),
        ],
    ),
    "automation_pause": ToolSchema(
        tool_name="automation_pause",
        fields=[FieldSpec("id", str, required=True, max_len=96)],
    ),
    "automation_resume": ToolSchema(
        tool_name="automation_resume",
        fields=[FieldSpec("id", str, required=True, max_len=96)],
    ),
    "automation_run": ToolSchema(
        tool_name="automation_run",
        fields=[FieldSpec("id", str, required=True, max_len=96)],
    ),
    "automation_dry_run": ToolSchema(
        tool_name="automation_dry_run",
        fields=[FieldSpec("id", str, required=True, max_len=96)],
    ),
    "automation_history": ToolSchema(
        tool_name="automation_history",
        fields=[
            FieldSpec("id", str, required=True, max_len=96),
            FieldSpec("n", int, min_val=1, max_val=500),
        ],
    ),
    "automation_delete": ToolSchema(
        tool_name="automation_delete",
        fields=[
            FieldSpec("id", str, required=True, max_len=96),
            FieldSpec("confirm", bool),
        ],
    ),
    # No `created_by` field ON PURPOSE: the scope is the caller's identity, not an argument.
    # A schema that accepted it would let an agent mass-delete the user's own automations, which is
    # the access control the retired `schedule_remove_all` existed to enforce.
    "automation_delete_all": ToolSchema(
        tool_name="automation_delete_all",
        fields=[FieldSpec("confirm", bool)],
    ),
}


def validated_tool_names() -> frozenset[str]:
    """Tool names with ENFORCED argument validation — the union of the dispatch maps.

    This is the number the Security panel reports ("Tools with enforced argument
    validation"). It is a count of TOOLS, taken from the maps the dispatchers actually
    consult (``MCP_*_SCHEMAS.get(name)``): a tool absent from every map skips
    validation entirely, so map membership IS enforcement. The old ``dir()`` sweep over
    ``*_SCHEMA`` constants counted the wrong thing in both directions — schemas can be
    shared by several tools or referenced by no map at all (issue 592).
    """
    return (
        frozenset(MCP_CORE_SCHEMAS)
        | frozenset(MCP_WORKFLOW_SCHEMAS)
        | frozenset(MCP_AUTOMATION_SCHEMAS)
    )


def tool_field_schema(name: str) -> ToolSchema | None:
    """The field schema the in-process tool *name* is validated with: its entry in the one
    dispatch map its module consults (the maps name each tool once), or None for none."""
    for registry in (MCP_CORE_SCHEMAS, MCP_WORKFLOW_SCHEMAS, MCP_AUTOMATION_SCHEMAS):
        if name in registry:
            return registry[name]
    return None


#: The JSON type each Python type a field spec checks is offered as.
_JSON_TYPES: dict[type, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
}


def offered_schema(input_schema: Any, schema: ToolSchema | None) -> Any:
    """*input_schema* with what *schema*'s validator enforces written into it, so the schema a
    model is offered says what a call must be: each field's maximum length, allowed values, numeric
    bounds and item limits, and the fields it requires. Generated from the field specs
    :func:`validate_tool_args` runs, so the two cannot drift; where both say something, the
    validator's is what is offered. A constraint is written only on a field the schema names, and
    only where the field's declared JSON type is one the spec checks (a list a schema declares as
    JSON text gets no item limit). A spec's pattern is not offered: its dialect is Python's."""
    if not isinstance(input_schema, dict) or schema is None:
        return input_schema
    import copy

    out = copy.deepcopy(input_schema)
    props = out.get("properties")
    if not isinstance(props, dict):
        return out
    required = list(out.get("required") or [])
    for spec in schema.fields:
        prop = props.get(spec.name)
        if not isinstance(prop, dict):
            continue
        if spec.required and spec.name not in required:
            required.append(spec.name)
        kind = prop.get("type")
        checked = spec.type if isinstance(spec.type, tuple) else (spec.type,)
        if kind not in {_JSON_TYPES.get(t) for t in checked} and not (
            kind == "number" and int in checked
        ):
            continue
        if kind == "string" and spec.max_len:
            prop["maxLength"] = spec.max_len
        # An empty value says nothing a field left out does not, and no portable enum holds one.
        if kind == "string" and (allowed := sorted(v for v in spec.allowed or () if v)):
            prop["enum"] = allowed
        if kind in ("integer", "number"):
            if spec.min_val is not None:
                prop["minimum"] = spec.min_val
            if spec.max_val is not None:
                prop["maximum"] = spec.max_val
        if kind == "array":
            if spec.max_items:
                prop["maxItems"] = spec.max_items
            items = prop.get("items")
            if spec.item_max_len and isinstance(items, dict) and items.get("type") == "string":
                items["maxLength"] = spec.item_max_len
    if required:
        out["required"] = required
    return out


# ── Response Schemas ──


@dataclass
class McpTextContent:
    """Type-safe MCP TextContent response — the only content type our tools return."""

    type: str  # always "text"
    text: str

    def to_dict(self) -> dict[str, str]:
        return {"type": self.type, "text": self.text}


def build_tool_response(
    text: str, max_len: int = MAX_RESPONSE_LEN, *, is_error: bool = False
) -> dict[str, Any]:
    """Build a validated, sanitized MCP tools/call response.

    Returns the ``result`` payload for a JSON-RPC response:
    ``{"content": [{"type": "text", "text": "..."}]}``, plus ``"isError": true`` for a failed
    call, the one field an MCP client (an ACP agent) can tell a failure by.

    This is the single exit point for all tool responses — ensures every
    response conforms to the MCP TextContent schema and is sanitized.
    """
    text = sanitize_response(text, max_len)
    content = McpTextContent(type="text", text=text)
    return {"content": [content.to_dict()], **({"isError": True} if is_error else {})}


def validate_jsonrpc_response(resp: dict[str, Any]) -> dict[str, Any]:
    """Validate a JSON-RPC 2.0 response envelope before writing to stdout.

    Ensures: has ``jsonrpc``, ``id``, and either ``result`` or ``error``.
    """
    if not isinstance(resp, dict):
        raise ValidationError("response", "must be a JSON object")
    if "id" not in resp:
        raise ValidationError("response", "missing id")
    if "result" not in resp and "error" not in resp:
        raise ValidationError("response", "must have result or error")
    resp["jsonrpc"] = "2.0"
    return resp


# ── Dashboard API Validation Helpers ──


def validate_api_body(body: Any, max_size: int = 100_000) -> dict[str, Any]:
    """Validate a parsed JSON request body from aiohttp."""
    if not isinstance(body, dict):
        raise ValidationError("body", "must be a JSON object")
    raw = str(body)
    if len(raw) > max_size:
        raise ValidationError("body", f"exceeds max size {max_size}")
    return body


def validate_string_field(
    body: dict[str, Any],
    field_name: str,
    *,
    required: bool = False,
    max_len: int = MAX_MEDIUM_STRING,
    allowed: frozenset[str] | None = None,
) -> str:
    """Extract and validate a string field from a request body."""
    val = body.get(field_name)
    if val is None:
        if required:
            raise ValidationError(field_name, "required")
        return ""
    if not isinstance(val, str):
        raise ValidationError(field_name, "must be a string")
    val = sanitize_string(val)
    if not val and required:
        raise ValidationError(field_name, "required (empty after sanitization)")
    if max_len and len(val) > max_len:
        raise ValidationError(field_name, f"exceeds max length {max_len}")
    if allowed and val not in allowed:
        raise ValidationError(field_name, f"must be one of: {', '.join(sorted(allowed))}")
    return val


# ── AskUserQuestion (interactive question cards) ──

# Defensive caps so a hostile/garbled tool payload can't blow up the card UI.
_AUQ_MAX_QUESTIONS = 10
_AUQ_MAX_OPTIONS = 12
_AUQ_TEXT_CAP = 2000
_AUQ_LABEL_CAP = 400


def validate_ask_user_question(tool_input: Any) -> list[dict[str, Any]]:
    """Normalize a Claude Code ``AskUserQuestion`` tool input into a render list.

    Input schema (top level): ``{"questions": [{"question": str, "header"?: str,
    "multiSelect"?: bool, "options": [{"label": str, "description"?: str}]}]}``.
    Returns ``[{question, header, multiSelect, options: [{label, description}]}]``
    with all strings truncated and counts capped. Raises :class:`ValidationError`
    on a structurally unusable payload (no question with options).
    """
    if not isinstance(tool_input, dict):
        raise ValidationError("ask_user_question", "tool input must be an object")
    raw_questions = tool_input.get("questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        raise ValidationError("ask_user_question", "questions must be a non-empty list")

    out: list[dict[str, Any]] = []
    for rq in raw_questions[:_AUQ_MAX_QUESTIONS]:
        if not isinstance(rq, dict):
            continue
        q_text = str(rq.get("question", "")).strip()[:_AUQ_TEXT_CAP]
        if not q_text:
            continue
        header = str(rq.get("header", "")).strip()[:_AUQ_LABEL_CAP]
        multi = yes_or_no(rq.get("multiSelect")) is True
        raw_options = rq.get("options")
        options: list[dict[str, str]] = []
        if isinstance(raw_options, list):
            for ro in raw_options[:_AUQ_MAX_OPTIONS]:
                if isinstance(ro, dict):
                    label = str(ro.get("label", "")).strip()[:_AUQ_LABEL_CAP]
                    desc = str(ro.get("description", "")).strip()[:_AUQ_TEXT_CAP]
                elif isinstance(ro, str):
                    label, desc = ro.strip()[:_AUQ_LABEL_CAP], ""
                else:
                    continue
                if label:
                    options.append({"label": label, "description": desc})
        if not options:
            continue  # a question with no usable options can't be answered via the card
        out.append({"question": q_text, "header": header, "multiSelect": multi, "options": options})

    if not out:
        raise ValidationError("ask_user_question", "no usable questions in payload")
    return out
