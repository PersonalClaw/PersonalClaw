"""Configuration loader for PersonalClaw.

Config location: ~/.personalclaw/config.json (overridden by PERSONALCLAW_HOME)
Credentials:    ~/.personalclaw/.env (overridden by PERSONALCLAW_HOME)

Supports session timeouts, hook rules, and dashboard port via the config
file. The native in-process loop is the default agent runtime; ACP
(``acp:<cli>``) is the opt-in external-CLI backend.

WHERE THE SECTIONS LIVE. This file owns ``AppConfig`` — the load mapping, the
``to_dict()`` serializer and the path helpers (``config_dir``, ``config_path``, ``env_path``,
``workspace_root``) — but no longer declares every section. Cohesive per-domain sections were
extracted to siblings when the file reached 5652 lines against an absolute 6000-line ceiling
(``scripts/generate_structural_baseline.py``):

* ``config/coercion.py`` — ``_meta`` and the value coercers. The LEAF: it imports nothing from
  PersonalClaw, which is what lets the sections below depend on it without a cycle back here.
* ``config/validation.py`` — the JSON-Schema pass over raw ``config.json`` data.
* ``config/safety.py`` — egress, budget, breaker, autonomy, guardrails, auth, security, sandbox.
* ``config/learning.py`` — loops, learning, feedback, planning, evals, proactive.
* ``config/external_access.py`` — the external-access and capture surfaces.
* ``config/pricing.py`` — the prices you set for models (``model_prices``).

There is NO re-export shim: importers were updated in the same change, and the names imported
below are imported because ``AppConfig`` actually uses them. ``AppConfig`` and its load mapping
must STAY here — ``harness/scanner.py`` and
``scripts/generate_inert_surface_baseline.py`` anchor the config-inertness detectors on finding
them in this file, and ~290 tests monkeypatch ``"personalclaw.config.loader.config_dir"`` and its
siblings by string. Adding a new section? Put it in the matching sibling (or a new one) and map it
in ``load()`` here; ``tests/test_config_section_modules.py`` checks that seam.
"""

import copy
import json
import logging
import math
import os
import re as _re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast

from personalclaw.config.coercion import (
    _expose_flag,
    _guard_flag,
    _meta,
    _num,
    _safe_choice,
    _safe_float,
    _safe_int,
    _str_list,
)
from personalclaw.config.external_access import (
    CaptureSurfaceConfig,
    ExternalAccessConfig,
    ExternalAccessSurfaceConfig,
    _capture_retention,
    _ea_surface_data,
)
from personalclaw.config.learning import (
    EvalsConfig,
    FeedbackConfig,
    LearningConfig,
    LoopsConfig,
    PlanningConfig,
    ProactiveConfig,
    _identity_report_cadence,
    _judge_axis,
    _stagnation_window,
)
from personalclaw.config.pricing import ModelPricesConfig, price_overrides
from personalclaw.config.safety import (
    AuthConfigSection,
    AutonomyConfig,
    BreakerConfig,
    BudgetConfig,
    EgressConfig,
    GuardrailsConfig,
    LoopBreakerConfig,
    SandboxConfig,
    SecurityConfig,
    dialled_entry,
)
from personalclaw.config.validation import config_fingerprint, validate_config_data_cached
from personalclaw.safety_flags import yes_or_no
from personalclaw.voice.duplex import (
    DEFAULT_CONFIRMATION_PHRASES,
    DEFAULT_EXIT_PHRASES,
    DEFAULT_PUSH_TO_TALK_CHORD,
)

logger = logging.getLogger(__name__)

CONFIG_DIR_NAME = ".personalclaw"

# Credential keys loaded from .env / environment.
# CRED_SLACK_* name the slack-channel APP's credential keys flowing through the
# generic cred store (.env). They are deliberately defined HERE (the store's
# home, below every other layer) and re-exported on the app-facing SDK surface
# (sdk/channel.py) — gateway and the setup CLI import from here, apps import
# from the SDK, nothing imports from gateway. The names stay SLACK_* because
# they are the literal .env keys users already have; renaming would break
# existing installs for zero architectural gain.
CRED_SLACK_APP_TOKEN = "SLACK_APP_TOKEN"
CRED_SLACK_BOT_TOKEN = "SLACK_BOT_TOKEN"
CRED_OWNER_ID = "PERSONALCLAW_OWNER_ID"
_CREDENTIAL_KEYS = (CRED_SLACK_APP_TOKEN, CRED_SLACK_BOT_TOKEN, CRED_OWNER_ID)

DEFAULT_SESSION_TIMEOUT = 3600  # 60 min

# Single source of truth for the dashboard/API port. Every other module
# (origin, token_auth, snapshot, state, cli*, schedule_script, …) derives from
# this — never re-hardcode the literal. Runtime override is PERSONALCLAW_PORT.
_DEFAULT_PORT = 10000

# PERSONALCLAW_PORT is validated at CLI entry (cli.py main()).
# By the time loader.py is imported the env var is a valid int or absent.
DASHBOARD_PORT: int = int(os.environ.get("PERSONALCLAW_PORT", _DEFAULT_PORT))


# The workspace root for LLM working directories: ``<home>/workspace`` unless the owner chose a
# folder (``PERSONALCLAW_WORKSPACE``, or the path ``personalclaw setup`` saves in
# ``<home>/workspace_dir``).

#: The folder under the user's home that the releases before the workspace moved into the
#: PersonalClaw home made as the workspace when none was chosen,
#: ``~/workplace/personalclaw-workspace``. What those releases recorded is still read by it
#: (``memory_locality.is_the_workspace``, ``outside_home.settle_previous_locations``).
EARLIER_DEFAULT_WORKSPACE = ("workplace", "personalclaw-workspace")


def _workspace_dir_file() -> Path:
    """Return the path to the saved workspace_dir file, respecting PERSONALCLAW_HOME. A path in
    the home, worked out without making the home: ``personalclaw setup`` writes it."""
    return resolve_config_dir() / "workspace_dir"


def default_workspace_root() -> Path:
    """Where the workspace is when the owner has not chosen a folder: inside the home. Worked out
    without making anything; :func:`workspace_root` makes it."""
    return resolve_config_dir() / "workspace"


def workspace_override() -> Path | None:
    """The folder ``PERSONALCLAW_WORKSPACE`` names, which wins over the one ``setup`` saves."""
    value = os.environ.get("PERSONALCLAW_WORKSPACE")
    return Path(value) if value else None


def _saved_workspace_root() -> Path | None:
    """The folder ``personalclaw setup`` saved as the workspace, or None when it saved none."""
    try:
        saved = _workspace_dir_file().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return Path(saved) if saved else None


def resolve_workspace_root() -> Path:
    """Where :func:`workspace_root` puts the workspace, worked out without making anything: for
    what must know the folder and must not create it (which memory the chats there share)."""
    return workspace_override() or _saved_workspace_root() or default_workspace_root()


def workspace_root() -> Path:
    """Return the top-level workspace root for LLM sessions and tasks.

    Resolution order:
    1. :func:`workspace_override`, the ``PERSONALCLAW_WORKSPACE`` env var (used as-is, no
       subdirectory appended)
    2. Saved path in ``config_dir()/workspace_dir`` (written by ``personalclaw setup``)
    3. :func:`default_workspace_root`, the ``workspace`` folder in the home
    """
    override = workspace_override()
    if override is not None:
        override.mkdir(parents=True, exist_ok=True)
        return override
    saved = _saved_workspace_root()
    if saved is not None:
        try:
            saved.mkdir(parents=True, exist_ok=True)
            return saved
        except OSError:
            pass
    root = default_workspace_root()
    # The home first, 0700 as `config_dir()` makes it: made as a parent of the workspace, it
    # would have the default mode.
    config_dir()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _surface_mode_default(value: object) -> str:
    """Coerce the new-def surfacing default, refusing anything but the three declared modes.

    An unknown value reads as `off`, matching `DefMetadata.from_dict`'s per-field rule: a typo must
    not silently START surfacing every newly authored def, which is the direction that spends tokens
    and injects text nobody asked for. One tolerance rule, applied in both places — a second, looser
    one here would let a config typo do what the def-level parser refuses.
    """
    word = str(value or "").strip().lower()
    return word if word in {"off", "passive", "suggest"} else "off"


def _workspace_default_mode(value: object) -> str:
    """Coerce the default run-workspace mode, refusing anything the engine does not implement.

    An unknown value reads as `scratch`, NOT as the declared value and NOT as `in_place`. The
    reason is the same one `workspace.parse_workspace` gives for making an unknown mode fatal in a
    template: the modes differ in exactly the way that matters, and `in_place` is the one where a
    destructive step runs against the user's real tree. A config typo must not be what puts a run
    there. `container` is accepted as a WORD (it is in the enum) but degrades to an isolated
    scratch dir at provisioning time, and rejecting the word here would make
    the config disagree with the enum.
    """
    word = str(value or "").strip().lower()
    return word if word in {"scratch", "worktree", "in_place", "container"} else "scratch"


def _compose_voice(voice: str, system_prompt: str) -> str:
    """Prepend an agent's VOICE layer high-priority to its operating rules.

    WHO the agent is (tone/opinions/persona) goes BEFORE the system prompt so its
    personality survives a long operating-rules prompt. Empty voice → prompt as-is.

    The VOICE framing lives in the prompt system (bundled ``agent-voice-layer``
    snippet); the agent's voice + system_prompt are user-authored values rendered
    into it. Falls back to the inline framing if the prompt system can't resolve."""
    v = (voice or "").strip()
    if not v:
        return system_prompt or ""
    try:
        from personalclaw.prompt_providers.runtime import render_snippet_block

        rendered = render_snippet_block(
            "agent-voice-layer", {"voice": v, "system_prompt": system_prompt or ""}
        )
        if rendered:
            return rendered.rstrip()
    except Exception:
        pass
    return f"[VOICE — speak and decide as this persona]\n{v}\n\n{system_prompt or ''}".rstrip()


OUTBOX_DIR_NAME = "outbox"


def outbox_dir() -> Path:
    """Return the outbox directory for agent-to-user file delivery."""
    d = workspace_root() / OUTBOX_DIR_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


# Paths we've already ensured exist this process. config_dir() is one of the
# hottest helpers in the codebase (~120 call sites, several per request), and
# each call used to issue a mkdir() syscall even though the directory almost
# always already exists. We still re-read PERSONALCLAW_HOME live every call (so
# tests that monkeypatch the env between calls keep working), but skip the
# mkdir once we've created a given resolved path — turning a per-call syscall
# into a one-time cost per distinct home. Keyed by the resolved path string.
_ensured_dirs: set[str] = set()


def _ensure_dir(p: Path) -> Path:
    """Create the home ``p`` once per process — PRIVATE (0700) when this call creates it.

    The home holds the credential store and every settings file, so a new one is 0700 like
    ``~/.ssh``. An EXISTING home is never re-moded here: this runs whenever the home is
    RESOLVED by :func:`config_dir`, for reads as well as writes, so a chmod here would change
    whatever home a read happened to resolve. A loose home from an earlier release is tightened
    on the WRITE path instead, the first time a file is written into it
    (:func:`personalclaw.atomic_write.ensure_private_dir`).
    """
    key = str(p)
    if key not in _ensured_dirs:
        p.mkdir(mode=0o700, parents=True, exist_ok=True)
        _ensured_dirs.add(key)
    return p


# ── The home: ONE resolver ────────────────────────────────────────────────────
#
# Everything that needs the PersonalClaw home asks this section. A module that reads
# `PERSONALCLAW_HOME` or builds `~/.personalclaw` itself is a second answer, and every one found
# disagreed with this one somewhere — about `~`, about a refused system directory, or about a
# test's `config_dir` isolation (`tests/test_active_home_is_the_only_home.py` fails on a new one).
# None of these is ever called at import time: a module constant built from the home freezes
# whatever the home was when the module happened to be imported
# (`tests/test_importing_personalclaw_touches_no_home.py`).

#: What ``PERSONALCLAW_HOME`` may not be: the filesystem root, and the system trees under it.
_SYSTEM_DIRS = (("/", "usr"), ("/", "System"), ("/", "etc"))


def default_config_dir(env: Mapping[str, str] | None = None) -> Path:
    """``~/.personalclaw`` — the home when ``PERSONALCLAW_HOME`` names none, or names one this
    module refuses. The rails that protect the owner's real home compare against this.

    *env* is the environment to answer for, when it is not this process's: the one the installed
    service starts its gateway in, whose ``HOME`` is the ``~`` here."""
    user_home = (env or {}).get("HOME", "").strip()
    return (Path(user_home) if user_home else Path.home()) / CONFIG_DIR_NAME


def home_override(env: Mapping[str, str] | None = None) -> Path | None:
    """``PERSONALCLAW_HOME`` as it was written — ``~`` expanded, symlinks NOT resolved — or
    ``None`` when it is unset or empty. *env* as in :func:`default_config_dir`.

    Not where the home is: an override this module refuses is still returned here. It is for the
    rails that must see what was NAMED — ``seed`` refuses to replace a home reached through a
    symlink, which the resolved path can no longer show. Where the home IS is
    :func:`resolve_config_dir`."""
    raw = (os.environ if env is None else env).get("PERSONALCLAW_HOME")
    return Path(raw).expanduser() if raw else None


def resolve_config_dir(env: Mapping[str, str] | None = None) -> Path:
    """Where the home is, WITHOUT creating it — the one resolution rule.

    ``PERSONALCLAW_HOME``, expanded and resolved, unless it is the filesystem root or a system
    directory — then :func:`default_config_dir`, with a warning. For callers that must not create
    the home they ask about: a read-only predicate, or a rail refusing to run against it. *env*
    as in :func:`default_config_dir`: the same rule, for a gateway that runs elsewhere."""
    override = home_override(env)
    if override is not None:
        resolved = override.resolve()
        if resolved == Path("/") or resolved.parts[:2] in _SYSTEM_DIRS:
            logger.warning("PERSONALCLAW_HOME=%s is a system directory, ignoring", override)
        else:
            return resolved
    return default_config_dir(env)


def uses_default_home(env: Mapping[str, str] | None = None) -> bool:
    """Whether the home in use is the default one — ``PERSONALCLAW_HOME`` unset, refused, or
    pointed at ``~/.personalclaw`` (a symlink to it included).

    The one question every "not against the real home" rail asks (``--approval yolo``, ``--seed``,
    an eval cell, the scripted test model, a dev tool's named home). Raises ``OSError`` when a path
    cannot be resolved; a rail refuses on that too. *env* as in :func:`default_config_dir`: the
    same question about a home this process has not taken yet, so a dev tool can refuse a name
    before it exports it (``harness/named_home.py``)."""
    return resolve_config_dir(env).resolve() == default_config_dir(env).resolve()


def config_dir() -> Path:
    """The home, created (0700) the first time this process asks for it."""
    return _ensure_dir(resolve_config_dir())


def config_path() -> Path:
    """``<home>/config.json``, worked out without making the home: every read of the settings asks,
    and ``config.transactions`` makes the home when it writes the file."""
    return resolve_config_dir() / "config.json"


_MEMORY_ROOT_DIR_NAME = "workspace"


def memory_root(home: Path | None = None) -> Path:
    """The folder every memory tree is written under — ``<home>/workspace`` — WITHOUT creating it,
    or the home above it.

    *home* is the active home when none is named. Not :func:`workspace_root`, which is where new
    sessions start and which the owner may point anywhere (``PERSONALCLAW_WORKSPACE``, or the
    folder ``personalclaw setup`` saves): memory stays in the home whichever folder that is.
    Asked where a memory partition is on every recall (``memory_locality``), so it answers where
    and leaves the making to the store that writes there (``MemoryStore.init``).
    """
    return (Path(home) if home is not None else resolve_config_dir()) / _MEMORY_ROOT_DIR_NAME


#: The longest working-folder slug kept whole. A longer one is cut and given a hash of the path, and
#: comes out exactly this long, so a slug this long may name a folder no reader can work back to.
CWD_SLUG_MAX = 120


def _slug_cwd(cwd: str) -> str:
    """Turn an absolute working-directory path into a stable, fs-safe slug.

    Used to partition memory by working directory. The slug is the realpath
    with separators collapsed to ``_``; very long paths get a short hash
    suffix to stay within filesystem name limits while remaining unique.
    """
    real = os.path.realpath(os.path.expanduser(cwd))
    flat = _re.sub(r"[^A-Za-z0-9._-]+", "_", real).strip("_") or "root"
    if len(flat) > CWD_SLUG_MAX:
        import hashlib

        digest = hashlib.sha256(real.encode("utf-8")).hexdigest()[:12]
        flat = flat[: CWD_SLUG_MAX - 13] + "_" + digest
    return flat


def memory_dir_for_cwd(cwd: str | None = None) -> Path:
    """Resolve the filesystem-fallback memory directory for a working dir.

    Memory is partitioned by the session's working directory: every distinct
    cwd gets its own isolated memory under ``~/.personalclaw/workspace/_ext/``.
    An empty/unset cwd maps to a shared ``_default`` partition. This is the
    fallback store used when an agent has no explicit ``memory_store`` provider.
    """
    root = memory_root()
    if not cwd:
        return root / "_ext" / "_default"
    return root / "_ext" / _slug_cwd(cwd)


def default_workspace_dir() -> str:
    """Return the default working directory for a new session.

    The default cwd is the agent workspace root (``workspace_root()`` —
    ``PERSONALCLAW_WORKSPACE`` or the platform default), if it exists and is
    not a sensitive path. Returns ``""`` when no safe default is available.
    """
    from personalclaw.security import is_sensitive_path  # circular import

    try:
        root = os.path.realpath(str(workspace_root()))
        if os.path.isdir(root) and not is_sensitive_path(root):
            return root
    except Exception:
        pass
    return ""


def env_path() -> Path:
    """``<home>/.env``, the credential store, worked out without making the home: every credential
    read asks, and the store's writer (``atomic_write``) makes the home when it writes the file."""
    return resolve_config_dir() / ".env"


def resolve_agent_config_path() -> Path:
    """Return defaults.json, preferring project-dir override for development.

    All modules that need the agent config path should call this instead
    of reimplementing the resolution chain.
    """
    proj = os.environ.get("PERSONALCLAW_PROJECT_DIR")
    if proj:
        p = Path(proj) / "agents" / "defaults.json"
        if p.exists():
            return p
    return Path(__file__).resolve().parent / "defaults.json"


def _slug_username(value: object) -> str:
    """Normalize ``dashboard.username`` on load.

    Imported lazily so the config loader keeps no module-level dependency on
    anything that might import it back, and degrades to "" rather than raising —
    an unreadable handle must not stop the whole config from loading.
    """
    try:
        from personalclaw.identity import slugify_username

        return slugify_username(str(value or ""))
    except Exception:
        return ""


def _voice_phrases(value: object) -> list[str]:
    """Normalize a voice phrase list: strings only, trimmed, blanks dropped."""

    if not isinstance(value, list):
        return []
    return [p.strip() for p in value if isinstance(p, str) and p.strip()]


# The readable-vault modes. Declared here, next to the
# field, and imported by `memory_vault` + the memory settings handler so the three
# readers cannot drift into three spellings of "two-way".
MEMORY_VAULT_MODES = ("off", "mirror", "two_way")


def _vault_mode(memory_data: dict) -> str:
    """Resolve ``memory.vault_mode``, back-reading the retired ``vault_enabled`` flag.

    ``vault_enabled: true`` was the whole vault control before ``vault_mode`` split it three ways,
    so an existing install that turned the mirror on must keep it on across the upgrade —
    the same back-read shape as ``conductor_skill`` → ``orchestrator_skill``. The legacy
    flag maps to ``mirror``, never to ``two_way``: reading a user's files back into memory
    is a new capability and must be chosen, not inherited.

    An unrecognized ``vault_mode`` falls back to the legacy read rather than to ``off``,
    so a typo in a hand-edited config cannot silently stop mirroring a vault the user is
    already browsing.
    """
    raw = str(memory_data.get("vault_mode", "") or "").strip().lower()
    if raw in MEMORY_VAULT_MODES:
        return raw
    # Only a yes keeps the mirror on: `bool("false")` is True, and a mirror writes memory to files.
    return "mirror" if yes_or_no(memory_data.get("vault_enabled")) is True else "off"


_BOT_NAME_MAX = 50

# What an assistant name may contain: an ALLOWLIST by Unicode general category. The ASCII one it
# replaced (`[a-zA-Z0-9 _\-.]`) turned `Zoë` into `Zo` and erased a name written in Devanagari or
# Han to `""`. Judging by category also covers code points a later Unicode version adds, where a
# list of bad characters covers only the ones someone thought of.
#
# The name is interpolated into every system prompt (`You are {{bot_name}} — …`) through the
# prompt template engine. What the allowlist keeps out of it:
#   * template syntax: every engine construct opens with `{` (`{{ }}`, `{% %}`, `{# #}`, `{{> }}`);
#   * markup that restructures a prompt: markdown and HTML punctuation (`*`, backtick, `#`, `<`,
#     `>`, `[`, `]`, `|`, `\`, …), and every other symbol, emoji included;
#   * control characters (Cc): a newline would start a line of its own in the system prompt;
#   * invisible text: format characters (Cf: bidi overrides, zero-width space, BOM, Unicode tag
#     characters) and variation selectors make a name READ differently to the model than it LOOKS
#     in Settings. The 256 variation selectors are a complete byte alphabet that changes no letter.
_BOT_NAME_CATEGORIES = frozenset(
    {
        *("Lu", "Ll", "Lt", "Lm", "Lo"),  # letters, any script
        *("Mn", "Mc", "Me"),  # combining marks: accents, Indic vowel signs and virama, harakat
        "Nd",  # decimal digits, any script
        "Zs",  # spaces, including the ideographic space a CJK input method types
    }
)
# The punctuation names use (U+2019 is what a phone's smart punctuation types for the apostrophe
# key), and the two joiners Persian and several Indic scripts spell names with: Sinhala "Sri" has a
# ZERO WIDTH JOINER between its two consonants. `_` stays because the ASCII allowlist accepted it,
# so a name saved under that one loads unchanged under this one.
_BOT_NAME_EXTRA = frozenset("'\u2019-._\u200c\u200d")


def _bot_name_char_allowed(ch: str) -> bool:
    if ch in _BOT_NAME_EXTRA:
        return True
    cp = ord(ch)
    if 0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF:  # variation selectors, category Mn
        return False
    return unicodedata.category(ch) in _BOT_NAME_CATEGORIES


def _bot_name_disallowed(name: str) -> list[str]:
    """The distinct characters of *name* an assistant name may not contain, in first-seen order."""
    return list(dict.fromkeys(ch for ch in name if not _bot_name_char_allowed(ch)))


def _explain_choice(value: object) -> str:
    """*value* as an explanations choice (``explanations.normalize_choice``), ``default`` when it
    names none."""
    from personalclaw.config.explanation_choices import normalize_choice

    return normalize_choice(value) or "default"


def _soft_stop_budget(agent_data: dict[str, Any]) -> float:
    """``agent.soft_stop_budget_secs`` as read: 10 s when absent, clamped to [0.5, 60]."""
    return max(0.5, min(60.0, float(agent_data.get("soft_stop_budget_secs", 10.0))))


def _max_idle_runtimes(session_data: dict[str, Any]) -> int:
    """``session.max_idle_runtimes`` as read: 4 when absent, and never below 0, which is "no
    limit": a hand-edited -1 can mean nothing else."""
    return max(0, _safe_int(session_data.get("max_idle_runtimes"), 4))


def _reply_style_choice(value: object, empty: str) -> str:
    """A stored reply style as one of the bundled ids, or *empty* for anything else.

    A bundled id or a well-formed ``own:``/``<app>:`` id, kept while its style is unavailable so the
    pick survives; anything else never resolves to a style nobody chose."""
    from personalclaw.reply_style import normalize_choice

    return normalize_choice(value) or empty


def _sanitize_bot_name(raw: str) -> str:
    """Normalize ``agent.bot_name`` as ``load()`` reads it: drop every character a name may not
    contain, trim surrounding whitespace, cap at 50 characters.

    Kept: letters and combining marks from any script, decimal digits, spaces, the apostrophe
    (``'`` and U+2019), ``-``, ``.``, ``_``, and ZERO WIDTH NON-JOINER / JOINER. Stripped:
    everything else — braces (template syntax), markdown and HTML punctuation, all other symbols
    and emoji, control characters, format characters (bidi overrides, zero-width space, BOM, tag
    characters) and variation selectors.

    This is the READ side, for a hand-edited ``config.json``. The write boundary refuses those
    characters instead of stripping them (``_bot_name_validator``, ``config/editable.py``):
    stripping there stored a name nobody typed while reporting success.
    """
    if not isinstance(raw, str):
        return ""
    kept = "".join(ch for ch in raw if _bot_name_char_allowed(ch))
    return kept.strip()[:_BOT_NAME_MAX].strip()


#: The bounds of ``agent.approval_timeout_minutes`` — one minute to one week, the same ceiling the
#: editable-config registry declares (``config/editable.py``). A week is the workflow gate's own
#: default lifetime (``workflows.confirmation_ttl_secs``), and past it a turn parked on one tool
#: call is not waiting for an answer any more.
APPROVAL_TIMEOUT_MINUTES_MIN = 1
APPROVAL_TIMEOUT_MINUTES_MAX = 7 * 24 * 60
APPROVAL_TIMEOUT_MINUTES_DEFAULT = 120
#: The bounds of ``agent.yolo_ask_wait_minutes``: how long an ask waits for you while YOLO is on.
#: Never longer than the approval window, which is applied when it is read
#: (``approval_grants.ask_wait_secs``), so lowering the window later shortens it too.
YOLO_ASK_WAIT_MINUTES_MIN = 1
YOLO_ASK_WAIT_MINUTES_MAX = APPROVAL_TIMEOUT_MINUTES_MAX
YOLO_ASK_WAIT_MINUTES_DEFAULT = 5


def _ceiling(budgets: dict, key: str, kind: Callable[[Any], Any]) -> Any:
    """The spending ceiling at ``guardrails.budgets.<key>`` read as *kind* (``int`` or
    ``float``), 0 (no limit) when absent, or ``ValueError`` naming the key for one that names no
    ceiling: text that is no number, a value of another type (a list, null), a boolean, a negative
    number, or one that is not finite. The error goes out of ``load()``, so the budget authorises
    nothing (an unknown ceiling is not "no limit"). A negative number floored at 0 was 0, which is
    no limit, and so, at the dollar ceiling, were NaN and infinity; ``true`` read as a ceiling of 1,
    and ``false`` as none. The sign is read on the value as written: ``int(-0.5)`` is 0."""
    raw = budgets.get(key, 0)
    if isinstance(raw, bool):
        raise ValueError(f"guardrails.budgets.{key} is a number, not {raw!r}")
    if isinstance(raw, (int, float)) and raw < 0:
        raise ValueError(f"guardrails.budgets.{key} is 0 or more, not {raw!r}")
    try:
        number = kind(raw)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"guardrails.budgets.{key} is a finite number, not {raw!r}") from exc
    if isinstance(number, float) and not math.isfinite(number):
        raise ValueError(f"guardrails.budgets.{key} is a finite number, not {raw!r}")
    if number < 0:
        raise ValueError(f"guardrails.budgets.{key} is 0 or more, not {raw!r}")
    return number


def _approval_minutes(raw: object) -> int:
    """``agent.approval_timeout_minutes`` as ``load()`` reads it: a whole number of minutes inside
    the bounds, and the default for a value that is not one. Never zero or negative — a zero
    window would deny every approval the moment it was asked, which is not what a hand-edited
    ``0`` meant."""
    if isinstance(raw, bool) or not isinstance(raw, int):
        return APPROVAL_TIMEOUT_MINUTES_DEFAULT
    if raw < APPROVAL_TIMEOUT_MINUTES_MIN:
        return APPROVAL_TIMEOUT_MINUTES_DEFAULT
    return min(raw, APPROVAL_TIMEOUT_MINUTES_MAX)


def _yolo_ask_minutes(raw: object) -> int:
    """``agent.yolo_ask_wait_minutes`` as ``load()`` reads it: a whole number of minutes inside the
    bounds, and the default for a value that is not one, as :func:`_approval_minutes` reads the
    window."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < YOLO_ASK_WAIT_MINUTES_MIN:
        return YOLO_ASK_WAIT_MINUTES_DEFAULT
    return min(raw, YOLO_ASK_WAIT_MINUTES_MAX)


def _approval_channel(raw: object) -> str:
    """``agent.approval_channel`` as ``load()`` reads it: the channel's name, trimmed, or ``""``
    (the default order) for anything that is not a string. A name no connected channel answers to
    is kept as written, so Settings can show it as not connected rather than as the default."""
    return raw.strip() if isinstance(raw, str) else ""


@dataclass
class SelfQaConfig:
    """Self-QA Companion settings — the commit-watch QA loop.

    The companion watches a repo, triages each new commit for user-visible impact, drives one
    deep as-a-user scenario against the live gateway UI, and files a finding when the scenario
    fails. It spends model calls and drives real UI, so it is **off by default** — enabling it is
    a decision about what runs on your machine unattended, not a preference.

    ``fix_branch_enabled`` is separately off because it is a second, larger step: a confirmed
    finding spawns a coder subagent on a `pclaw/selfqa-<sha8>` branch. That branch is never
    merged and never pushed, but it is still code written without a human in the loop.
    """

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Self-QA companion",
            "Watch a repo and run an as-a-user QA scenario on each user-impacting commit, "
            "filing an Inbox item and a Task when one fails. Off by default — it spends model "
            "calls and drives your browser unattended.",
        ),
    )
    watched_repo: str = field(
        default="",
        metadata=_meta(
            "Watched repository",
            "Absolute path to the git repository whose commits trigger a QA run. Empty means "
            "the watcher stays idle even when the companion is enabled.",
        ),
    )
    fix_branch_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Propose fix branches",
            "On a confirmed finding, open a `pclaw/selfqa-<sha>` branch with a proposed diff. "
            "Never merged and never pushed — the branch name lands in the Task for you to "
            "review. Off by default.",
        ),
    )
    max_scenarios_per_fire: int = field(
        default=3,
        metadata=_meta(
            "Max scenarios per run",
            "Ceiling on scenarios generated from one watcher fire. A push of twenty commits "
            "should not open twenty browser sessions; the most impactful few are the ones "
            "worth checking.",
        ),
    )


@dataclass
class AgentConfig:
    #: Ships asking, the strictest end of its own scale (`editable._EDITABLE_CONFIG`): an agent no
    #: chat started gets its approval from the consent given for its own run, never from here,
    #: unless the owner chooses "auto" (`approval_grants.setting_grant`).
    approval_mode: str = field(
        default="interactive",
        metadata=_meta(
            "Approval Mode",
            "Who approves a tool call that needs approval. 'interactive' asks you: a chat on "
            "its card, and an agent no chat started (a trigger's Invoke Agent agent, a subagent "
            "started outside a chat) in your Inbox. 'trust_reads' also lets a chat run a "
            "read-only shell command without asking. 'auto' lets an agent no chat started "
            "approve every call it makes, file changes and shell commands included; chats "
            "still ask. A tool that only reads asks nobody in any mode, and an automation or a "
            "loop runs as its own Allow or Mode says.",
            enum=["auto", "interactive", "trust_reads"],
        ),
    )
    provider: str = field(
        default="native",
        metadata=_meta(
            "Provider",
            "Default agent runtime backend for agents that don't set their own: "
            "'native' (in-process loop, governed by Settings → Models & Providers → Models), 'acp' "
            "(external CLI), or 'acp:<cli>' to pin a specific connected runtime "
            "(e.g. 'acp:claude-code'). Per-agent 'provider' overrides this. Not a "
            "closed enum — the acp:<cli> space is open over connected runtimes, "
            "mirroring the per-agent AgentProfile.provider field.",
        ),
    )
    yolo: bool = field(
        default=False,
        metadata=_meta("YOLO Mode", "Skip tool approval confirmations."),
    )
    #: How long a tool approval waits for an answer before it is denied. It was a fixed
    #: two hours, so an approval asked at night was refused before anyone woke. The answer still
    #: fails CLOSED: past the window the call is denied, never run, and the Inbox says so.
    approval_timeout_minutes: int = field(
        default=APPROVAL_TIMEOUT_MINUTES_DEFAULT,
        metadata=_meta(
            "Approval Wait (minutes)",
            "How long a tool approval waits for your answer before it is denied. An approval a "
            "subagent or workflow step asks for also ends when that work's own time limit does. "
            "A workflow's approval gates wait this long too, except in a run started "
            "unattended, where a gate gives up after 45 seconds and the run says so. An "
            "automation or a loop allowed to run on its own never waits: a call its grant does "
            "not cover is denied at once, since no one is there to ask.",
        ),
    )
    #: How long an ask waits for your answer while YOLO is on, before it is declined and the
    #: agent carries on without that call. Never longer than the approval wait above. Not a
    #: security control: an unanswered call never runs, whichever wait applies.
    yolo_ask_wait_minutes: int = field(
        default=YOLO_ASK_WAIT_MINUTES_DEFAULT,
        metadata=_meta(
            "While YOLO Is On, An Ask Waits (minutes)",
            "With YOLO on, what YOLO doesn't answer still asks you. Each such ask waits this long, "
            "then is declined and the agent carries on without that call. Never longer than the "
            "approval wait.",
        ),
    )
    #: Which chat channel asks you to approve a tool call ("Send approvals to") when the chat
    #: asking did not start on a channel: a chat that did is always asked there, since the person
    #: asking is there. It asks when the Approval needed rule delivers to Channel DM, and when a
    #: subagent asks to start. Empty asks the first connected channel that knows you, in name
    #: order, which is all there was before an owner with several channels paired could choose.
    #: A channel's name asks only there: when it cannot reach you the approval waits in
    #: PersonalClaw, and no other channel is asked.
    approval_channel: str = field(
        default="",
        metadata=_meta(
            "Send Approvals To",
            "Where a tool approval asks you on a chat channel when its chat did not start on one "
            "(a chat in PersonalClaw, an unattended run, a trigger), by the channel's name "
            "(telegram, discord, email, slack): when Approval needed delivers to Channel DM, and "
            "when a subagent asks to start. A chat that started on a channel is always asked "
            "there. Empty asks the first connected channel that knows you, in name order. A named "
            "channel asks only there; when it cannot reach you, the approval waits in "
            "PersonalClaw.",
        ),
    )
    acp_concurrent_sessions: bool = field(
        default=False,
        metadata=_meta(
            "ACP Concurrent Sessions",
            "Run multiple ACP chat sessions on ONE backend process (multiplexing) "
            "instead of one process per session — for backends that support session "
            "interleaving. Off by default; the per-backend capability gate must also "
            "allow it.",
        ),
    )
    prompt_cache_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Prompt Caching",
            "Ask providers that support it to cache the stable prompt prefix. Reduces "
            "cost and latency on multi-turn work. No effect on providers without cache "
            "support. Turn it off to rule caching out when debugging a provider — the "
            "served prompt's ordering is unchanged either way.",
        ),
    )
    bot_name: str = field(
        default="",
        metadata=_meta(
            "Bot Name",
            "Custom name the bot identifies as in conversations. Leave empty for default.",
        ),
    )
    reply_style: str = field(
        default="default",
        metadata=_meta(
            "Reply Style",
            "How every agent writes its replies unless the agent or the conversation chooses "
            "its own: 'default' (no style instruction), 'plain', 'terse', 'conversational', one "
            "of your own styles ('own:<name>') or one an app adds ('<app>:<name>'). A style that "
            "is not available is passed over. Changes style only, never facts, caveats or "
            "refusals.",
        ),
    )
    explain: str = field(
        default="default",
        metadata=_meta(
            "Explanations",
            "How replies explain things to you unless a chat chooses its own: 'default' (no "
            "preference), 'briefly', 'step_by_step' or 'with_background'. Changes how things are "
            "explained, never a fact, a caveat or a refusal.",
        ),
    )
    orchestrator_skill: bool = field(
        default=False,
        metadata=_meta(
            "Orchestrator Skill",
            "Enable agent delegation — loads the orchestrator skill with the agent roster.",
        ),
    )
    max_subagents: int = field(
        default=3,
        metadata=_meta(
            "Max SubAgents",
            "Maximum concurrent subagents. 0 = auto-size from host CPU + memory.",
        ),
    )
    spawn_min_memory_gb: float = field(
        default=4.0,
        metadata=_meta(
            "Spawn Min Memory GB",
            "Minimum available memory (GB) required to spawn a subagent. 0 disables the check.",
        ),
    )
    subagent_max_turns: int = field(
        default=100,
        metadata=_meta("SubAgent Max Turns", "Default tool-call budget per subagent."),
    )
    subagent_timeout_secs: int = field(
        default=1800,
        metadata=_meta(
            "SubAgent Timeout (seconds)",
            "Wall-clock timeout per subagent execution. 0 uses hardcoded default (1800s).",
        ),
    )
    subagent_cwd_allowed_roots: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Allowed working directories",
            "Folders besides the workspace where the agent's file tools read files with no "
            "approval and change them under the same approval as the workspace's files (a room "
            "member as its own tier allows), and where a subagent may be started (subagent_run's "
            "cwd). Values support ~ expansion. Empty by default: the file tools and subagents "
            "stay in the workspace.",
        ),
    )
    log_level: str = field(
        default="WARNING",
        metadata=_meta(
            "Log Level",
            "Persistent log level for the backend logger. "
            "Applied at startup; overridden by --verbose CLI flag.",
            enum=["DEBUG", "INFO", "WARNING", "ERROR"],
        ),
    )
    soft_stop_budget_secs: float = field(
        default=10.0,
        metadata=_meta(
            "Soft-Stop Budget",
            "Seconds to wait for cooperative cancel before hard-killing the session.",
        ),
    )
    unattended_requires_verified_adapter: bool = field(
        default=False,
        metadata=_meta(
            "Unattended Requires Verified Adapter",
            "Refuse an UNATTENDED spawn — a cron fire, a loop-cycle worker, a "
            "subagent, a heartbeat task, an inbox or side sweep, a "
            "channel delivery, or a trigger dispatch — onto an "
            "external agent runner whose ACP adapter has no verified provenance: an "
            "`npx -y` fetch-at-launch, an adapter that changed since it was "
            "provisioned, or a runner with no catalog row. Interactive chat is never "
            "gated: a human is present to see what launched. Off by default; turn it "
            "on to require that background work only ever runs a proven adapter.",
        ),
    )
    runner_health_check_secs: int = field(
        default=3600,
        metadata=_meta(
            "Runner Health Check Interval",
            "How long a runner's measured health evidence stays current, in seconds. "
            "Past this, Capabilities → Agents marks the row's check overdue instead of "
            "presenting an old reading as the present state. Probing is never "
            "automatic — this only decides when a stored measurement stops counting "
            "as an answer.",
        ),
    )
    runner_idle_release_secs: int = field(
        default=1800,
        metadata=_meta(
            "Runner Idle Release",
            "How long a session may hold an agent runner without using it, in seconds. "
            "Past this the hold is released: Capabilities → Agents stops showing that "
            "session as the holder and the runner reads as free. The session itself is "
            "untouched — this releases the RECORD of who holds what, so a session that "
            "went quiet (or a gateway that was killed) cannot leave a runner looking "
            "permanently taken.",
        ),
    )
    durable_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Durable worker sessions",
            "Let a worker's shell outlive the gateway by running it inside a tmux "
            "session on PersonalClaw's own tmux socket. On restart the recovery sweep "
            "recomputes each session's name, finds the still-alive worker and marks "
            "the run resumable instead of aborting it — so a gateway restart mid-run "
            "stops discarding work. Requires the `tmux` binary; without it the setting "
            "has no effect and behaviour is exactly as today.",
        ),
    )

    self_qa: SelfQaConfig = field(
        default_factory=SelfQaConfig,
        metadata=_meta(
            "Self-QA companion",
            "Commit-watch QA loop: triage each new commit, drive an as-a-user scenario, file "
            "findings. Off by default.",
        ),
    )

    def __post_init__(self) -> None:
        # Clamp to [0.5, 60.0] to match ``AppConfig.load()`` behavior
        # (dashboard PATCH and YAML loader both clamp rather than raise).
        clamped = max(0.5, min(60.0, float(self.soft_stop_budget_secs)))
        if clamped != self.soft_stop_budget_secs:
            logger.warning(
                "soft_stop_budget_secs=%s out of range [0.5, 60.0]; clamped to %s",
                self.soft_stop_budget_secs,
                clamped,
            )
            self.soft_stop_budget_secs = clamped


@dataclass
class SessionConfig:
    timeout_secs: int = field(
        default=DEFAULT_SESSION_TIMEOUT,
        metadata=_meta("Session Timeout", "Idle session timeout in seconds."),
    )
    max_idle_runtimes: int = field(
        default=4,
        metadata=_meta(
            "Idle Agents Kept",
            "How many agent CLIs may wait for their chat's next message at once. Past this, the "
            "one used longest ago is ended, and its chat starts it again with its next message, "
            "from where it was. 0 sets no limit.",
        ),
    )
    autocompact_pct: float = field(
        default=90.0,
        metadata=_meta(
            "Auto-Compact Threshold",
            "Context usage percentage (5-90) at which a chat compacts. An agent CLI that "
            "compacts itself does so at its own limit; any other agent CLI's session is "
            "restarted here, from the chat's history.",
        ),
    )
    pool_size: int = field(
        default=0,
        metadata=_meta(
            "Warm Pool Size",
            "Number of pre-spawned ACP agent processes kept ready for instant "
            "session start. 0 disables. Only useful for ACP agents (subprocess "
            "spawn is the cost); the native runtime starts in-process with no "
            "subprocess, so the pool is unnecessary for native agents.",
        ),
    )
    pool_agent: str = field(
        default="",
        metadata=_meta(
            "Warm Pool Agent",
            "Agent name for warm pool processes. Empty string uses default_agent.",
        ),
    )
    pool_ttl_secs: int = field(
        default=1800,
        metadata=_meta(
            "Warm Pool TTL",
            "Max age in seconds for pooled processes. Stale processes are discarded at claim time. 0 disables.",  # noqa: E501
        ),
    )
    auto_archive_days: int = field(
        default=30,
        metadata=_meta(
            "Auto-Archive After",
            "Days of inactivity after which a conversation moves to Archived. "
            "Archived chats leave the active list but stay fully searchable and can "
            "be restored at any time — nothing is deleted. 0 turns auto-archive off. "
            "Pin a chat with 'never archive' to exempt it.",
        ),
    )
    context_engine: str = field(
        default="default",
        metadata=_meta(
            "Context Engine",
            "Which engine assembles each turn's context (agent prompt + memory + "
            "skills + history). 'default' is the built-in assembly and is the only "
            "engine shipped today; the name is read once at gateway start against the "
            "registry in `context_engine.py`, so an unknown name logs and falls back "
            "to 'default' rather than breaking chat. Lives here beside "
            "Auto-Compact Threshold because an engine may take compaction over.",
        ),
    )


@dataclass
class AmbientConfig:
    """Ambient settings (the composable home).

    The knobs the dashboard-as-views registry and the generative-UI layer read. All
    default to the conservative shipped behavior so an untouched install is exactly
    today's dashboard: ``tiles_enabled`` gates the composable home (read by
    ``dashboard/views_store.py``), ``max_tiles`` caps a view's pinned tiles,
    ``default_refresh_ttl_secs`` is the pre-substrate tile refresh cadence, and
    ``genui_enabled`` gates the generative-UI primitive (read by ``visualize.py``).

    Every field here has a production reader, and that is a standing requirement rather
    than an observation: ``surfaces_max_layer`` and ``tray_enabled`` were declared here,
    allowlisted for PATCH and given Settings controls with NOBODY reading either
    (issue #3490), so both are gone. The layer ceiling is owned by ``surface_layers.py``,
    which states why it is a process latch (``--safe-surfaces`` / ``?safe=1``) and not
    config; menu-bar presence is the Electron shell's, reported truthfully through the
    ``tray`` entry of ``dashboard/desktop_registry.CAPABILITIES``.
    """

    tiles_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Composable home",
            "Enable the composable home — pin saved artifacts as self-refreshing "
            "dashboard tiles. Off leaves the dashboard as its fixed default layout.",
        ),
    )
    max_tiles: int = field(
        default=12,
        metadata=_meta(
            "Max tiles per view",
            "Cap on how many artifact tiles a single view can hold — an unbounded "
            "home is an unreadable one.",
        ),
    )
    default_refresh_ttl_secs: int = field(
        default=900,
        metadata=_meta(
            "Default tile refresh (seconds)",
            "How often a TTL-mode tile re-runs its bound data workflow (the "
            "pre-substrate refresh cadence). A view-trigger binding overrides this.",
        ),
    )
    genui_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Generative UI",
            "Enable the generative-UI layer — agent-authored widgets render through "
            "the typed component registry alongside markdown. Off refuses the "
            "`visualize` primitive, so nothing authors a widget.",
        ),
    )


@dataclass
class CompanionConfig:
    """Companion-app settings (native clients over the gateway).

    The gateway can advertise itself on the local network so a companion client
    (phone/desktop) can find and pair with it without a typed URL. ``discovery_enabled``
    gates that advertisement — OFF by default, because announcing a service on the LAN is
    a posture choice the user must opt into, not a silent behavior. ``instance_name`` is
    the friendly label a client shows for this gateway; empty means the advertiser
    falls back to the machine hostname.
    """

    discovery_enabled: bool = field(
        default=False,
        metadata=_meta(
            "LAN discovery",
            "Advertise this gateway on the local network so companion apps can find it "
            "without a typed URL. Off by default — announcing a service on your LAN is an "
            "opt-in.",
        ),
    )
    instance_name: str = field(
        default="",
        metadata=_meta(
            "Instance name",
            "Friendly name companion apps show for this gateway. Empty falls back to the "
            "machine hostname.",
        ),
    )


#: The buddy's away time, in seconds, the shell's ``absence`` by default (``web/src/lib/buddy``).
BUDDY_AWAY_DEFAULT_SECS = 180


def _buddy_away(raw: object) -> int:
    """The away time a config holds, kept within what the editor allows (30 s to an hour); the
    default for anything else."""
    if isinstance(raw, bool) or not isinstance(raw, int | float):
        return BUDDY_AWAY_DEFAULT_SECS
    return max(30, min(3600, int(raw)))


@dataclass
class BuddyConfig:
    """The buddy's owner knobs (#3901): whether it shows at all, where, and how long you are away
    before it steps back. Every window and every machine reads them through one answer,
    ``GET /api/buddy/policy`` (``personalclaw.buddy_policy``), with the notification posture its
    alerts follow. Where it sits and whether screen sharing sees it are this machine's, in the
    desktop shell's store. Play, sound and the rest come back with their own features.
    """

    show: bool = field(
        default=False,
        metadata=_meta(
            "Buddy status",
            "Show the buddy: its window, its tray and dock faces and its alerts' notifications. "
            "Off until you turn it on; turning it off takes every buddy surface away at once.",
        ),
    )
    window: bool = field(
        default=True,
        metadata=_meta("Buddy window", "Show the buddy's own window, docked or floating."),
    )
    tray: bool = field(
        default=True,
        metadata=_meta("Tray face", "Show the buddy's state on its menu bar or tray icon."),
    )
    dock: bool = field(
        default=True,
        metadata=_meta("Dock face", "Show the buddy's state on the app's dock icon."),
    )
    notifications: bool = field(
        default=True,
        metadata=_meta(
            "Alert notifications",
            "Let the buddy's alerts raise system notifications, under your notification rules, "
            "mute and quiet hours.",
        ),
    )
    away_after_secs: int = field(
        default=BUDDY_AWAY_DEFAULT_SECS,
        metadata=_meta(
            "When you're away",
            "How long, in seconds, you are gone before the buddy steps back: docked it hides, "
            "floating it dozes. Alerts still appear.",
        ),
    )


#: Push transports. Kept beside the dataclass so the enum and the
#: field that validates against it cannot drift.
PUSH_BACKENDS: tuple[str, ...] = ("webpush", "ntfy", "relay", "none")


@dataclass
class MobileConfig:
    """Phone push transport (the ``push`` target's HOW).

    WHETHER a notification reaches the phone is the notification rules matrix (per-(source,kind)
    targets); this section is only which transport carries it. ``webpush`` uses the
    browser's own subscription and needs a VAPID keypair (``personalclaw push init``);
    ``ntfy`` POSTs to a self-hosted topic URL and needs no keys; ``none`` is off.

    Neither field can leak content — every payload is ``{kind, item_id}`` by construction
    (:mod:`personalclaw.push`). ``ntfy_topic_url`` is nonetheless a *destination*, so it
    is treated as one: https-only, so a ping is not published in the clear.
    """

    push_backend: str = field(
        default="webpush",
        metadata=_meta(
            "Push backend",
            "How a push reaches your phone. 'webpush' uses the browser's own "
            "subscription (needs `personalclaw push init`); 'ntfy' publishes to a "
            "self-hosted ntfy topic; 'relay' sends ids-only pings through a "
            "stateless push-relay to the store app; 'none' sends nothing.",
            enum=list(PUSH_BACKENDS),
        ),
    )
    ntfy_topic_url: str = field(
        default="",
        metadata=_meta(
            "ntfy topic URL",
            "Full https URL of your ntfy topic (e.g. https://ntfy.example/personalclaw). "
            "Only used when the backend is 'ntfy'. Pings carry ids only, never content.",
        ),
    )
    relay_url: str = field(
        default="",
        metadata=_meta(
            "Push relay URL",
            "Full https URL of the push-relay instance you deployed. Only used when the "
            "backend is 'relay'. The relay is "
            "stateless and forwards ids-only pings to the vendor push services — it never sees "
            "content.",
        ),
    )


@dataclass
class BrowseConfig:
    """Autonomous-browse posture.

    ``user_browser_enabled`` is the connector toggle for the SECOND execution target. The
    ``gateway`` target needs no switch: it drives this machine's own per-site browser profile,
    which the operator created for that purpose. The ``user_browser`` target drives the browser
    they are personally logged into, inheriting every live session in it — so it is OFF by
    default and turning it on is the posture decision, exactly like ``companion.discovery_enabled``
    above. With it off, a ``user_browser`` task SKIPS with a typed reason and is never re-pointed
    at the gateway profile (``browse.target.connector_status``).
    """

    user_browser_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Browser control",
            "Let a browse task drive YOUR browser through the connector extension, using the "
            "sites you are already logged into. Off by default, and never available to a "
            "scheduled or unattended run.",
        ),
    )


@dataclass
class LocalModelsConfig:
    """Local model-manager knobs.

    ``pressure_warn_pct`` is where the loaded-models widget's memory bar starts warning —
    a threshold, not a limit: nothing is ever blocked or unloaded automatically, because
    on a single-user machine the person watching the bar is the one who gets to decide
    what to close. ``sidecar_restart_max`` bounds how many times in a row a crashed
    sidecar child is respawned before the runner stops trying; without a bound, a provider
    whose venv is genuinely broken becomes a respawn busy-loop instead of one honest
    error. ``memory_reserve_gb`` is how much memory the fit verdict holds back for the OS
    and the inference runtime before it decides whether a model fits — raising it makes
    every verdict more conservative, and it is never a limit that blocks a download or a
    load. ``hide_unrunnable_models`` is the browse filter's default: on a small machine a
    catalog is mostly models it cannot run, so the filter starts ON and stays one click
    away.
    """

    pressure_warn_pct: int = field(
        default=85,
        metadata=_meta(
            "Memory pressure warning",
            "Percent of system RAM in use at which the loaded-models bar warns. Advisory "
            "only — nothing is unloaded for you.",
        ),
    )
    sidecar_restart_max: int = field(
        default=3,
        metadata=_meta(
            "Sidecar restart limit",
            "How many times in a row a crashed model sidecar is respawned before the "
            "runner gives up and reports the failure instead.",
        ),
    )
    memory_reserve_gb: float = field(
        default=3.0,
        metadata=_meta(
            "Memory reserve",
            "Memory (GB) held back for your OS and the inference runtime, subtracted "
            "before any model-fit verdict. Raise it if models fit on paper but your "
            "machine struggles — verdicts get more cautious. It never blocks anything.",
        ),
    )
    hide_unrunnable_models: bool = field(
        default=True,
        metadata=_meta(
            "Hide models this device cannot run",
            "Keeps models that do not fit this machine's memory out of the browse list. "
            "On by default; turn it off to see the whole catalog.",
        ),
    )
    whoami_ttl_s: int = field(
        default=600,
        metadata=_meta(
            "HuggingFace token check interval",
            "How long (seconds) a HuggingFace token's validity is cached after a successful "
            "check, so listing models or pre-warning a gated download doesn't re-call "
            "HuggingFace every time. 0 re-checks on every read.",
        ),
    )
    selftest_timeout_s: int = field(
        default=90,
        metadata=_meta(
            "Model Test timeout",
            "How long (seconds) a model's Test in Settings → Models & Providers → Models may run "
            "before it is stopped and reported as timed out — any model, hosted or on this "
            "machine. A Test makes one small real call on click, so this bounds a model that "
            "hangs while it loads.",
        ),
    )


@dataclass
class BackgroundConfig:
    """The limits on work nobody is watching, and how long a call somebody is waiting for gives a
    local model that is busy with it (Settings → Models → Background).

    A call on the Background chain (a chat's chores, knowledge processing, digests, a schedule
    being read) is stopped after ``call_timeout_secs`` and the chain's next model is asked; the
    wait for its turn on a local model counts. A chore (a chat's title, its consolidation, the
    suggestions: ``chores.run_chore``) and a turn of an agent on the Background chain (a heartbeat
    task) may write at most ``max_output_tokens`` in one answer, on a model that allows that much;
    any other one-shot call keeps the output budget of its model
    (``local_models.budgets.output_budget``). ``busy_model_wait_secs`` is the other side of the
    local model's queue (``guardrails.local_queue``): a reply or a step somebody is waiting for
    goes ahead of background work, and when the call already running holds the model it waits this
    long before the next model of its chain answers.

    No machine and no model is the yardstick: a slow machine legitimately needs longer, a model
    may need more room to write. Each is read when a call is made, so a change applies to the next
    call without a restart. None of them is a security control: a longer limit only waits longer,
    and the spend ceilings (``guardrails.budgets``) still bound what the calls cost.
    """

    call_timeout_secs: float = field(
        default=300.0,
        metadata=_meta(
            "Background task time limit (seconds)",
            "How long a background task may run before it is stopped and the next model of "
            "the Background chain is asked. Time spent waiting for a busy local model counts. "
            "30 to 3600 seconds; 300 unless you change it.",
        ),
    )
    max_output_tokens: int = field(
        default=4096,
        metadata=_meta(
            "Background task output limit (tokens)",
            "Most text a background task may write in one answer: a chat's title, its memory "
            "consolidation, suggestions and follow-ups, and a heartbeat task. Other background "
            "calls keep their model's own limit. 512 to 65536 tokens; 4096 unless you change it.",
        ),
    )
    busy_model_wait_secs: float = field(
        default=15.0,
        metadata=_meta(
            "Wait for a busy local model (seconds)",
            "How long a reply waits for a busy local model before asking the next one in its "
            "chain. 0 asks the next model at once. 0 to 300 seconds; 15 unless you change it.",
        ),
    )


def background_limits() -> BackgroundConfig:
    """The ``background.*`` limits as ``config.json`` reads now.

    Asked at the moment of each call, never kept: the guard of a long-lived runtime (a heartbeat
    task's, a loop worker's) outlives a Settings change, and a value it kept would bind only after
    a restart. A config that cannot be read gives the shipped limits: they are
    availability limits, and a broken file must never wedge a call.
    """
    try:
        return AppConfig.load().background
    except Exception:  # noqa: BLE001 — see the docstring
        logger.warning("background limits unreadable; using the shipped ones", exc_info=True)
        return BackgroundConfig()


@dataclass
class SourcesConfig:
    """Watched-source engine settings.

    The knobs the :class:`~personalclaw.knowledge.source_engine.SourceEngine` reads each
    tick. Defaults keep an untouched install conservative: polling on, a one-hour default
    interval, a 15-minute network floor (the rate discipline — a source polls
    someone else's server, so a too-frequent poll is abusive and scraper-like), and modest
    per-poll caps. ``enabled`` is the master switch — off parks the loop so no source is
    ever fetched.

    There is deliberately NO rolling-day request budget here. ``daily_request_budget`` was
    declared, allowlisted and given a Settings control while nothing counted against it
    (issue #3490): a daily cap needs a per-source request tally, and
    :meth:`~personalclaw.knowledge.source_engine.SourceEngine._emit_poll_completed` records
    the measurement that no shipped provider reports ``requests_used`` at all, so there was
    nothing to spend. The request allowance that IS enforced is per-source and per-poll —
    ``budget.max_requests`` on the source row, counted by ``web_source._Budget``.
    """

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Watched sources",
            "Enable the watched-source poll engine — feeds, pages and directories you "
            "add are polled on their schedule. Off parks the loop; nothing is fetched.",
        ),
    )
    poll_interval_default_secs: int = field(
        default=3600,
        metadata=_meta(
            "Default poll interval (seconds)",
            "How often a source is polled when it does not set its own interval. Clamped "
            "up to the network floor below for a source that fetches; a folder on this "
            "machine can be polled as often as once a minute.",
        ),
    )
    network_floor_secs: int = field(
        default=900,
        metadata=_meta(
            "Network poll floor (seconds)",
            "The fastest any network source is polled, regardless of its own setting. A "
            "too-frequent poll is abusive to the target server and looks like a scraper — "
            "this is the rate floor that prevents it.",
        ),
    )
    max_sources: int = field(
        default=100,
        metadata=_meta(
            "Max active sources",
            "Cap on how many enabled sources the engine arms per tick. A runaway config "
            "cannot schedule unbounded polling.",
        ),
    )
    max_items_per_poll: int = field(
        default=50,
        metadata=_meta(
            "Max items per poll",
            "How many new items one poll may ingest before the rest wait for the next "
            "cycle — a burst of back-fill cannot flood the ingestion queue in one tick.",
        ),
    )


@dataclass
class AppsConfig:
    """App Store settings that are not per-app.

    Two knobs, both about shipped NETWORK app sources, and they work differently on purpose:

    * ``registry_source_enabled`` is a *seed* switch. On first start with it on, the curated
      registry URL is written into ``apps/app-sources.json`` as an ordinary, removable row
      (see :func:`personalclaw.apps.catalog.seed_default_git_sources`). Turning it off later
      does not retract an already-seeded row (remove it in the Store, which persists);
      turning it on later seeds on the next start.
    * ``bundled_source_enabled`` is a *live filter* over the bundled default tuple, which is
      folded into every read and so has no row to remove. It is the off switch that makes
      "a Store read contacts github.com before anything has been configured" a refusable
      default rather than an unconditional one (#2528).

    Either way a source only ever contributes Store LISTINGS — the scanner-gated install
    path is unchanged, so nothing from a source runs without per-app consent.
    """

    registry_source_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Registry app source",
            "Ship the curated app registry as a default source in the Store, so community "
            "apps are discoverable out of the box. Seeded once as a removable source; off "
            "means it is never added. Listing only — installing still runs the scanner.",
        ),
    )
    bundled_source_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Bundled app source",
            "List the published first-party apps repo as a Store source. On (the default) a "
            "Store read contacts github.com to enumerate it; off means the Store reaches no "
            "network of its own and lists only local sources. Listing only — installing "
            "still runs the scanner.",
        ),
    )


@dataclass
class SkillCatalogConfig:
    """One external skill-catalog source (an entry of the ``packs.skill_catalogs`` list).

    A catalog is a named index of installable skills (a GitHub "tap" repo, a
    ``/.well-known/skills/index.json`` site). Each is registered as a
    :class:`CatalogMarketplace` on the shared skills registry at COMMUNITY tier and installs
    through the same ``install_guarded`` chokepoint. This class is only the config surface; the
    ``list[dataclass]`` precedent is :class:`ProjectionRuleConfig`, so each element field
    carries ``_meta`` for the schema-reachability tests.
    """

    name: str = field(
        default="",
        metadata=_meta("Catalog name", "A short label for this skill catalog."),
    )
    url: str = field(
        default="",
        metadata=_meta(
            "Catalog URL",
            "The catalog's index endpoint or repo URL. Fetched under the CONNECTOR egress "
            "profile when the catalog is browsed; never spawned or executed.",
        ),
    )
    kind: str = field(
        default="index",
        metadata=_meta(
            "Catalog kind",
            "How the URL is read: 'index' (a JSON skill index) or 'tap' (a git repo of "
            "skills/<slug>/SKILL.md).",
        ),
    )


@dataclass
class PacksConfig:
    """Portable-pack + skill-catalog settings.

    The knobs the pack importer and the fingerprint scanner read. ``skill_catalogs`` is the
    list of external skill-catalog sources (each a :class:`SkillCatalogConfig`);
    ``fingerprint_enabled`` is the project-fingerprint master switch (guard-flag-safe: a
    missing/garbage value stays ON so the propose-only surface is never silently disabled).
    Defaults keep an untouched install conservative — no catalogs configured, fingerprinting
    on (it only ever *proposes*).

    ``connector_catalog_url`` is deliberately absent. It was declared here, allowlisted for
    PATCH and given a Settings control for a refresh that does not exist — ``packs/
    connectors.py``'s own docstring said the refresh would come later and only the URL was
    read, and nothing read it either (issue #3490). The connector catalog is the
    seeded, user-extendable ``connector_catalog.json`` and nothing else.
    """

    skill_catalogs: list[SkillCatalogConfig] = field(
        default_factory=list,
        metadata=_meta(
            "Skill catalogs",
            "External skill-catalog sources browsed + installed through the guarded skills "
            "chokepoint. Empty by default.",
        ),
    )
    fingerprint_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Project fingerprinting",
            "Let the zero-LLM fingerprint scanner PROPOSE matching packs for a project. "
            "It only ever proposes — never auto-installs. Off stops scanning.",
        ),
    )


@dataclass
class LegibilityConfig:
    """Platform-legibility features.

    Two independent, user-facing toggles. ``discover_tips`` gates the dashboard
    "Discover" section and the Discover hub — a curated, propose-don't-write
    tour of the system that never enables anything on its own. ``context_adapters``
    gates writing routed-context adapter files (CLAUDE.md/AGENTS.md/.cursorrules)
    into an opted-in project's bound workspace — off by default because it
    writes into user project dirs.
    """

    discover_tips: bool = field(
        default=True,
        metadata=_meta(
            "Discover tips",
            "Show the Discover section on the dashboard and the Discover hub — a "
            "curated tour of the parts of PersonalClaw you haven't tried yet, each a "
            "deep link into the feature. It only points; it never enables anything.",
        ),
    )
    context_adapters: bool = field(
        default=False,
        metadata=_meta(
            "Context Adapters",
            "When on, PersonalClaw renders routed-context adapter files "
            "(CLAUDE.md / AGENTS.md / .cursorrules) into each opted-in project's "
            "bound workspace directory, fenced by PCLAW markers. Off by default — "
            "it writes files into your project directories.",
        ),
    )


@dataclass
class MemoryConfig:
    semantic_confidence_threshold: float = field(
        default=0.8,
        metadata=_meta(
            "Learned-fact confidence",
            "How confident an automatically learned fact must be before memory keeps it "
            "(0-1). Facts you add yourself are always kept.",
        ),
    )
    episodic_dedup_threshold: float = field(
        default=0.88,
        metadata=_meta(
            "Episodic Dedup Threshold",
            "Similarity threshold for deduplicating episodic memories.",
        ),
    )
    episodic_max_results: int = field(
        default=8,
        metadata=_meta("Episodic Max Results", "Maximum episodic memory results per query."),
    )
    episodic_max_count: int = field(
        default=10_000,
        metadata=_meta("Episodic Max Count", "Maximum total episodic memories stored."),
    )
    semantic_keys: list[str] = field(
        default_factory=list,
        metadata=_meta("Semantic Keys", "Keys to index for semantic search."),
    )
    l1_manifest: bool = field(
        default=True,
        metadata=_meta(
            "L1 Memory Manifest",
            "Inject only a small always-on manifest of your most-recalled facts; "
            "the agent pulls deeper memory on demand via the memory_recall tool. "
            "Off = inject full semantic + episodic memory every turn (legacy).",
        ),
    )
    active_recall: bool = field(
        default=True,
        metadata=_meta(
            "Active Recall",
            "On an interactive turn, surface query-relevant memory just before the "
            "reply (grounding it at the natural moment) — bounded by a timeout + "
            "circuit breaker. Skipped for temporary and headless turns; an incognito "
            "turn recalls by keyword, without the embedding model.",
        ),
    )
    proactive_commitments: bool = field(
        default=False,
        metadata=_meta(
            "Proactive Check-ins (experimental)",
            "Let the agent infer future check-ins from conversation ('you said the "
            "migration ships Friday — I'll check Monday') and deliver ONE natural "
            "reminder per window via the heartbeat. OFF by default: a wrong check-in "
            "is intrusive, so this is opt-in. High-confidence only; capped per day; "
            "scoped to the exact agent + channel; one-tap dismiss.",
        ),
    )
    proactive_commitments_max_per_day: int = field(
        default=3,
        metadata=_meta(
            "Proactive Check-ins — Daily Cap",
            "Hard maximum active proactive check-ins per agent per day.",
        ),
    )
    active_recall_timeout_ms: int = field(
        default=1500,
        metadata=_meta(
            "Active Recall Timeout (ms)",
            "Hard budget for the pre-reply recall step; on timeout the turn "
            "proceeds without it (and the circuit breaker trips after repeats).",
        ),
    )
    auto_promote_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Auto-Promote Memory",
            "Periodically promote repeated episodic memories into durable semantic "
            "facts (the self-learning loop), unattended — guarded by a per-run cap "
            "+ a min-interval + single-flight. Off = promotion only via the button.",
        ),
    )
    auto_promote_every_n: int = field(
        default=10,
        metadata=_meta(
            "Auto-Promote Every N Consolidations",
            "Run promotion after every Nth history consolidation (lower = more "
            "frequent). Combined with the min-interval guard.",
        ),
    )
    auto_promote_max_per_run: int = field(
        default=5,
        metadata=_meta(
            "Auto-Promote Max Per Run",
            "Cap on clusters promoted in a single autonomous run (anti-runaway).",
        ),
    )
    history_idle_hours: float = field(
        default=3.0,
        metadata=_meta(
            "History Idle Hours",
            "Hours of inactivity before history consolidation.",
        ),
    )
    history_max_days: int = field(
        default=365,
        metadata=_meta("History Max Days", "Maximum days of history to retain."),
    )
    migrated: bool = field(
        default=False,
        metadata=_meta("Migrated", "Whether memory has been migrated to vector store."),
    )
    vault_mode: str = field(
        default="off",
        metadata=_meta(
            "Memory Vault (Obsidian)",
            "off = no vault. mirror = write memory out as a browsable markdown vault "
            "(Obsidian-compatible: YAML frontmatter + [[wikilinks]] + graph view), "
            "regenerated from the store and never read back. two_way = also read your "
            "edits back into memory on the next sync — a page you change wins over the "
            "stored value, and a page the sync cannot parse is left untouched and "
            "reported in Memory → Health rather than overwritten.",
        ),
    )
    vault_path: str = field(
        default="memory-vault",
        metadata=_meta(
            "Vault Path",
            "Where the markdown vault is written. Relative paths resolve under "
            "the PersonalClaw config dir (~/.personalclaw); absolute paths are used as-is.",
        ),
    )
    graph_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Entity Graph",
            "Link memories to the people, projects and tools they mention, so "
            "'what do I know about X?' can be answered by following links instead "
            "of hoping similarity search finds everything. Matching is exact-name "
            "and costs no tokens or LLM calls. Off = every graph surface falls back "
            "to today's search behavior.",
        ),
    )
    push_context: bool = field(
        default=False,
        metadata=_meta(
            "Volunteer Related Memory",
            "When a message mentions someone or something the entity graph knows, "
            "offer up to 3 linked memories for that turn — even when they share no "
            "words with what you typed. Costs no tokens or LLM calls beyond the small "
            "block it adds. Off by default because it puts context in front of the "
            "model you didn't ask for; the Health tab reports how often what it "
            "volunteered actually got used.",
        ),
    )
    push_min_confidence: float = field(
        default=0.7,
        metadata=_meta(
            "Volunteer Confidence",
            "How sure the match must be before memory is volunteered. Higher = only "
            "explicit aliases and exact names; lower also admits looser matches "
            "(more offered, more of it irrelevant).",
        ),
    )
    graph_topology_in_context: bool = field(
        default=False,
        metadata=_meta(
            "Topology Orientation Block",
            "At the start of a new session, add a tiny map of the neighbourhoods in "
            "your memory graph ('people around project X', 'the tools cluster') so the "
            "assistant knows which areas exist before it searches. Off by default: it "
            "spends a little context on every new session, and it says nothing useful "
            "until the graph has enough links to form distinct groups.",
        ),
    )
    slot_size_cap: int = field(
        # MUST equal `memory_slots.SLOTS_BLOCK_MAX_CHARS`. Spelled as a literal because
        # config.loader is imported by nearly everything and must not pull the memory
        # subsystem in at import time; `test_memory_slots_config.py` asserts they agree, so
        # the two cannot drift silently.
        default=1400,
        metadata=_meta(
            "Slots Budget (characters)",
            "How much of every session's context the always-injected Slots block may "
            "cost. Slots are the registers read on every session regardless of what you "
            "asked (persona, preferences, pending items…), so this is a spend you pay "
            "constantly: raising it buys the assistant more standing context, lowering it "
            "truncates the block. Clamped to 200-4000 — the per-slot caps that decide "
            "which individual register is full are fixed in code, not here.",
        ),
    )
    holder_attribution: bool = field(
        default=False,
        metadata=_meta(
            "Attribute Claims to Who Said Them",
            "Record WHOSE claim a memory is (you, the assistant, a named person, or an "
            "outside source) instead of storing everything as plain fact, and render it "
            "that way in context ('Alex believes…'). Second-hand claims are capped "
            "lower, and a lower-authority claim can never retire something you said. "
            "Off by default — with it off, every memory is stored unattributed exactly "
            "as before.",
        ),
    )


@dataclass
class DashboardConfig:
    url: str = field(
        default="",
        metadata=_meta(
            "Dashboard URL",
            "Public URL for the dashboard (used in links delivered to external channels).",
        ),
    )
    public_url: str = field(
        default="",
        metadata=_meta(
            "Public URL",
            "Set this ONLY if you reach this dashboard from the internet through a "
            "TLS-terminating tunnel or reverse proxy (e.g. https://pc.example.com). It "
            "hardens the session cookie (Secure), allows wss:// to that host, and is a "
            "precondition for trusting proxy headers. Distinct from Dashboard URL, which "
            "is only used for links.",
        ),
    )
    trusted_proxies: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Trusted Proxies",
            "Addresses or CIDR blocks of the proxy/tunnel in front of this gateway. "
            "X-Real-IP is honored ONLY from these peers — anyone else can forge it. "
            "Empty (the default) trusts none. No other forwarded header is read: "
            "X-Forwarded-For and X-Forwarded-Proto are ignored everywhere.",
        ),
    )
    restore_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Restore Sessions",
            "Re-open recently active sessions on startup.",
        ),
    )
    restore_window_minutes: int = field(
        default=30,
        metadata=_meta(
            "Restore Window Minutes",
            "Time window (minutes) for session restoration (0-1440). 0 = restore all.",
        ),
    )
    user_name: str = field(
        default="",
        metadata=_meta(
            "Operator Name",
            "How the system addresses the operator. Set during first-run onboarding; "
            "instance-level (single-user, self-hosted) so it follows the user across "
            "browsers/machines. Empty = onboarding not yet completed.",
        ),
    )
    username: str = field(
        default="",
        metadata=_meta(
            "Username",
            "Short attribution handle stamped onto records you create (tasks, "
            "comments, memories) — lowercase letters, digits, '-' and '_'. It is a "
            "label, NOT a credential: nothing authenticates or authorizes against "
            "it. Suggested from your operator name at first run. Renaming affects "
            "future writes only; existing records keep the name they were written "
            "with. Empty = writes carry no attribution (the default behavior).",
        ),
    )
    merge_queued_messages: bool = field(
        default=False,
        metadata=_meta(
            "Merge Queued Messages",
            "Concatenate follow-up messages while the agent is busy instead of queueing them separately.",  # noqa: E501
        ),
    )
    auto_tag_sessions: bool = field(
        default=True,
        metadata=_meta(
            "Auto-Tag Sessions",
            "When a chat's title is auto-generated, also propose and assign tags in the "
            "same pass — existing tags where they fit, at most 1-2 new ones otherwise. "
            "Never touches chats you've already tagged, or incognito/temporary chats.",
        ),
    )
    mcp_probe_timeout_secs: int = field(
        default=15,
        metadata=_meta(
            "MCP Probe Timeout",
            "Seconds to wait for MCP server handshake during probe (5-120).",
        ),
    )
    widget_density: str = field(
        default="more",
        metadata=_meta(
            "Widget Density",
            "How aggressively the agent uses inline widgets. "
            "'more' encourages widgets for any visual content; "
            "'less' limits to only when markdown is clearly insufficient.",
            enum=["more", "less"],
        ),
    )
    # Message display preferences. Server-stored (not browser localStorage) so the
    # chat surface behaves identically across the operator's browsers/machines.
    send_on_enter: bool = field(
        default=True,
        metadata=_meta(
            "Send on Enter",
            "Enter sends the message (Shift+Enter for newline). When off, Enter "
            "inserts a newline and Cmd/Ctrl+Enter sends.",
        ),
    )
    show_timestamps: bool = field(
        default=False,
        metadata=_meta("Show Timestamps", "Display a timestamp on each chat message."),
    )
    show_thinking_inline: bool = field(
        default=False,
        metadata=_meta(
            "Show Thinking Inline",
            "Show intermediate reasoning between tool calls instead of collapsing it.",
        ),
    )
    simplified_tool_names: bool = field(
        default=False,
        metadata=_meta(
            "Simplified Tool Names",
            "Inline tool pills show a simplified purpose instead of the exact command.",
        ),
    )
    followup_chips: bool = field(
        default=True,
        metadata=_meta(
            "Follow-up suggestions",
            "After each reply, show 2-3 suggested next messages (one small background model "
            "call; never blocks the turn). Skipped for temporary/incognito chats; silent when "
            "no model is bound.",
        ),
    )
    keep_question_in_view: bool = field(
        default=False,
        metadata=_meta(
            "Keep my question in view",
            "While a reply taller than the window streams, pin a one-line banner with your "
            "latest question at the top of the conversation. Clicking it scrolls back to the "
            "question; it leaves once the reply settles or the question is back in view.",
        ),
    )
    offer_check_work: bool = field(
        default=True,
        metadata=_meta(
            "Offer 'Check this work'",
            "After a turn that claims a multi-step task is complete (3+ tool calls plus "
            "completion language), offer a 'Check this work' chip beside the follow-up "
            "suggestions. The chip only OFFERS — check-work runs when you click it, "
            "never automatically, so the cost and latency stay yours to spend.",
        ),
    )
    stream_reveal: str = field(
        default="smooth",
        metadata=_meta(
            "Streaming text reveal",
            "smooth: steady word-by-word reveal decoupled from network chunks (never lags). "
            "immediate: render each chunk the instant it arrives.",
            enum=["smooth", "immediate"],
        ),
    )
    auto_open_browser: bool = field(
        default=True,
        metadata=_meta(
            "Auto Open Browser",
            "Open the dashboard in the default browser when the gateway is started at a "
            "terminal. A service, a container or a restart never opens one.",
        ),
    )
    screen_share_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Screen Sharing in Chat",
            "Master opt-in for the composer's 'Share screen' control. "
            "With it on, a chat turn can carry ONE frame of a screen or window "
            "you explicitly picked in the browser's own share dialog. The picture goes to "
            "the chat's model or, if that one can't take images, to the model set for images in "
            "Settings, which describes it in words for the chat (or to a fallback of either, or "
            "else the default chat model). Each may be another provider's. The picture is held "
            "in memory, and a description stays with the open chat. While a turn of this chat "
            "waits for your approval, the picture or the description is saved on the computer "
            "PersonalClaw runs on until that wait ends, and a snapshot, backup or export made in "
            "that time keeps it. "
            "OFF by default — with it off the control is "
            "hidden AND the server refuses any frame, so nothing can share your "
            "screen by asking nicely.",
        ),
    )
    document_editing: bool = field(
        default=False,
        metadata=_meta(
            "Edit Documents in Place",
            "Open a generated Word document in an editor instead of download-only. A save "
            "RE-RENDERS the file, so constructs the model cannot hold are lost — the editor "
            "names them before the first edit and again at save, and the previous version is "
            "one revert away. OFF by default, and enforced server-side too.",
        ),
    )
    terminal: dict = field(
        default_factory=lambda: {"enabled": True},
        metadata=_meta(
            "Terminal",
            "Terminal panel configuration. Enabled by default (powers the CLI "
            "panel + per-provider Sign-in terminal); set enabled=false to hide.",
        ),
    )


@dataclass
class AgentProfile:
    provider: str = field(
        default="",
        metadata=_meta(
            "Provider",
            "Agent runtime backend: 'native' (in-process loop, governed by "
            "Settings → Models & Providers → Models) or 'acp:<cli>' (external CLI). "
            "Empty inherits the global agent.provider default.",
        ),
    )
    provider_agent: str = field(
        default="",
        metadata=_meta("Provider Agent", "ACP provider agent name (modeId for session/set_mode)."),
    )
    acp_mode: str = field(
        default="",
        metadata=_meta(
            "ACP Mode",
            "ACP permission/operating mode for adapters that expose one "
            "(claude-code/codex: default, acceptEdits, plan, dontAsk, "
            "bypassPermissions; set via session/set_config_option). Distinct from "
            "Approval Mode (the host gate). A mode that lets the CLI approve its own "
            "calls is sent as default instead, except on an Unattended loop whose owner "
            "let its CLI approve its own calls. Empty asks the adapter for default; "
            "ignored by runtimes with no separate mode axis (the default dialect).",
        ),
    )

    default_dir: str = field(
        default="",
        metadata=_meta(
            "Default Directory",
            "Optional working directory this agent opens in. Empty inherits the "
            "workspace root. Overridable per-session.",
        ),
    )
    memory_store: str = field(
        default="",
        metadata=_meta(
            "Memory Store",
            "Optional memory provider for this agent. Empty uses the filesystem "
            "fallback scoped by working directory.",
        ),
    )
    description: str = field(
        default="",
        metadata=_meta("Description", "Human-readable agent description."),
    )
    system_prompt: str = field(
        default="",
        metadata=_meta("System Prompt", "System prompt injected at session start for this agent."),
    )
    voice: str = field(
        default="",
        metadata=_meta(
            "Voice",
            "WHO the agent is — tone, opinions, bluntness, persona — kept separate "
            "from the operating rules (System Prompt) and injected high-priority so "
            "personality survives long prompts.",
        ),
    )
    reply_style: str = field(
        default="",
        metadata=_meta(
            "Reply Style",
            "How this agent writes its replies: a bundled style ('plain', 'terse', "
            "'conversational'), one of your own ('own:<name>') or an app's ('<app>:<name>'), "
            "'default' for no style instruction, or empty to follow Agent defaults. Travels "
            "with the agent into every conversation that binds it; a conversation can choose "
            "its own from the composer. Distinct from Voice (WHO the agent is) and from voice "
            "profiles (speech). Never changes facts, caveats or refusals.",
        ),
    )
    model: str = field(
        default="",
        metadata=_meta("Model", "Default model for this agent. Overridable per-chat."),
    )
    approval_mode: str = field(
        default="",
        metadata=_meta(
            "Approval Mode", "Tool approval mode: auto, interactive, or empty (inherit global)."
        ),
    )
    skills: list = field(
        default_factory=list,
        metadata=_meta("Skills", "List of skill names loaded for this agent."),
    )
    tools: list = field(
        default_factory=list,
        metadata=_meta(
            "Tools",
            "The tools this agent may use: names as the Tools page lists them, or patterns over "
            "the whole name (*, ?, [...]). Empty is every tool. PersonalClaw's own agent shows "
            "its model only these and refuses a call to any other; an agent CLI runs its own "
            "tools and is not held to the list.",
        ),
    )
    triggers: list = field(
        default_factory=list,
        metadata=_meta(
            "Triggers",
            "Referenced lifecycle-trigger IDs. A lifecycle trigger fires ONLY for "
            "agents that list it here — there is no global firing. Empty = no "
            "triggers for this agent.",
        ),
    )
    source: str = field(
        default="personalclaw",
        metadata=_meta("Source", "Agent origin: personalclaw, marketplace, or builtin."),
    )
    # Agent routing — suggest-first specialist routing metadata.
    # Both optional; empty = "not a routing candidate" (opt-in per agent, zero
    # behavior change for existing agents).
    specialty: str = field(
        default="",
        metadata=_meta(
            "Specialty",
            "One line: what this agent is the specialist for. Drives the routing "
            "suggestion's embedding match. Empty = never suggested.",
        ),
    )
    route_hints: str = field(
        default="",
        metadata=_meta(
            "Routing Hints",
            "Comma-separated example utterances / trigger phrases that should route "
            "to this agent (the same authoring vocabulary as workflow match text).",
        ),
    )


@dataclass
class MemoryStoreConfig:
    description: str = field(
        default="",
        metadata=_meta("Description", "Human-readable purpose of this memory store."),
    )


@dataclass
class SkillsConfig:
    max_triggered: int = field(
        default=3,
        metadata=_meta("Max Triggered", "Maximum number of skills to load per message (≥1)."),
    )
    # ── Auto skill creation ──
    # All fields default to OFF so upgrades are zero-impact. Enable via
    # ``personalclaw config set skills.auto_create_from_sessions true`` or the
    # dashboard Settings → Skills panel (future).
    auto_create_from_sessions: bool = field(
        default=False,
        metadata=_meta(
            "Auto-Create Skills",
            "When true, analyze each session after completion and synthesize a reusable "
            "SKILL.md when a non-trivial multi-step procedure is detected. Generated "
            "skills live under skills/auto/ so they never collide with hand-authored "
            "skills. Disabled by default.",
        ),
    )
    auto_refine_on_deviation: bool = field(
        default=False,
        metadata=_meta(
            "Auto-Refine Skills",
            "When true, update an existing auto-created skill if the agent succeeds "
            "via a different tool sequence than documented. Requires "
            "auto_create_from_sessions. Disabled by default.",
        ),
    )
    auto_min_tool_calls: int = field(
        default=5,
        metadata=_meta(
            "Auto Min Tool Calls",
            "Minimum tool calls in a session for it to qualify for skill extraction "
            "(≥2). Lower values produce more skills but reduce quality.",
        ),
    )
    auto_similarity_threshold: float = field(
        default=0.85,
        metadata=_meta(
            "Auto Similarity Threshold",
            "Skip creation when an existing skill's description has keyword overlap "
            "≥ this fraction with the synthesized description (0.0-1.0). Prevents "
            "near-duplicate skills.",
        ),
    )
    progressive_disclosure_threshold: int = field(
        default=2,
        metadata=_meta(
            "Progressive Disclosure Threshold",
            "When more than this many skills match a turn, inject only their compact "
            "INDEX (name + description) and let the agent pull full bodies on demand "
            "via skill_invoke — instead of inlining every matched body. Token "
            "efficiency at scale; 0 disables (always inline). Capped at "
            "`max_triggered - 1`, because a threshold at or above the number of skills "
            "that can ever be surfaced is a control that cannot fire.",
        ),
    )

    def __post_init__(self) -> None:
        if self.max_triggered < 1:
            logger.warning("max_triggered %d < 1, using 1", self.max_triggered)
            object.__setattr__(self, "max_triggered", 1)
        if self.auto_min_tool_calls < 2:
            logger.warning("auto_min_tool_calls %d < 2, using 2", self.auto_min_tool_calls)
            object.__setattr__(self, "auto_min_tool_calls", 2)
        if not 0.0 <= self.auto_similarity_threshold <= 1.0:
            logger.warning(
                "auto_similarity_threshold %.2f out of range [0.0, 1.0], using 0.85",
                self.auto_similarity_threshold,
            )
            object.__setattr__(self, "auto_similarity_threshold", 0.85)
        if self.auto_refine_on_deviation and not self.auto_create_from_sessions:
            logger.warning(
                "auto_refine_on_deviation requires auto_create_from_sessions; "
                "disabling auto_refine_on_deviation"
            )
            object.__setattr__(self, "auto_refine_on_deviation", False)
        if self.progressive_disclosure_threshold < 0:
            object.__setattr__(self, "progressive_disclosure_threshold", 0)
        # ORDERED against `max_triggered`, not merely bounded (#1783). Both knobs are
        # absolute counts over the same list, and surfacing truncates that list to
        # `max_triggered` (`skills/loader.py`, via `surface_skills(max_skills=…)`) BEFORE
        # `context.py` asks `len(triggered) > progressive_disclosure_threshold`. At the
        # shipped 3 and 8 the question had no reachable `True` answer: the branch was
        # dead code behind a knob, a `_meta` label and a settings row.
        #
        # So the ceiling is `max_triggered - 1` — the largest value the comparison can
        # still exceed — with a floor of 1 so the clamp can never land on 0, which means
        # "disabled" and must stay something the owner chooses rather than something
        # arithmetic picks. 0 in, 0 out: an explicit disable survives untouched.
        if self.progressive_disclosure_threshold:
            ceiling = max(1, self.max_triggered - 1)
            if self.progressive_disclosure_threshold > ceiling:
                logger.warning(
                    "progressive_disclosure_threshold %d is at or above max_triggered %d, "
                    "so the index branch could never fire; using %d",
                    self.progressive_disclosure_threshold,
                    self.max_triggered,
                    ceiling,
                )
                object.__setattr__(self, "progressive_disclosure_threshold", ceiling)


@dataclass
class KnowledgeConfig:
    """Knowledge-store semantics.

    The knobs here all govern how much a synthesis loop is allowed to write and how long
    what it wrote stays trusted. They are config rather than constants because the right
    answer depends on how the owner uses the store: a research-heavy user wants larger
    reports, and someone tracking fast-moving facts wants shorter default expiry.

    Idempotent persist is NOT among them — it is an invariant, not a knob. It used to be
    declared here as `idempotent_persist`, allowlisted for PATCH, and read by nothing
    (#465). Its own help text named the reason it must not be switchable: content-derived
    identity is what stops a retried, resumed or rewound node from writing a second
    near-identical article "that later reads as independent corroboration". Off would
    manufacture that corroboration, and `semantics.decide_write` is deliberately pure so a
    resume cannot behave differently from a first run. So the behaviour stays unconditional
    and the field is gone, rather than being wired into an off-switch for correctness.
    """

    require_citations: bool = field(
        default=True,
        metadata=_meta(
            "Require Citations On Synthesis",
            "Refuse to store a synthesized item (insight, report, overview) with no "
            "citations unless it is explicitly marked unsourced. An unsourced synthesis is "
            "indistinguishable from a confident guess once it is being retrieved as fact.",
        ),
    )
    report_budget_chars: int = field(
        default=40_000,
        metadata=_meta(
            "Report Size Budget",
            "Largest a single `report` knowledge item may be, in characters. Exceeding it "
            "returns a condense-and-retry error rather than failing the run, so the "
            "synthesizing stage can shorten and try again.",
        ),
    )
    default_ttl: str = field(
        default="",
        metadata=_meta(
            "Default Knowledge Expiry",
            "Optional default expiry for newly persisted items (e.g. `30d`, `12h`). Blank "
            "means knowledge does not expire unless a write asks for it. Expiry demotes an "
            "item in retrieval rather than deleting it — a stale fact is still evidence of "
            "what was believed.",
        ),
    )
    max_mentions_per_claim: int = field(
        default=20,
        metadata=_meta(
            "Max Sources Per Claim",
            "How many independent sources a single claim will accumulate before it stops "
            "recording new ones. Confidence saturates long before this; the cap exists so a "
            "high-traffic claim cannot grow its evidence list without bound.",
        ),
    )
    synthesis_window: int = field(
        default=20,
        metadata=_meta(
            "Synthesis Window",
            "How many recent findings a long-running watcher's synthesis stage sees per cycle. "
            "Without a window, cycle 50 carries all 50 cycles of findings and every cycle costs "
            "more than the last — a run that gets slower and more expensive until it hits a "
            "context limit, with nothing indicating why.",
        ),
    )
    embed_batch_size: int = field(
        default=32,
        metadata=_meta(
            "Embedding Batch Size",
            "Chunk texts sent to the embedding provider per call. Higher is faster to import "
            "and cheaper in round trips; if a provider rejects a batch this large, the batch "
            "is split in half automatically rather than failing the import, so a wrong value "
            "costs a few extra calls rather than a broken library.",
        ),
    )
    embed_retry_budget: int = field(
        default=3,
        metadata=_meta(
            "Embedding Retry Budget",
            "Attempts per embedding call before a batch is split (or, for a single chunk, "
            "stored without a vector and logged). Exponential backoff between attempts, so 3 "
            "rides out a rate-limit blip without making a failed import look like a hang.",
        ),
    )
    maintenance_max_staleness_secs: int = field(
        default=900,
        metadata=_meta(
            "Graph Maintenance Staleness Window",
            "How long index work may wait while an import is still running. Graph maintenance "
            "normally waits for the ingest queue to drain, so a bulk import costs ONE pass "
            "instead of one per item — but a pipeline that never drains would starve it "
            "forever, so dirt older than this runs anyway. Lower = fresher graph during long "
            "imports; higher = fewer passes.",
        ),
    )
    similarity_min_score: float = field(
        default=0.55,
        metadata=_meta(
            "Similarity Edge Floor",
            "Minimum cosine similarity for two items to be linked by a similarity edge. Sits "
            "deliberately ABOVE the vector arm's retrieval floor (0.25): a search hit only has "
            "to be worth RANKING against the other hits for one query the user just typed, "
            "while an edge is a standing claim that two items are related — read later, by "
            "someone who never saw the query that justified it. So the edge is the stronger "
            "claim and pays the higher bar. 0.55 rather than a little above 0.25 because "
            "retrieval floors a short QUERY against a passage, where scores compress downward, "
            "while both sides of an edge are full passages: a floor near the retrieval one "
            "connects nearly every pair and the graph becomes a hairball. Lower fills the graph "
            "with near-orthogonal neighbours nobody asked about; higher leaves genuinely "
            "related items unlinked.",
        ),
    )
    similarity_top_k: int = field(
        default=8,
        metadata=_meta(
            "Similarity Edges Per Item",
            "Strongest neighbours kept per item when the pass runs. This is the OUTBOUND "
            "budget for one item, so it bounds the pass's write volume but not an item's total "
            "degree — a popular item still collects inbound edges from every neighbour that "
            "picked it, which is what the degree ceiling is for.",
        ),
    )
    similarity_degree_cap: int = field(
        default=32,
        metadata=_meta(
            "Similarity Degree Ceiling",
            "Hard per-item edge ceiling counting INBOUND edges too. Top-K alone cannot bound "
            "degree: a hub item that everything else finds similar accumulates one inbound "
            "edge per neighbour and no outbound budget of its own ever stops it, so one item "
            "ends up adjacent to the whole store and every traversal through it is a fan-out. "
            "The weakest edges are dropped first when an item reaches the cap. Set it at or "
            "above the top-K, or the cap immediately discards edges the pass just chose.",
        ),
    )
    consolidate_min_cluster: int = field(
        default=5,
        metadata=_meta(
            "Smallest Consolidation Cluster",
            "Fewest related items worth spending one model call to merge. Below about five, a "
            "summary loses more detail than it saves space.",
        ),
    )
    session_brief_max_tokens: int = field(
        default=800,
        metadata=_meta(
            "Session Brief Budget",
            "Token ceiling for the project digest injected at the start of every workflow run in "
            "a project. Small by default because it is paid on EVERY run — a generous budget "
            "becomes a permanent cost nobody attributes to the right feature. Items are dropped "
            "whole when the budget binds, and the brief says how many it left out.",
        ),
    )
    consolidate_min_hours: int = field(
        default=6,
        metadata=_meta(
            "Hours Between Consolidation Passes",
            "Floor between consolidation sweeps. The pass is expensive and its input barely "
            "changes minute to minute, so a tighter cadence pays repeatedly for the same answer.",
        ),
    )
    auto_ingest_artifacts: bool = field(
        default=True,
        metadata=_meta(
            "Index Artifacts For Search",
            "Mirror text artifacts (markdown, HTML, text, JSON, CSV) into search, so something "
            "written into an artifact is found where you look for what you know. They are listed "
            "in your library either way. No model reads or summarizes a mirrored artifact as it "
            "comes in. Your embedding model embeds it for search, and what a search finds can "
            "reach your chat model. If either model is hosted, that text goes to its provider. "
            "Off stops new artifacts being indexed and removes nothing already indexed.",
        ),
    )
    vault_mode: str = field(
        default="off",
        metadata=_meta(
            "Knowledge Vault (Obsidian)",
            "off = knowledge lives only in the database. mirror = also write every item out "
            "as a plain markdown file you can read, grep and back up without PersonalClaw "
            "(YAML frontmatter carrying identity and relations + [[wikilinks]]), regenerated "
            "from the store and never read back. two_way = also read your edits back: a file "
            "you change in a text editor wins, a file you delete is not re-created, and a "
            "file changed on BOTH sides is left exactly as you wrote it and reported instead "
            "of being overwritten. Uses the same projector, page format and conflict rules as "
            "the memory vault.",
        ),
    )
    vault_path: str = field(
        default="knowledge-vault",
        metadata=_meta(
            "Knowledge Vault Path",
            "Where the markdown projection is written. Relative paths resolve under the "
            "PersonalClaw config dir (~/.personalclaw); absolute paths are used as-is.",
        ),
    )
    rerank_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Relevance Reranker",
            "After hybrid retrieval's rank fusion (keyword + graph + vector, RRF-fused), "
            "send the top candidates to the active `reasoning` model for a relevance pass "
            "before returning results. Off by default: RRF fusion already ships and this "
            "is an extra per-query model call on top of it, so the retrieval bench's "
            "`rerank` arm (`personalclaw retrieval-eval`) is how you decide whether it "
            "earns that cost on your own corpus before turning it on. A failed call (no "
            "model bound, timeout, unparseable response) silently keeps the un-reranked "
            "RRF order — this can never break a search.",
        ),
    )
    rerank_candidates: int = field(
        default=20,
        metadata=_meta(
            "Reranker Candidate Window",
            "How many of the fused results the reranker is shown per query (always at "
            "least the requested result limit, whichever is larger). A larger window gives "
            "the reranker more to reorder at the cost of a bigger prompt; a smaller one is "
            "cheaper and faster.",
        ),
    )
    # The chat-injection fetch budget. Declared here because both values were already
    # LIVE — `search-for-context` read `knowledge.fetch_top_n` / `knowledge.fetch_max_tokens`
    # straight out of the raw config.json with module constants as fallbacks, so a
    # hand-edited file changed behaviour while the model, the validation, the `_meta` label
    # and the write path did not exist (#1783). That is the config round-trip contract
    # failing in reverse: not a knob nothing reads, but a reader nothing declares.
    fetch_top_n: int = field(
        default=3,
        metadata=_meta(
            "Knowledge Cards Per Turn",
            "How many retrieved knowledge items chat injection offers as context cards by "
            "default. A per-request `?limit=` still overrides it; this is the value used "
            "when the caller does not say.",
        ),
    )
    fetch_max_tokens: int = field(
        default=4096,
        metadata=_meta(
            "Knowledge Context Budget",
            "Approximate token budget those cards may fill in total, so a single long "
            "article cannot crowd the rest of the turn out of the window. A per-request "
            "`?max_tokens=` overrides it and is clamped to a hard ceiling regardless.",
        ),
    )


@dataclass
class RoutingWeightsConfig:
    """Score weights for the learned routing stage."""

    success: float = field(
        default=0.60,
        metadata=_meta(
            "Success Weight",
            "How much a model's observed success rate counts toward its routing score.",
        ),
    )
    feedback: float = field(
        default=0.40,
        metadata=_meta(
            "Feedback Weight",
            "How much observed output quality (ledger/judge feedback) counts toward a "
            "model's routing score. With no feedback recorded yet, this weight collapses "
            "onto the success rate rather than penalizing an unrated model.",
        ),
    )


@dataclass
class RoutingConfig:
    """Telemetry-driven model routing.

    Routing REORDERS the models a user already bound to a use case; it never invents
    a model or changes what resolution means. ``enabled`` is the master switch and is
    OFF by default: with it off, resolution walks the bound order exactly as it always
    did. Per-use-case mode and pin deliberately live NOT here but in
    ``use_case_settings/{uc}.json`` + ``routing_policy.json`` — they are
    bindings-adjacent state, beside the use case's other behavior settings.
    """

    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Enable Routing",
            "Master switch. When off, every use case resolves in the exact order you "
            "bound its models. Turn it on to let PersonalClaw prefer a local model for "
            "work it handles well and fall back to a cloud model when it can't.",
        ),
    )
    local_timeout_secs: float = field(
        default=20.0,
        metadata=_meta(
            "Local Attempt Timeout (seconds)",
            "How long a local model gets before the call falls back to the next model "
            "you bound. Keeps a slow local model from stalling background work.",
        ),
    )
    min_samples: int = field(
        default=5,
        metadata=_meta(
            "Minimum Samples",
            "How many recorded calls a model needs for a kind of request before its "
            "measured score is allowed to influence order. Below this, the simple "
            "local-first rule stands.",
        ),
    )
    weights: RoutingWeightsConfig = field(
        default_factory=RoutingWeightsConfig,
        metadata=_meta("Score Weights", "How success and quality combine into one score."),
    )
    hysteresis: float = field(
        default=0.05,
        metadata=_meta(
            "Hysteresis Margin",
            "How much better a model's score must be before the order actually changes. "
            "Prevents routing flip-flopping between two near-equal models.",
        ),
    )
    cloud_quality_margin: float = field(
        default=0.10,
        metadata=_meta(
            "Cloud Quality Margin",
            "How much better a cloud model must score than a local one to be tried "
            "first. Free and private wins ties.",
        ),
    )
    energy_sampling: bool = field(
        default=False,
        metadata=_meta(
            "Energy Sampling",
            "Record a rough energy estimate for local calls, so local cost is visible "
            "as something other than $0.",
        ),
    )
    reproposal_cooldown_days: int = field(
        default=14,
        metadata=_meta(
            "Re-proposal Cooldown (days)",
            "After you reject a routing suggestion, how long before the same change "
            "may be suggested again.",
        ),
    )


@dataclass
class RemediationConfig:
    """Health-scored self-remediation engine tuning.

    The engine runs as one heartbeat-driven maintenance job. ``enabled`` is guard-class
    only in the sense that disabling it restores today's heartbeat maintenance (kept
    callable), so it defaults ON but is a plain toggle. The caps are the stopping
    conditions: reach ``target_score`` or spend ``max_cost_usd`` (per run), whichever
    first. Cadence adapts: healthy → ``idle_minutes_healthy`` between runs, degraded →
    ``tick_minutes_degraded``.
    """

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Remediation Engine",
            "Run the health-scored maintenance engine (FTS/embedding re-index, orphan "
            "prune, skill aging) as one background job. Disabling it falls back to the "
            "legacy per-tick heartbeat maintenance.",
        ),
    )
    target_score: int = field(
        default=90,
        metadata=_meta(
            "Target Health Score",
            "The engine stops a run once the health score reaches this (0-100).",
        ),
    )
    max_cost_usd: float = field(
        default=1.0,
        metadata=_meta(
            "Max Cost / Run",
            "Dollar ceiling for judgment-lane (model-touching) remediation work in one "
            "run. Deterministic jobs (re-index, prune) are free and never blocked.",
        ),
    )
    idle_minutes_healthy: int = field(
        default=60,
        metadata=_meta("Idle Cadence (healthy)", "Minutes between runs when healthy (score ≥95)."),
    )
    tick_minutes_degraded: int = field(
        default=5,
        metadata=_meta("Tick Cadence (degraded)", "Minutes between runs when degraded."),
    )


@dataclass
class ResilienceConfig:
    """Platform-resilience knobs.

    Two guard-class switches: the Doctor health surface and the no-model
    degraded-mode indicator. Both are **guard-class** — a missing or unknown value
    parses as ENABLED (fail-safe): a config typo must not silently hide the
    Doctor or the degraded chip, which are the surfaces that make a degraded system
    legible. Plus the platform default mid-turn message policy. The
    remediation-engine sub-config (target-score / max-cost / idle cadence) is the
    ``remediation`` field.
    """

    doctor_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Doctor",
            "Show the Doctor health surface (Settings → Health → Doctor + GET /api/doctor). "
            "Guard-class: a missing/unknown value keeps it ON.",
            guard_class=True,
            safe_values=[True],
        ),
    )
    degraded_indicator: bool = field(
        default=True,
        metadata=_meta(
            "Degraded-Mode Indicator",
            "Show the no-model degraded-mode chip in the shell (and GET "
            "/api/resilience/degraded) when a model-dependent surface is running on its "
            "LLM-free floor. Guard-class: a missing/unknown value keeps it ON.",
            guard_class=True,
            safe_values=[True],
        ),
    )
    mid_turn_policy: str = field(
        default="queue",
        metadata=_meta(
            "Mid-Turn Message Policy",
            "What happens to a follow-up message sent while a turn is still "
            "generating: 'queue' (deliver it next turn — the default, safe behavior), "
            "'steer' (inject it into the answer being written, when the running agent "
            "supports that — otherwise it queues), or 'cancel_and_replace' (cancel the "
            "in-flight answer and start fresh with the new message). Applies to "
            "interactive turns only; unattended work (loops, cron, subagents) always "
            "queues. A per-channel override wins over this platform default.",
            enum=["queue", "steer", "cancel_and_replace"],
        ),
    )
    cancel_replace_min_interval_secs: float = field(
        default=2.0,
        metadata=_meta(
            "Cancel-and-Replace Debounce",
            "Minimum seconds between cancel-and-replace actions on one session, so a "
            "burst of rapid follow-ups produces ONE cancel + the last message (the "
            "intermediate ones coalesce) rather than N cancels.",
        ),
    )
    remediation: RemediationConfig = field(
        default_factory=RemediationConfig,
        metadata=_meta("Remediation Engine", "Health-scored maintenance engine tuning."),
    )


#: The model use cases a workflow tier may name: those a step's own model call (an `infer`
#: step's, a judge gate's) runs on (`llm_helpers.one_shot_use_case`). Chat and Code & tools are
#: not among them: they are the axes a person's own turns run on, and a step's call is not one,
#: so a tier that named either ran on Reasoning. Declared here, next to the fields, and read by
#: the edit allowlist and the load-time schema: a tier cannot be saved as a use case its steps
#: would not run on, and one saved before reads as its tier's default, with a log line naming it.
WORKFLOW_TIER_USE_CASES = ("reasoning", "background", "orchestration", "loops")


@dataclass
class WorkflowsConfig:
    """Workflow engine config.

    The old shape held surfacing knobs (`match_threshold` for the embedding matcher);
    that feature was deleted, and the namespace is reused rather than renamed — a
    clean break. `match_threshold` RETURNS here with a new
    owner: the tiered workflow matcher's T4 embedding tie-breaker
    now reads it as the cosine floor below which an embedding is too weak to unseat a
    keyword tie. It is a real reader this time — not the inert knob it was under the old
    SOP feature — so the field is live and wired through all four config points.
    `enabled` keeps its meaning as the feature kill-switch; the engine's own keys
    (the per-lane `max_concurrent_*_nodes` caps, model_tiers, retention.*) are each
    wired through all four config points.

    There is deliberately NO bare `max_concurrent_nodes` total. It was declared here with a
    `_meta` promising "total node slots per run, partitioned across typed lanes", and nothing
    ever partitioned it: `lane_caps()` reads the two per-lane fields plus an unmetered
    `compute`, and those per-lane fields ARE the live contract. Keeping a second knob over the
    same quantity — one honoured, one ignored — is what #465 measured as an inert allowlisted
    path, so the total is gone rather than re-derived on top of the caps that already work."""

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Enabled",
            "Master switch for the workflow engine. Turning it off stops new runs "
            "from starting without touching stored definitions.",
        ),
    )
    self_schedule_max_outstanding: int = field(
        default=20,
        metadata=_meta(
            "Self-Scheduled Tasks — Max Outstanding",
            "How many enabled automations the agent may hold at once via set_onetime_task / "
            "set_recurring_task. The bound exists because a self-scheduling agent can create "
            "work faster than it retires it: each task it parks wakes it again later, and an "
            "unbounded fan-out of clocks is how a helpful loop becomes a runaway one. Counted "
            "over ENABLED agent-created automations, so pausing one frees a slot without "
            "deleting it.",
        ),
    )
    default_node_timeout_total_secs: int = field(
        default=900,
        metadata=_meta(
            "Node Timeout — Total",
            "Wall-clock cap for one node, in seconds. 0 disables it.",
        ),
    )
    default_node_timeout_stall_secs: int = field(
        default=300,
        metadata=_meta(
            "Node Timeout — Stall",
            "Kill a node after this many seconds with NO progress, even when it is "
            "under the total cap. Progress events reset the clock, so a slow-but-"
            "working node survives while a wedged one does not.",
        ),
    )
    retention_per_def: int = field(
        default=100,
        metadata=_meta(
            "Runs Kept Per Workflow",
            "Oldest runs beyond this are pruned. Matches the per-job cap schedules use.",
        ),
    )
    max_concurrent_llm_nodes: int = field(
        default=4,
        metadata=_meta(
            "Lane Cap — Model Calls",
            "How many model-backed nodes (stage/infer) may run at once in one workflow.",
        ),
    )
    max_concurrent_io_nodes: int = field(
        default=2,
        metadata=_meta(
            "Lane Cap — Actions",
            "How many action nodes may run at once. Kept low on purpose: a fan-out over "
            "minutes-long local-model actions would otherwise starve the run's model "
            "calls behind it.",
        ),
    )
    model_tier_reasoning: str = field(
        default="reasoning",
        metadata=_meta(
            "Model Tier — Reasoning",
            "Which model use case a node asking for the `reasoning` tier resolves to. "
            "Templates name an intent, never a model, so they stay portable. A tier picks the "
            "model of a step that makes its own call (an `infer` step, a judge gate); a `stage` "
            "step's agent runs on `orchestration`, or on the model the step names.",
            enum=list(WORKFLOW_TIER_USE_CASES),
        ),
    )
    model_tier_standard: str = field(
        default="orchestration",
        metadata=_meta(
            "Model Tier — Standard",
            "Use case for the `standard` tier. Distinct from `fast` on purpose: if both "
            "collapsed to one use case the three tiers would be decorative, and a node "
            "asking for a mid-capability model would silently get the cheapest one.",
            enum=list(WORKFLOW_TIER_USE_CASES),
        ),
    )
    model_tier_fast: str = field(
        default="background",
        metadata=_meta(
            "Model Tier — Fast",
            "Use case for the `fast` tier.",
            enum=list(WORKFLOW_TIER_USE_CASES),
        ),
    )
    # The tiered matcher's T4 embedding tie-break floor. A cosine below this is too weak
    # to unseat a deterministic keyword tie — the demotion is that a cosine number no longer decides
    # everything, so a weak one does not either. Live-editable: it is the dial a user turns when the
    # matcher is composing too readily (raise it) or ignoring a genuine semantic near-match (lower
    # it), which is exactly the kind of tuning done while watching, not after a restart.
    match_threshold: float = field(
        default=0.62,
        metadata=_meta(
            "Template Match Threshold",
            "How confident the embedding tie-breaker must be to override a keyword tie when two "
            "templates score alike (0-1). Higher composes more readily; lower lets a semantic "
            "near-match win. Only consulted on a tie — keyword matches always decide first.",
        ),
    )
    # Four fields, each wired through all four points.
    surface_mode_default: str = field(
        default="off",
        metadata=_meta(
            "New Workflow Surfacing",
            "What a NEWLY authored workflow does before you opt it in: `off` never surfaces "
            "itself (explicit /workflow always works), `passive` injects its guidance, `suggest` "
            "may propose running itself. Defaults to off — auto-trigger-by-default is the mistake "
            "that made pasted content fire workflows.",
            choices=["off", "passive", "suggest"],
        ),
    )
    max_materialized_per_foreach: int = field(
        default=20,
        metadata=_meta(
            "Task Fan-Out Cap",
            "The most Tasks one foreach node may put on your board. A 200-item fan-out would "
            "otherwise bury every other task; the run still executes all items — only the board "
            "rows are capped, and the run reports what it withheld.",
        ),
    )
    confirmation_ttl_secs: int = field(
        default=7 * 24 * 3600,
        metadata=_meta(
            "Approval Lifetime",
            "How long a pending approval stays live. A week, because the realistic case is being "
            "away — a gate expiring overnight turns travel into lost work. 0 means never expires. "
            "A destructive confirmation auto-REJECTS on expiry; an ordinary one keeps waiting.",
        ),
    )
    lease_ttl_secs: int = field(
        default=900,
        metadata=_meta(
            "Task Claim Lifetime",
            "How long a session's exclusive claim on a task lasts before another may take it. "
            "Deliberately short: a worker that needs longer renews, which proves it is alive, "
            "whereas a long lease only delays discovering that it is not. Capped at one hour.",
        ),
    )
    default_quiet_windows: str = field(
        default="",
        metadata=_meta(
            "Default Quiet Hours",
            "A quiet window applied to new automations that do not set their own, as "
            "`HH:MM-HH:MM` (e.g. `22:00-08:00`). Empty means no default — an automation you "
            "created deliberately should run when you told it to, so this only fills a gap you "
            "left. A window may wrap midnight. Per-trigger settings always win.",
        ),
    )
    duty_gate_default: str = field(
        default="",
        metadata=_meta(
            "Default Duty Gate",
            "The is-the-user-on-duty check applied to new automations that name none. Empty "
            "means no gate. `manual` is the built-in on/off toggle; apps can supply others (a "
            "calendar, for instance). The gate always fails OPEN — if it cannot answer, the "
            "automation still fires, so a broken calendar app can never silence everything.",
        ),
    )
    workspace_default_mode: str = field(
        default="scratch",
        metadata=_meta(
            "Default Workspace Mode",
            "Where a run works when its template declares no `workspace.mode`: `scratch` (a "
            "per-run directory), `worktree` (a git worktree of the project's workspace) or "
            "`in_place` (the real tree, no isolation). A template's own declaration always "
            "wins. `scratch` is the default because being wrong about isolation should cost a "
            "copy, not the original — and `in_place` is deliberately never the default, since "
            "that is the mode in which a destructive step runs against real state.",
        ),
    )
    workspace_teardown_on_expiry: bool = field(
        default=True,
        metadata=_meta(
            "Run Teardown Before Deletion",
            "Run a workspace's declared `teardown` command before its directory is deleted by "
            "retention or an explicit delete. On, because teardown's whole job is to stop "
            "services and sync work out while the directory still exists — turning it off "
            "leaves a `docker compose` up after the run that started it is gone.",
        ),
    )

    def lane_caps(self) -> dict[str, int]:
        """Per-lane admission caps for the frontier. `compute` is unmetered —
        a transform is microseconds of pure data reshaping, so capping it adds only
        latency."""
        return {
            "llm": self.max_concurrent_llm_nodes,
            "io": self.max_concurrent_io_nodes,
            "compute": 64,
        }

    def model_tiers(self) -> dict[str, str]:
        """The tier → use-case slot map."""
        return {
            "reasoning": self.model_tier_reasoning,
            "standard": self.model_tier_standard,
            "fast": self.model_tier_fast,
        }

    def __post_init__(self) -> None:
        # Clamp rather than reject: a nonsensical value from a hand-edited config must
        # not stop the gateway booting, and 0 concurrency would deadlock every run.
        if self.default_node_timeout_total_secs < 0:
            object.__setattr__(self, "default_node_timeout_total_secs", 0)
        if self.default_node_timeout_stall_secs < 0:
            object.__setattr__(self, "default_node_timeout_stall_secs", 0)
        if self.retention_per_def < 1:
            object.__setattr__(self, "retention_per_def", 1)
        if self.max_concurrent_llm_nodes < 1:
            object.__setattr__(self, "max_concurrent_llm_nodes", 1)
        if self.max_concurrent_io_nodes < 1:
            object.__setattr__(self, "max_concurrent_io_nodes", 1)
        # An empty tier mapping would resolve to no use case at all, so fall back to a
        # real axis rather than letting a node fail at dispatch time.
        for name, fallback in (
            ("model_tier_reasoning", "reasoning"),
            ("model_tier_standard", "orchestration"),
            ("model_tier_fast", "background"),
        ):
            if not str(getattr(self, name, "") or "").strip():
                object.__setattr__(self, name, fallback)


def resolve_memory_store_config(
    top_level_memory: dict,
    store_overrides: dict,
) -> dict:
    """Deep-merge store overrides onto top-level memory defaults.

    Merge happens at the raw dict level BEFORE dataclass construction.
    A store that overrides only some keys inherits the rest from the
    top-level config, not from MemoryConfig defaults.
    """
    merged = dict(top_level_memory)
    for key, value in store_overrides.items():
        if key == "description":
            continue  # description is store-only metadata, not a memory setting
        if value != "" and value is not None:
            merged[key] = value
    return merged


@dataclass
class ResolvedBindings:
    """Resolved bindings for a session, from the selected Agent Definition.

    Carries the working dir, memory store, provider agent, AND the agent's
    behavioral fields (approval_mode/triggers) so the runtime honors what the
    Agents UI edits. Its instructions and voice are read by the one reader of them,
    ``agents.instructions.agent_instructions``, which does not answer one agent's
    words for another's name, its tool list by the one reader of that,
    ``agents.tool_list.agent_tools``, which the runtime holds every turn to, and its
    skill list by ``agents.skill_list.agent_skills``, which every turn's context and
    the runtime's skill tools are held to.
    """

    workspace_dir: Path
    memory_store_name: str
    effective_memory_config: dict
    provider_agent: str
    # ACP permission/operating mode (claude-code/codex). Distinct from
    # approval_mode (the host gate). Empty = adapter default; ignored by runtimes
    # with no separate mode axis (the default dialect). Threaded to the acp factory as acp_mode.
    acp_mode: str = ""
    approval_mode: str = ""
    # Referenced lifecycle-trigger IDs: the ONLY triggers that fire for this
    # agent's lifecycle. Empty = nothing fires (the seeded default ships triggers=[]).
    triggers: list = field(default_factory=list)
    # The agent-runtime backend for this agent: "native" | "acp:<cli>" | "acp".
    # Empty resolves to the global default at the bridge; a per-agent provider
    # supersedes the global AgentConfig.provider.
    provider: str = ""


@dataclass
class RoomsConfig:
    """Agent Rooms — a shared transcript several bound agents deliberate in."""

    enabled: bool = field(
        default=False,
        metadata=_meta("Enabled", "Enable Agent Rooms. Off refuses every room route."),
    )
    # The default cap a room inherits when its own round_budget is 0. A room is a
    # multi-agent loop, so an unbounded one spends tokens until the human notices;
    # the budget is the floor under that, and 6 rounds is enough for a real
    # exchange while staying cheap to abandon.
    round_budget: int = field(
        default=6,
        metadata=_meta("Round Budget", "Default agent rounds a room may run before pausing."),
    )
    max_members: int = field(
        default=8,
        metadata=_meta("Max Members", "Most agents one room may hold."),
    )


@dataclass
class InboxConfig:
    """Inbox — reads your messages, drafts replies, presents for approval."""

    #: The built-in drop folder's switch (``inbox_providers.source_catalog``). An installed inbox
    #: app (Mail Inbox, Slack) is polled while its app is enabled, whatever this says.
    enabled: bool = field(
        default=False,
        metadata=_meta(
            "Poll the Drop Folder",
            "Collect the messages a program on this machine drops as JSON files in "
            "inbox/incoming/. Off by default, since anything that can write to this machine can "
            "drop one there. Installed inbox apps are polled while they are enabled.",
        ),
    )
    user_id: str = field(
        default="",
        metadata=_meta("User ID", "Your user ID on the message source (set during setup)."),
    )
    #: Handed to every source's ``poll``; a source that reads it says so (``watches_channels``),
    #: and Settings → Inbox shows the list while one is polled.
    watched_channels: list[str] = field(
        default_factory=list,
        metadata=_meta(
            "Channels to Read",
            "The channels an installed chat app reads into your Inbox, each by its id. A "
            "channel's first read starts after its newest message.",
        ),
    )
    poll_interval_seconds: int = field(
        default=60,
        metadata=_meta("Poll Interval", "Seconds between polls."),
    )
    style_rules: list[str] = field(
        default_factory=list,
        metadata=_meta("Style Rules", "Initial communication style rules for drafting."),
    )
    #: Read before every sorting call (``inbox_sorting.sorting_hold``), so it binds at once.
    sort_messages: bool = field(
        default=True,
        metadata=_meta(
            "Sort New Messages",
            "Have the background model read each new message and sort it into Needs reply, "
            "FYI or Noise, a few messages per call. Off: messages arrive unsorted and nothing "
            "is sent to a model for them.",
        ),
    )
    # NOTE: auto_cleanup_enabled / retention live in the inbox ENTITY settings
    # store (entity_settings/inbox.json via /api/inbox/settings), not here —
    # one store, read by retention maintenance at runtime. Alerting moved OUT
    # of the inbox entirely: it is now a `conditions` block on any
    # notification rule (entity_settings/notification_rules.json), so the same
    # keyword/name-mention escalation works for every kind, not just messages.
    test_mode: bool = field(
        default=False,
        metadata=_meta("Test Mode", "Include own messages in inbox (for testing)."),
    )
    engagement_ranking_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Engagement Ranking",
            "Rank the inbox by how much you engage with each channel/sender (favorites, opens, "
            "replies boost; dismisses lower) on top of recency. Off = pure newest-first.",
        ),
    )
    engagement_half_life_days: float = field(
        default=0.0,
        metadata=_meta(
            "Engagement Half-life (days)",
            "How fast an engagement boost fades (0 = the default ~6.6 days). Lower = more reactive "
            "to recent behavior; higher = longer memory.",
        ),
    )


@dataclass
class ProjectionRuleConfig:
    """A user-taught tool-output projection rule. Output whose
    head matches ``match_regex`` is projected with ``strategy`` (a builtin content type:
    log/diff/json/test/csv/code) — or, when any op field is set (head/tail/keep/skip/
    count), shaped by the declarative ops interpreter instead. Pure data; no user code
    runs."""

    name: str = field(
        default="",
        metadata=_meta("Rule Name", "A short label for this projection rule."),
    )
    match_regex: str = field(
        default="",
        metadata=_meta(
            "Match Regex",
            "Regex matched against the start of a tool's output; a match selects this rule's strategy.",  # noqa: E501
        ),
    )
    strategy: str = field(
        default="log",
        metadata=_meta("Strategy", "The builtin projector to apply (log/diff/json/test/csv/code)."),
    )
    head: int = field(
        default=0,
        metadata=_meta(
            "Keep Head Lines",
            "Keep the first N lines (0 = off). Op — overrides the strategy projector.",
        ),  # noqa: E501
    )
    tail: int = field(
        default=0,
        metadata=_meta(
            "Keep Tail Lines",
            "Keep the last N lines (0 = off). Op — overrides the strategy projector.",
        ),  # noqa: E501
    )
    keep: str = field(
        default="",
        metadata=_meta("Keep Lines Matching", "Keep only lines matching this regex (empty = off)."),
    )
    skip: str = field(
        default="",
        metadata=_meta("Skip Lines Matching", "Drop lines matching this regex (empty = off)."),
    )
    count: str = field(
        default="",
        metadata=_meta(
            "Fold Lines Matching",
            "Fold lines matching this regex into one 'N elided' note (empty = off).",
        ),
    )


@dataclass
class DurabilityConfig:
    """Scheduled backup + retention + drills."""

    auto_backup: bool = field(
        default=True,
        metadata=_meta(
            "Automatic backups",
            "Take a nightly snapshot in the background, so losing work never depends on "
            "remembering to run a backup: the snapshot holds everything, skills, scripts and "
            "uploads included, and it is what a restore brings back. An hourly export of your "
            "records runs too, to review and diff; nothing restores from it. Off means a "
            "snapshot is taken only when you run one.",
        ),
    )
    keep_daily: int = field(
        default=14,
        metadata=_meta(
            "Keep daily snapshots",
            "How many days of nightly snapshots to retain before thinning to " "weeklies.",
        ),
    )
    keep_weekly: int = field(
        default=8,
        metadata=_meta("Keep weekly snapshots", "How many weeks to keep one snapshot each."),
    )
    keep_monthly: int = field(
        default=12,
        metadata=_meta("Keep monthly snapshots", "How many months to keep one snapshot each."),
    )
    restore_drills: bool = field(
        default=True,
        metadata=_meta(
            "Monthly restore drill",
            "Once a month, restore the newest snapshot into a temporary directory "
            "and verify it — a backup nobody has restored is a hope, not a backup. "
            "Never touches live data; reports pass or fail.",
        ),
    )
    # ── time-travel ──
    time_travel: bool = field(
        default=True,
        metadata=_meta(
            "Workspace time travel",
            "Keep a local, minute-by-minute history of the things you and the "
            "assistant edit — configuration, skills, prompts, project context and "
            "the memory notes — so a bad edit is an undo rather than a restore. "
            "The history stays on this machine and is never synced or exported. "
            "Secrets are excluded from it entirely.",
        ),
    )
    # ── sync — off by default; needs a configured transport ──
    sync_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Sync between machines",
            "Keep this PersonalClaw in sync with your other machines through a shared "
            "remote (a git repo or a synced folder). Off by default; turning it on also "
            "requires choosing a sync transport. Sync never overwrites — it merges, and "
            "your local data is always kept.",
        ),
    )
    sync_transport: str = field(
        default="",
        metadata=_meta(
            "Sync transport",
            "Which installed sync transport to use (e.g. git-sync, dir-sync, rsync-sync, "
            "s3-sync). Empty means no transport is chosen yet, so sync stays idle even "
            "if enabled.",
        ),
    )
    sync_stale_after_secs: int = field(
        default=900,
        metadata=_meta(
            "Sync staleness window (seconds)",
            "How long to trust a recent remote check before pulling again. A short "
            "window syncs sooner at the cost of more remote polls; the default (15 "
            "minutes) balances freshness against chattiness.",
        ),
    )
    sync_encrypt: str = field(
        default="auto",
        metadata=_meta(
            "Encrypt synced data",
            "Encrypt everything before it leaves this machine, so a shared bucket or "
            "folder holds unreadable data without your passphrase. 'auto' picks the "
            "right default per transport — on for cloud storage and shared folders, "
            "off for a private git repo, where a readable history is the whole point. "
            "'on' and 'off' override that. Encryption needs a passphrase saved in the "
            "credential store; without one, sync stops rather than sending plain data.",
        ),
    )


@dataclass
class AgentsRoutingConfig:
    """Agent routing — suggest-first specialist routing. Deterministic
    classification (keyword + embedding, no LLM); a non-blocking chip proposes, the
    user consents. Silent auto-routing is explicitly out of scope."""

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "Agent routing suggestions",
            "When a message in a default-agent chat fits an installed specialist, "
            "show a one-click 'route to <agent>?' chip. Off = never suggested.",
        ),
    )
    min_confidence: float = field(
        default=0.62,
        metadata=_meta(
            "Routing confidence",
            "Minimum embedding-match confidence before a routing chip appears.",
        ),
    )
    cooldown_hours: float = field(
        default=24.0,
        metadata=_meta(
            "Routing dismiss cooldown (hours)",
            "After dismissing a suggestion for an agent, suppress it for this long "
            "(three cumulative dismissals mute the agent until you re-enable it).",
        ),
    )


@dataclass
class ToolsConfig:
    """Tool-output handling config. Today: user-teachable projection rules that extend
    the builtin content-type dispatch for large tool outputs."""

    projection_rules: list[ProjectionRuleConfig] = field(
        default_factory=list,
        metadata=_meta(
            "Projection Rules",
            "User-taught rules mapping a tool-output content marker (regex) to a "
            "builtin projection strategy (log/diff/json/test/csv), so a large output "
            "the sniffer would blunt-cut as generic keeps its salient slice instead. "
            "Consulted before the heuristic sniff; a bad regex is skipped.",
        ),
    )
    # Background compression service — the always-on complement
    # to on-demand projection: an idle, at-rest chat is topic-segmented and
    # attention-weighted on the maintenance cadence, so the history the model is handed
    # when it resumes is short. It writes a derived record beside the chat and never the
    # chat itself, which is why it can be on by default. Feature flag (missing = the
    # DEFAULT, not fail-safe-off): a maintenance nicety, not a guard.
    bg_compress_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Background compression",
            "Summarize the older part of idle chats in the background (topic-segmented, "
            "attention-weighted), so the history handed to the model when one is picked up "
            "again opens with a short summary instead of every message. Chats are never "
            "changed: every message stays as you left it. The summary is kept beside the "
            "chat, stops being used the moment a message it covers changes, and is deleted "
            "with the chat. Uses the background model. Incognito/temporary chats are never "
            "summarized.",
        ),
    )
    bg_compress_idle_days: float = field(
        default=7.0,
        metadata=_meta(
            "Background compression idle window",
            "Only summarize chats untouched for at least this many days (at rest — an "
            "active chat is never summarized).",
        ),
    )
    # Dynamic tool-group activation — partition the tool
    # surface by provider so inactive groups cost one catalog line instead of
    # every schema. Off by default: with it off, and for interactive chat even
    # when on, the tool block is byte-identical to having no groups at all.
    groups_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Tool groups",
            "Partition tools into named groups (one per tool provider) that the "
            "agent activates on demand, so unused groups don't spend context on "
            "their schemas. Every tool stays callable by name and searchable via "
            "tool_search — this saves context, it does not restrict capability. "
            "Interactive chat keeps every group active; background/loop/subagent "
            "runs start focused (see the per-surface defaults).",
        ),
    )
    group_defaults: dict[str, list[str]] = field(
        default_factory=dict,
        metadata=_meta(
            "Tool groups per surface",
            'Which tool groups start active per surface, e.g. {"background": '
            '["core", "memory"]}. Keys are session axes (background, loops, '
            'orchestration, chat); "*" means all groups. A surface with no entry '
            "keeps every group active. Overrides the built-in defaults.",
        ),
    )


@dataclass
class CheckpointsConfig:
    """Turn-bound file checkpointing bounds.

    The caps on ``turn_checkpoints``' per-session store: how many turns of pre-edit
    backups to keep, how many megabytes of file bodies, and how big a single body may be
    before it is recorded manifest-only. Guard-class note: these are BOUNDS, not a safety
    control — the secrecy floor (which files are never copied at all) is a code-level
    tuple in ``turn_checkpoints.NEVER_CAPTURE_GLOBS`` with no config field, deliberately,
    so no config edit can widen what the store is allowed to hold."""

    enabled: bool = field(
        default=True,
        metadata=_meta(
            "File Checkpoints",
            "Back up a file's current bytes before the agent's first edit of it in a turn, "
            "with its own file tools or as an agent CLI that asks first, so /rewind-to-turn "
            "can restore it. A shell command's changes, and an agent CLI's edits made without "
            "asking, have no backup: the rewind lists them and leaves them. Filesystem-only: "
            "it never rewinds the conversation. Off means a wrong edit is unrecoverable.",
        ),
    )
    max_mb: int = field(
        default=200,
        metadata=_meta(
            "Checkpoint Store Cap (MB)",
            "Maximum megabytes of backed-up file bodies kept per session. When a new backup "
            "would exceed this, the oldest turns are pruned until it fits. 0 disables the "
            "byte cap (the turn cap still applies).",
        ),
    )
    max_turns: int = field(
        default=50,
        metadata=_meta(
            "Checkpoint Turns Kept",
            "How many recent turns of backups to keep per session. Older turns are pruned, "
            "which makes rewinding past them impossible — the preview says so.",
        ),
    )
    max_file_mb: int = field(
        default=8,
        metadata=_meta(
            "Checkpoint Max File (MB)",
            "A single file larger than this is recorded in the turn manifest but its bytes "
            "are not copied, so a rewind reports it as 'not captured' instead of restoring "
            "it. Keeps one large binary write from consuming the whole store cap. 0 "
            "disables the per-file limit.",
        ),
    )


@dataclass
class VoiceConfig:
    """Hands-free voice-loop knobs.

    Guard-class note: the four booleans are convenience features, not safety
    guards — plain defaults, no fail-safe parsing. Turning one off degrades the
    voice loop's comfort (more echo, code read aloud), never its safety, so a
    config typo must not be second-guessed here.
    """

    confirmation_phrases: list[str] = field(
        default_factory=lambda: list(DEFAULT_CONFIRMATION_PHRASES),
        metadata=_meta(
            "Confirmation Phrases",
            "In hands-free mode a dictated transcript accumulates and is only sent "
            "once one of these phrases ends what you just said, so a half-finished "
            "thought never becomes an executed instruction. Push-to-talk and typed "
            "input ignore this entirely.",
        ),
    )
    exit_phrases: list[str] = field(
        default_factory=lambda: list(DEFAULT_EXIT_PHRASES),
        metadata=_meta(
            "Discard Phrases",
            "Ending what you said in hands-free mode with one of these clears what "
            "you dictated without sending it; hands-free keeps listening.",
        ),
    )
    echo_filter_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Echo Filter",
            "Drop a transcription that shares three consecutive words with what the "
            "assistant just spoke — the speaker bleeding back into the microphone. "
            "Applies only to hands-free requests; the dashboard shows the drop "
            "instead of looking deaf.",
        ),
    )
    duplex_mute_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Mute While Speaking",
            "Suspend the microphone and discard queued audio while a spoken reply "
            "plays. This is what kills most echo; the filter above is the backstop.",
        ),
    )
    clean_for_speech_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Clean Text Before Speaking",
            "Strip code blocks, reduce URLs to their domain and paths to their "
            "filename, and drop CLI flags before synthesis. The chat transcript "
            "always keeps the full text — only the audio is cleaned.",
        ),
    )
    push_to_talk_chord: str = field(
        default=DEFAULT_PUSH_TO_TALK_CHORD,
        metadata=_meta(
            "Push-to-Talk Shortcut",
            "The global shortcut the desktop app binds for push-to-talk: press to "
            "start capturing the microphone, press again to stop and transcribe into "
            "the composer. Needs at least one modifier — a bare key would be taken "
            "from every other app on the machine. The desktop shell is what actually "
            "binds it, so an unusable or already-taken chord is refused there with a "
            "reason rather than failing silently. Ignored in a browser tab, which has "
            "no global shortcuts.",
        ),
    )
    voice_disclaimer_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Voice-Origin Disclaimer",
            "Append a one-line note to a dictated message telling the model the text "
            "came from speech recognition and may be misheard, so it self-corrects on "
            "garbled homophones instead of confidently misreading them.",
        ),
    )
    session_map_audio_enabled: bool = field(
        default=False,
        metadata=_meta(
            "Session Map Reacts to Audio",
            "Let a chat's Session Map move with PersonalClaw's own audio: the reply being read "
            "aloud, audio or video playing in the chat, and the microphone while you dictate or "
            "talk hands-free. It only measures a "
            "microphone you already opened, never opens one itself, and keeps nothing: one "
            "loudness level a frame, read and dropped in the page. With reduced motion it shows "
            "a still Playing or Listening mark instead. Off by default.",
        ),
    )


@dataclass
class UpdatesConfig:
    """Release-based update + release-tracking contract.

    The single block the CLI, container, desktop and the Settings > Updates screen read.
    This block is only the config surface + the legacy backfill; the resolver, the check
    kill-switch, the retirement of pull-from-main and the per-kind apply live elsewhere and
    CONSUME these fields.

    Legacy backfill (``config.validation._fold_legacy_update_flags``, idempotent — a clean
    break under the pre-1.0 banner, NOT a migration file): a home written before this block
    existed carries the old ``auto_update`` bool and ``dashboard.update_dev_mode`` bool. When
    the ``updates`` block does not itself declare a field, ``auto_update=true`` maps to
    ``auto="staged"`` with ``channel="stable"`` (an existing auto-updating git user stops
    riding raw ``main`` and starts riding stable release tags), ``auto_update=false`` maps to
    ``auto="off"``, and ``dashboard.update_dev_mode=true`` maps to ``channel="nightly"``. An
    explicit ``updates`` field always wins over the legacy source.

    It runs in the VALIDATOR, not here, and CONSUMES the old keys rather than reading past
    them: reading them in ``load()`` while the validator's retired-key vocabulary did not
    know them made every load of such a home both migrate correctly and warn
    ``unrecognized top-level keys: auto_update`` — 1144 times in one 2026-09-23 browsing
    session.
    """

    channel: Literal["stable", "beta", "nightly"] = field(
        default="stable",
        metadata=_meta(
            "Update Channel",
            "Which release line this install tracks, chosen by how much churn you can "
            "absorb rather than by version number. 'stable' (default) follows the newest "
            "non-prerelease release — what almost everyone runs. 'beta' follows the newest "
            "release including release candidates, for the next minor early. 'nightly' is "
            "git checkouts only and the ONLY channel that ever tracks the current branch "
            "instead of a release tag — never a default, and it requires a clean tree.",
            enum=["stable", "beta", "nightly"],
        ),
    )
    pin: str = field(
        default="",
        metadata=_meta(
            "Version Pin",
            "Stay on one exact release (e.g. '0.1.3'), overriding the channel: 'update "
            "available' and any apply respect the pin, and a pin that names no published "
            "release offers and installs nothing. Only a release version is accepted — a "
            "version line or range can never match one. Empty (the default) means follow "
            "the channel. This is the rollback story — artifacts are immutable and every "
            "version is kept.",
        ),
    )
    auto: Literal["off", "staged"] = field(
        default="off",
        metadata=_meta(
            "Automatic Updates",
            "'off' (default) is notify-only: an available update raises a notification and "
            "is NEVER applied unattended. 'staged' applies at the next safe point — it holds "
            "while a session or subagent is in flight and lands only on the resolved "
            "channel/pin release tag, never on raw main.",
            enum=["off", "staged"],
        ),
    )
    check_enabled: bool = field(
        default=True,
        metadata=_meta(
            "Automatic Update Checks",
            "Whether PersonalClaw asks GitHub for a new release on its own: when it starts, "
            "then every 'Check Interval Hours'. On is the default. Off, it never checks for "
            "updates on its own; Check now in Settings › Updates, an Update you press and "
            "`personalclaw update` still reach GitHub, each only when you start it.",
        ),
    )
    check_interval_hours: int = field(
        default=12,
        metadata=_meta(
            "Check Interval Hours",
            "How often (in hours) PersonalClaw checks for a new release on its own while "
            "automatic checks are on (1-168). Ignored entirely when 'Automatic Update "
            "Checks' is off.",
        ),
    )
    last_version: str = field(
        default="",
        metadata=_meta(
            "Last Running Version",
            "The version this install ran BEFORE the one running now, so a rollback can "
            "offer 'Roll back to v<last_version>'. Written by the updater at gateway "
            "startup (`self_update.record_running_version`) the first time it sees the "
            "version change — however it changed, including a hand-typed pip upgrade or a "
            "recreated container. Empty until a change has been observed.",
        ),
    )


class ConfigWriteError(RuntimeError):
    """A write to ``config.json`` was refused, and the file is exactly as it was.

    The one type every config writer can catch: an unreadable file
    (:class:`ConfigPreserveError`), a lock another writer held for too long, or a transaction
    opened inside another one (``config.transactions``).
    """


class ConfigPreserveError(ConfigWriteError):
    """A config write could not read the existing config, so it refused to write.

    Raised INSTEAD of silently dropping the top-level blocks that live outside `to_dict()`
    (`providers`, `use_cases`, `slack`, `meta`, …). A caller seeing this should surface it: the
    user's stored provider credentials are intact on disk, and the write simply did not happen.
    Retrying once the file is readable is the correct recovery — writing anyway is what destroyed
    them before.
    """


def read_config_for_merge(path: Path) -> dict[str, Any]:
    """The existing config document, as the base a write merges its unmodeled keys out of.

    🔴 ABSENT IS SAFE TO WRITE OVER; UNREADABLE IS NOT. Merging only preserves a block if the
    existing document was genuinely READ, so a failed read must refuse rather than fall through:
    serialising a base that never saw `providers` deletes it just as surely as serialising the
    model dict did (#951). This read used to be wrapped in `except Exception: pass`, and that
    swallow is what let a permission blip or a concurrent write caught mid-flush delete every
    configured model provider and every stored API key.

    An EMPTY file is `absent` by that rule, not `unreadable`. Zero bytes hold no block a write
    could destroy, and refusing would leave a config truncated by a crashed write or a bare
    `touch` permanently unwritable — a dead end rather than a protection. The refusal exists for
    a file whose CONTENT cannot be known, which is a different thing from a file that has none.

    One reader, because there were two and they disagreed on the exit contract: `AppConfig.save()`
    raised :class:`ConfigPreserveError` while the CLI printed and exited 1 from its own copy. A
    second spelling of "can I safely overwrite this?" is the same class of bug as the two
    hand-written preserve lists this module used to carry.
    """
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigPreserveError(
            f"refusing to write config: {path} exists but could not be read, so the "
            f"unmodeled top-level blocks it holds cannot be preserved ({exc})"
        ) from exc
    if not raw.strip():
        return {}
    try:
        existing = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigPreserveError(
            f"refusing to write config: {path} exists but is not valid JSON, so the "
            f"unmodeled top-level blocks it holds cannot be preserved ({exc})"
        ) from exc
    if not isinstance(existing, dict):
        raise ConfigPreserveError(
            f"refusing to write config: {path} holds {type(existing).__name__}, not an object"
        )
    return existing


def merge_unmodeled_top_keys(doc: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    """*doc*, plus every top-level key of *existing* that *doc* does not already carry.

    🔴 PRESERVATION IS DERIVED, NOT ENUMERATED. `AppConfig.save()` carried a hand-written
    copy-forward list — `("providers", "use_cases", "slack")` — so a FOURTH unmodeled top-level
    block would be dropped by every write until somebody remembered to add it to the tuple. That
    is the same shape of bug as the one it was written to fix, just waiting for a new key: the
    list has to be maintained in lockstep with a set it does not reference.

    Asking "what did this write already serialise?" needs no list. Anything the serialised
    document does not name is, by definition, a key this write cannot speak for, so it is copied
    forward unchanged. `providers` is the one that matters — it is the canonical store for
    provider instances and, for `openai_compatible`, the only copy of an API key entered in the
    dashboard — but the rule is general, which is the point.

    Shallow on purpose. A top-level key is either modelled by the dataclass (in which case the
    write owns it wholesale) or opaque app-owned data core does not parse (in which case merging
    INTO it would be core inventing a shape for data it does not understand). There is no third
    case, so there is no deep merge to get wrong.
    """
    merged = dict(doc)
    for key, value in existing.items():
        if key not in merged:
            merged[key] = value
    return merged


_ABSENT = object()


def apply_document_changes(
    document: dict[str, Any], before: dict[str, Any], after: dict[str, Any]
) -> bool:
    """Write into *document* what changed from *before* to *after*. ``True`` when it changed.

    *before* and *after* are two states of the same view of the config (what an ``AppConfig``
    was when loaded and what it is now; what ``config edit`` staged and what the editor saved),
    and *document* is the file as it is NOW, read under the config transaction. Only the
    difference is applied, key by key, recursing into objects, so a view that went stale while
    another process wrote cannot put that process's change back: distinct fields both survive,
    and the same field is last writer wins.

    A key removed from *after* is removed from *document*. A key the two states agree on is
    left exactly as the file holds it, which keeps a sparse file sparse and a hand-typed value
    that the loader normalises the way it was typed. Lists and scalars are replaced whole.
    """
    changed = False
    for key in before.keys() - after.keys():
        if key in document:
            del document[key]
            changed = True
    for key, value in after.items():
        old = before.get(key, _ABSENT)
        if old == value:
            continue
        held = document.get(key, _ABSENT)
        if isinstance(old, dict) and isinstance(value, dict):
            # Into the object the file holds, or a new one when it holds none (or something
            # that is not an object, which the loader reads as absent anyway): only the leaves
            # that changed are written, and the loader fills in the rest as it did before.
            child = held if isinstance(held, dict) else {}
            if apply_document_changes(child, old, value):
                document[key] = child
                changed = True
        elif held != value:
            # Whole: a new key, a type change, a list or a scalar has nothing finer to merge.
            document[key] = copy.deepcopy(value)
            changed = True
    return changed


def _json_form(value: Any) -> Any:
    """*value* as it reads back from ``config.json``: detached, tuples as lists, keys strings."""
    return json.loads(json.dumps(value))


class PendingConfigChanges:
    """What one :class:`AppConfig` changed since it was loaded, to apply inside a transaction.

    ``apply`` runs under the config lock against the document as it is on disk at that moment,
    and ``commit`` then records the result as the object's new starting point, so a second save
    of the same object writes only its second change.
    """

    def __init__(self, cfg: "AppConfig") -> None:
        self._cfg = cfg
        self._after = _json_form(cfg.to_dict())
        loaded = cfg._as_loaded
        self._before: dict[str, Any] | None = None if loaded is None else json.loads(loaded)

    def apply(self, document: dict[str, Any]) -> bool:
        """Apply the changes to *document*; ``True`` when it changed, and ``meta`` was stamped."""
        if self._before is None or not document:
            # Built in memory, or the file is new: there is no earlier state to diff against,
            # so the object states the whole model. Keys it does not model stay as they are.
            changed = apply_document_changes(document, {}, self._after)
        else:
            changed = apply_document_changes(document, self._before, self._after)
        if changed:
            from datetime import datetime, timezone

            from personalclaw import __version__

            document["meta"] = {
                "lastTouchedVersion": __version__,
                "lastTouchedAt": datetime.now(timezone.utc).isoformat(),
            }
        return changed

    def commit(self) -> None:
        """The changes are on disk: they are this object's starting point from now on."""
        self._cfg._as_loaded = json.dumps(self._after)


#: What a DISCARDED ``config.json`` resolves to, overriding the dataclass defaults — the
#: fail-CLOSED half of :meth:`AppConfig.load_with_migration_state`'s contract, as dotted paths.
#:
#: The dataclass defaults answer "what does a user who has never chosen want?", and every one of
#: them is right for a first run. They are the WRONG answer to "the user HAS chosen and we cannot
#: read the choice", where one of them is *less safe than the narrowest value the field can
#: hold* — so a truncated file re-widened a posture the operator had deliberately narrowed
#: (#3424). A read that failed is not consent.
#:
#: MEMBERSHIP RULE, so this does not grow by vibe: an entry belongs here when the field is a
#: security control (it governs whether an action is permitted) AND its restrictive value is
#: *expressible*. The second half is what keeps the table short and honest:
#:
#: * ``guardrails.budgets.max_tokens_per_*`` and ``sandbox.max_pids`` / ``max_rss_mb`` default to
#:   ``0``, which means *unlimited* — so a discard does drop an operator's ceiling. There is no
#:   restrictive number to substitute, and inventing one would put a bound the user never chose
#:   in front of them as if it were stored (the same reason ``INBOX_ON_DISCARDED_READ`` declines
#:   to invent a ``retention_days``).
#: * ``security.denied_commands`` and ``security.autonomy_denylist`` are DENYlists, so their
#:   restrictive value is "everything", which a list cannot say. ``agent.approval_mode``'s default
#:   is what covers them: with a human asked before every call, a lost denylist entry is visible
#:   rather than silently waived.
#:
#: Fields whose default is ALREADY the restrictive value (``agent.approval_mode``, which asks;
#: ``agent.yolo``, every ``external_access.*`` flag, ``security.egress.allow_private``,
#: ``dashboard.trusted_proxies``, ``agent.subagent_cwd_allowed_roots``, whose empty default keeps
#: the file tools and a subagent in the workspace)
#: are deliberately absent: an entry that changes nothing is dead code.
CONFIG_ON_DISCARDED_READ: dict[str, Any] = {
    # Read plainly (defaulting OFF) on the normal path so an upgrade does not start blocking
    # existing unattended runs; that rationale is about a config we CAN read. An operator who
    # turned it on asked for nothing unproven to run while nobody is watching, and a file we
    # cannot parse must not answer that request with "never mind".
    "agent.unattended_requires_verified_adapter": True,
}


def held_on_a_discarded_read() -> dict[str, Any]:
    """What a discarded read holds over the defaults: :data:`CONFIG_ON_DISCARDED_READ`, and on a
    new install the defaults it started with too (``config.new_install``), so a file that
    cannot be read never loosens past them: an existing install's defaults are its fallbacks, and a
    new install's include its stored ones."""
    from personalclaw.config import new_install

    held: dict[str, Any] = {}
    if new_install.is_new():
        held.update(new_install.NEW_INSTALL_SETTINGS)
    held.update(CONFIG_ON_DISCARDED_READ)
    return held


@dataclass(frozen=True)
class ConfigDiscard:
    """A ``config.json`` that exists, could not be used, and was replaced in memory.

    Exists so the substitution is not silent. Silence is how #3424 stayed invisible for as long
    as it did: the loader logged at WARNING from a path that runs on every one of ~300 reads, and
    nothing a user looks at said their settings were not in effect.
    """

    path: Path
    reason: str


#: The most recent discard, or ``None`` when the last read parsed. Process-local and deliberately
#: mutable: `load()` is a pure read called constantly, so this is the only place the outcome of
#: the *previous* read can be seen from. Reset on every successful parse, so a repaired file stops
#: being reported.
_LAST_CONFIG_DISCARD: "ConfigDiscard | None" = None


def config_discard() -> "ConfigDiscard | None":
    """The last discarded ``config.json`` read in this process, or ``None`` if it parsed.

    ``personalclaw doctor`` renders this; see :data:`CONFIG_ON_DISCARDED_READ` for what the
    discard resolved to. ``None`` also covers an ABSENT file — nothing was discarded there.
    """
    return _LAST_CONFIG_DISCARD


def _record_config_discard(path: Path, reason: str) -> None:
    """Remember and report a discard, reporting only when the state CHANGES.

    Once per distinct outcome rather than once per read, for the reason
    :func:`personalclaw.config.validation.validate_config_data_cached` already documents about the
    line beside it in ``load_with_migration_state``: this sits on a path taken ~300 times per
    session, and re-reporting there produced 1144 identical warnings in one browsing session.
    """
    global _LAST_CONFIG_DISCARD
    state = ConfigDiscard(path=path, reason=reason)
    if _LAST_CONFIG_DISCARD == state:
        return
    _LAST_CONFIG_DISCARD = state
    logger.error(
        "Failed to load config from %s: %s. The file is DISCARDED, not read as 'no "
        "configuration': your stored settings are NOT in effect and these fields are held at "
        "their most restrictive value until it is repaired or removed — %s. Nothing has been "
        "written over the file; the original bytes are still there.",
        path,
        reason,
        ", ".join(f"{key}={value!r}" for key, value in held_on_a_discarded_read().items()),
    )


def _clear_config_discard() -> None:
    global _LAST_CONFIG_DISCARD
    _LAST_CONFIG_DISCARD = None


def _read_from(cfg: "AppConfig", path: Path, text: str | None) -> "AppConfig":
    """Record on *cfg* the file it was read from and the text read there (``None``: no file)."""
    cfg._read_as = (str(path), text)
    return cfg


@dataclass
class AppConfig:
    agent: AgentConfig = field(
        default_factory=AgentConfig,
        metadata=_meta("Agent", "Agent runtime configuration."),
    )
    sandbox: SandboxConfig = field(
        default_factory=SandboxConfig,
        metadata=_meta("Sandbox", "Resource ceilings for agent-influenced child processes."),
    )
    checkpoints: CheckpointsConfig = field(
        default_factory=CheckpointsConfig,
        metadata=_meta("File Checkpoints", "Bounds on turn-bound file checkpointing."),
    )
    session: SessionConfig = field(
        default_factory=SessionConfig,
        metadata=_meta("Session", "Session management settings."),
    )
    loops: LoopsConfig = field(
        default_factory=LoopsConfig,
        metadata=_meta("Autonomous", "Autonomous goal loop settings."),
    )
    memory: MemoryConfig = field(
        default_factory=MemoryConfig,
        metadata=_meta("Memory", "Memory and embedding configuration."),
    )
    skills: SkillsConfig = field(
        default_factory=SkillsConfig,
        metadata=_meta("Skills", "Skill loading and matching configuration."),
    )
    learning: LearningConfig = field(
        default_factory=LearningConfig,
        metadata=_meta("Learning", "Per-turn self-improvement review configuration."),
    )
    knowledge: KnowledgeConfig = field(
        default_factory=KnowledgeConfig,
        metadata=_meta("Knowledge", "Knowledge-store write semantics and expiry."),
    )
    workflows: WorkflowsConfig = field(
        default_factory=WorkflowsConfig,
        metadata=_meta("Workflows", "Workflow SOP surfacing configuration."),
    )
    security: SecurityConfig = field(
        default_factory=SecurityConfig,
        metadata=_meta("Security", "Shell-command security controls."),
    )
    auth: AuthConfigSection = field(
        default_factory=AuthConfigSection,
        metadata=_meta("Login", "Owner login — an additional front door, off by default."),
    )
    routing: RoutingConfig = field(
        default_factory=RoutingConfig,
        metadata=_meta(
            "Model Routing",
            "Which of your bound models handles which kind of request.",
        ),
    )
    guardrails: GuardrailsConfig = field(
        default_factory=GuardrailsConfig,
        metadata=_meta("Guardrails", "Autonomy safety floor — budgets, breaker, scan."),
    )
    resilience: ResilienceConfig = field(
        default_factory=ResilienceConfig,
        metadata=_meta("Resilience", "Doctor health surface + no-model degraded indicator."),
    )
    voice: VoiceConfig = field(
        default_factory=VoiceConfig,
        metadata=_meta("Voice", "Hands-free voice loop — gating, echo filter, spoken text."),
    )
    inbox: InboxConfig = field(
        default_factory=InboxConfig,
        metadata=_meta("Inbox", "Reads messages, drafts replies."),
    )
    rooms: RoomsConfig = field(
        default_factory=RoomsConfig,
        metadata=_meta("Rooms", "Shared transcripts several bound agents deliberate in."),
    )
    tools: ToolsConfig = field(
        default_factory=ToolsConfig,
        metadata=_meta("Tools", "Tool-output handling — user-teachable projection rules."),
    )
    feedback: FeedbackConfig = field(
        default_factory=FeedbackConfig,
        metadata=_meta("Feedback", "👍/👎 capture on AI judgments + accuracy thresholds."),
    )
    external_access: ExternalAccessConfig = field(
        default_factory=ExternalAccessConfig,
        metadata=_meta("External Access", "The shared inbound access seam (off by default)."),
    )
    agents_routing: AgentsRoutingConfig = field(
        default_factory=AgentsRoutingConfig,
        metadata=_meta("Agent Routing", "Suggest-first specialist routing."),
    )
    planning: PlanningConfig = field(
        default_factory=PlanningConfig,
        metadata=_meta("Planning", "Planner entry surfaces — the watched scratchpad."),
    )

    dashboard: DashboardConfig = field(
        default_factory=DashboardConfig,
        metadata=_meta("Dashboard", "Dashboard UI settings."),
    )
    legibility: LegibilityConfig = field(
        default_factory=LegibilityConfig,
        metadata=_meta(
            "Legibility", "Platform-legibility features — Discover tips + context adapters."
        ),
    )
    ambient: AmbientConfig = field(
        default_factory=AmbientConfig,
        metadata=_meta("Ambient", "Composable home + generative UI settings."),
    )
    companion: CompanionConfig = field(
        default_factory=CompanionConfig,
        metadata=_meta(
            "Companion apps", "LAN discovery + instance name for native companion clients."
        ),
    )
    buddy: BuddyConfig = field(
        default_factory=BuddyConfig,
        metadata=_meta(
            "Buddy", "Whether the buddy shows, on which surfaces, and when it steps back."
        ),
    )
    browse: BrowseConfig = field(
        default_factory=BrowseConfig,
        metadata=_meta("Browsing", "Which browser an autonomous browse task is allowed to drive."),
    )
    mobile: MobileConfig = field(
        default_factory=MobileConfig,
        metadata=_meta("Mobile push", "Which transport carries a content-free push to the phone."),
    )
    local_models: LocalModelsConfig = field(
        default_factory=LocalModelsConfig,
        metadata=_meta(
            "Local models", "Memory-pressure warning threshold + sidecar restart budget."
        ),
    )
    background: BackgroundConfig = field(
        default_factory=BackgroundConfig,
        metadata=_meta(
            "Background work",
            "How long a background task may run and write, and how long a reply waits for a "
            "busy local model.",
        ),
    )
    sources: SourcesConfig = field(
        default_factory=SourcesConfig,
        metadata=_meta("Watched sources", "Poll engine for watched feeds, pages and directories."),
    )
    packs: PacksConfig = field(
        default_factory=PacksConfig,
        metadata=_meta("Packs", "Pack import + skill-catalog + connector-catalog settings."),
    )
    apps: AppsConfig = field(
        default_factory=AppsConfig,
        metadata=_meta("Apps", "App Store settings that are not per-app (default sources)."),
    )
    hooks: dict = field(
        default_factory=dict,
        metadata=_meta("Hooks", "Script hook definitions keyed by hook ID."),
    )
    # Channel-agnostic history-buffer sizing (used by ChannelHistory). Per-channel
    # activation + all other channel behavior is the channel APP's own config.
    observe_max_messages: int = field(
        default=200,
        metadata=_meta("Observe Max Messages", "Max messages per observe-mode channel."),
    )
    observe_ttl_hours: float = field(
        default=168.0,
        metadata=_meta("Observe TTL Hours", "Hours to keep observe history."),
    )
    agents: dict[str, AgentProfile] = field(
        default_factory=dict,
        metadata=_meta("Agents", "Named PersonalClaw agent definitions."),
    )
    default_agent: str = field(
        default="",
        metadata=_meta("Default Agent", "Active PersonalClaw agent name from the agents section."),
    )
    memory_stores: dict[str, MemoryStoreConfig] = field(
        default_factory=dict,
        metadata=_meta("Memory Stores", "Named memory store definitions."),
    )
    updates: "UpdatesConfig" = field(
        default_factory=lambda: UpdatesConfig(),
        metadata=_meta(
            "Updates",
            "Release-based update + release-tracking: channel, version pin, opt-in staged "
            "apply, the check kill-switch and interval, and the last-running version for "
            "rollback.",
        ),
    )
    timezone: str = field(
        default="",
        metadata=_meta(
            "Timezone",
            "IANA timezone name (e.g. 'America/Los_Angeles'). "
            "Schedules run in it, and Usage, the daily spend caps and the monthly recap count "
            "their days in it. Empty uses this machine's timezone.",
        ),
    )
    snapshot_dir: str = field(
        default="",
        metadata=_meta(
            "Snapshot Directory",
            "Directory for personalclaw snapshot output. "
            "Defaults to ~/.personalclaw/snapshots if empty.",
        ),
    )
    durability: "DurabilityConfig" = field(
        default_factory=lambda: DurabilityConfig(),
        metadata=_meta("Durability", "Scheduled backups, retention, and restore drills."),
    )
    evals: "EvalsConfig" = field(
        default_factory=lambda: EvalsConfig(),
        metadata=_meta(
            "Evals",
            "The offline eval substrate — studies, ablation, retrieval/judge benchmarks.",
        ),
    )
    proactive: "ProactiveConfig" = field(
        default_factory=lambda: ProactiveConfig(),
        metadata=_meta(
            "Proactive",
            "The scheduled triage digest, its auto-execution bounds, and the decision "
            "journal's default review horizon.",
        ),
    )
    # Last, so no field before it moves.
    model_prices: ModelPricesConfig = field(
        default_factory=ModelPricesConfig,
        metadata=_meta(
            "Model prices",
            "The prices you set for models, which win over every price PersonalClaw knows.",
        ),
    )

    def __post_init__(self) -> None:
        # The modeled document as it was LOADED, as JSON text so that an in-place edit of a
        # mutable field (`hooks` is handed out, not copied) cannot reach it. `save()` writes only
        # what changed since then; `None` — built in memory, or a discarded read — states the
        # whole model. Not a dataclass field: it is how this object was read, not configuration.
        self._as_loaded: str | None = None
        # The file this config was read from and the text read there (`None`: there was no
        # file), so a reader that keeps a read can key it on exactly what it was built from
        # (`dashboard/exposure._cfg`). `None` here, built in memory or a discarded read, is a
        # read nobody may keep.
        self._read_as: tuple[str, str | None] | None = None

    @classmethod
    def load(cls) -> "AppConfig":
        """Load config from ~/.personalclaw/config.json, falling back to defaults.

        A PURE READ. Pending migrations are applied to the returned object in memory and
        nothing is written, so importing a module that reads config cannot rewrite the
        user's file. ``config.migrations.load_and_persist_migrations()`` is the counterpart
        that persists them, and only the gateway's boot path calls it.
        """
        return cls.load_with_migration_state()[0]

    @classmethod
    def _defaults(cls) -> "AppConfig":
        """The first-run config: every dataclass default, plus the one memory store."""
        return cls(memory_stores={"default": MemoryStoreConfig()})

    @staticmethod
    def _loaded(cfg: "AppConfig") -> "AppConfig":
        """Record *cfg*'s current state as what was read, the starting point of its saves."""
        cfg._as_loaded = json.dumps(cfg.to_dict())
        return cfg

    @classmethod
    def _on_discarded_read(cls, path: Path, reason: str) -> "AppConfig":
        """The defaults with :data:`CONFIG_ON_DISCARDED_READ` applied over them.

        The fail-CLOSED resolution of a ``config.json`` that exists and cannot be used. Applied
        by walking the declared table rather than by writing the three values into a branch, so
        the doctrine and the behaviour cannot drift and `doctor` can render exactly what was
        substituted.
        """
        cfg = cls._defaults()
        _record_config_discard(path, reason)
        for dotted, value in held_on_a_discarded_read().items():
            *sections, leaf = dotted.split(".")
            target: Any = cfg
            for section in sections:
                target = getattr(target, section)
            # Deep-copied, because the table is module-level: a mutable value handed out as it is
            # would let a caller that changes it rewrite the fail-closed default for the rest of
            # the process.
            setattr(target, leaf, copy.deepcopy(value))
        return cfg

    @classmethod
    def load_with_migration_state(cls) -> tuple["AppConfig", bool]:
        """``load()``, plus whether the parsed config actually needed migrating.

        The flag exists so the single writing caller can tell an already-current config
        from an upgraded one. It cannot be re-derived by diffing the dump against the
        file: ``to_dict()`` emits every default, so a config that is perfectly current
        still differs from its own on-disk form.

        THREE outcomes on the file itself, deliberately distinguishable — the same contract
        ``providers/entity_routes._load_entity_settings`` acquired in #3411, applied here to
        ``config.json``:

        * **absent** (no file, or zero bytes) — first run. The dataclass defaults ARE the user's
          intent, and this returns them unchanged.
        * **parsed** — the stored document, migrated in memory.
        * **discarded** (truncated, non-UTF-8, unreadable, or a payload that is not an object) —
          nothing is known about what the user stored, so the defaults are *not* their intent.
          Returns :meth:`_on_discarded_read`, which holds every field in
          :data:`CONFIG_ON_DISCARDED_READ` at its most restrictive value.

        It used to be two, with a discard collapsed into "absent", and that is what silently
        WIDENED the security posture: a truncated file turned a stored ``interactive`` into
        ``auto`` (auto-approving every tool call) and re-populated a
        ``subagent_cwd_allowed_roots`` the operator had emptied to disable cwd overrides
        (#3424). Worse, the guard written to prevent exactly that re-widening — ``subagent.py``'s
        ``except`` arm — could never run, because this loader does not raise: it returns. A
        protection that reads as present and is unreachable.

        Unlike ``_load_entity_settings`` this DOES pick the fallback, rather than handing a
        discard to ~300 call sites to resolve individually. The asymmetry is deliberate: there,
        the safe answer is a property of what each caller does with it, and there are a handful
        of callers; here the fields at stake are host-wide gates with one meaning, and a contract
        every caller had to remember is a contract most of them would get wrong.

        ``migrated`` is ``False`` on both non-parsing outcomes, which is what keeps the
        substitute away from the writing boot path (``load_and_persist_migrations`` returns early
        on ``False``). ``save()`` would refuse anyway — ``read_config_for_merge`` raises rather
        than writing over a document whose unmodeled blocks it cannot preserve — so the
        operator's bytes survive a discard twice over, and the file stays recoverable.
        """
        path = config_path()
        if not path.exists():
            _clear_config_discard()
            return _read_from(cls._loaded(cls._defaults()), path, None), False

        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            # `UnicodeDecodeError` is named because it was the third behaviour: `read_text()`
            # carried no `encoding` and this `except` did not list it, so non-UTF-8 bytes
            # ESCAPED the loader and raised out of `load()` — while `entity_routes` had already
            # widened its own `except` to include it. The two loader families disagreed about
            # the same input.
            return cls._on_discarded_read(path, str(e)), False

        if not raw.strip():
            # Zero bytes (or only whitespace) is ABSENT, not unreadable — the same ruling
            # `read_config_for_merge` already made for this file on the write side: a bare
            # `touch` or a create that never got its bytes holds no stored choice to protect,
            # and it is reachable on a FIRST RUN. Resolving it restrictively would make a new
            # install ask permission for every read before the user had expressed a preference.
            _clear_config_discard()
            return _read_from(cls._loaded(cls._defaults()), path, raw), False

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            return cls._on_discarded_read(path, str(e)), False

        # Must be a dict to proceed
        if not isinstance(data, dict):
            return (
                cls._on_discarded_read(path, f"holds {type(data).__name__}, not a JSON object"),
                False,
            )

        _clear_config_discard()
        # Validate against JSON Schema (advisory — never fatal). CACHED on the file's
        # content: `load()` is a pure read called from ~300 sites, so validating per call
        # re-ran jsonschema over the whole schema on the hot path AND re-logged every
        # finding — 1144 identical warnings in one browsing session. A write changes the
        # content, so the next load re-validates and re-reports.
        validate_config_data_cached(data, config_fingerprint(raw))

        agent_data = data.get("agent", {})
        if not isinstance(agent_data, dict):
            agent_data = {}
        self_qa_data = agent_data.get("self_qa", {})
        if not isinstance(self_qa_data, dict):
            self_qa_data = {}
        session_data = data.get("session", {})
        if not isinstance(session_data, dict):
            session_data = {}
        loops_data = data.get("loops", {})
        if not isinstance(loops_data, dict):
            loops_data = {}
        memory_data = data.get("memory", {})
        if not isinstance(memory_data, dict):
            memory_data = {}
        dashboard_data = data.get("dashboard", {})
        if not isinstance(dashboard_data, dict):
            dashboard_data = {}
        sandbox_data = data.get("sandbox", {})
        if not isinstance(sandbox_data, dict):
            sandbox_data = {}
        checkpoints_data = data.get("checkpoints", {})
        if not isinstance(checkpoints_data, dict):
            checkpoints_data = {}
        legibility_data = data.get("legibility", {})
        if not isinstance(legibility_data, dict):
            legibility_data = {}
        ambient_data = data.get("ambient", {})
        if not isinstance(ambient_data, dict):
            ambient_data = {}
        companion_data = data.get("companion", {})
        if not isinstance(companion_data, dict):
            companion_data = {}
        buddy_data = data.get("buddy", {})
        if not isinstance(buddy_data, dict):
            buddy_data = {}
        browse_data = data.get("browse", {})
        if not isinstance(browse_data, dict):
            browse_data = {}
        mobile_data = data.get("mobile", {})
        if not isinstance(mobile_data, dict):
            mobile_data = {}
        local_models_data = data.get("local_models", {})
        if not isinstance(local_models_data, dict):
            local_models_data = {}
        background_data = data.get("background", {})
        if not isinstance(background_data, dict):
            background_data = {}
        sources_data = data.get("sources", {})
        if not isinstance(sources_data, dict):
            sources_data = {}
        packs_data = data.get("packs", {})
        if not isinstance(packs_data, dict):
            packs_data = {}
        apps_data = data.get("apps", {})
        if not isinstance(apps_data, dict):
            apps_data = {}
        inbox_data = data.get("inbox", {})
        if not isinstance(inbox_data, dict):
            inbox_data = {}
        rooms_data = data.get("rooms", {})
        if not isinstance(rooms_data, dict):
            rooms_data = {}
        tools_data = data.get("tools", {})
        if not isinstance(tools_data, dict):
            tools_data = {}
        feedback_data = data.get("feedback", {})
        external_access_data = data.get("external_access", {}) or {}
        if not isinstance(external_access_data, dict):
            # A non-dict section reads as absent, i.e. every surface OFF. Fail-closed
            # applies to the SHAPE too: `external_access: "yes"` must not become a
            # section whose `.get` raises past the surface flags into a default-on path.
            external_access_data = {}
        durability_data = data.get("durability", {}) or {}
        evals_data = data.get("evals", {}) or {}
        proactive_data = data.get("proactive", {}) or {}
        if not isinstance(proactive_data, dict):
            proactive_data = {}
        updates_data = data.get("updates", {})
        if not isinstance(updates_data, dict):
            updates_data = {}
        # The legacy backfill is NOT here. `config.validation._fold_legacy_update_flags`
        # folds the retired `auto_update` / `dashboard.update_dev_mode` flags into this block
        # and removes them, one call earlier in this method — so by the time `updates_data`
        # is read the old flags are already expressed as `auto` / `channel`. Reading them
        # here as well was the defect: the validator had never heard of `auto_update`, so
        # every load both migrated it correctly AND reported it as an unrecognized
        # top-level key.
        updates_channel: Literal["stable", "beta", "nightly"] = cast(
            Literal["stable", "beta", "nightly"],
            _safe_choice(
                updates_data.get("channel", "stable"), ("stable", "beta", "nightly"), "stable"
            ),
        )
        updates_auto: Literal["off", "staged"] = cast(
            Literal["off", "staged"],
            _safe_choice(updates_data.get("auto", "off"), ("off", "staged"), "off"),
        )
        if not isinstance(feedback_data, dict):
            feedback_data = {}
        agents_routing_data = data.get("agents_routing", {})
        if not isinstance(agents_routing_data, dict):
            agents_routing_data = {}
        planning_data = data.get("planning", {})
        if not isinstance(planning_data, dict):
            planning_data = {}
        skills_data = data.get("skills", {})
        if not isinstance(skills_data, dict):
            skills_data = {}

        workflows_data = data.get("workflows", {})
        if not isinstance(workflows_data, dict):
            workflows_data = {}

        learning_data = data.get("learning", {})
        if not isinstance(learning_data, dict):
            learning_data = {}

        knowledge_data = data.get("knowledge", {})
        if not isinstance(knowledge_data, dict):
            knowledge_data = {}

        security_data = data.get("security", {})
        if not isinstance(security_data, dict):
            security_data = {}

        auth_data = data.get("auth", {})
        if not isinstance(auth_data, dict):
            auth_data = {}

        routing_data = data.get("routing", {})
        if not isinstance(routing_data, dict):
            routing_data = {}
        routing_weights_data = routing_data.get("weights", {})
        if not isinstance(routing_weights_data, dict):
            routing_weights_data = {}
        guardrails_data = data.get("guardrails", {})
        if not isinstance(guardrails_data, dict):
            guardrails_data = {}
        voice_data = data.get("voice", {})
        if not isinstance(voice_data, dict):
            voice_data = {}
        resilience_data = data.get("resilience", {})
        if not isinstance(resilience_data, dict):
            resilience_data = {}
        remedy = resilience_data.get("remediation", {})
        if not isinstance(remedy, dict):
            remedy = {}
        budgets_data = guardrails_data.get("budgets", {})
        if not isinstance(budgets_data, dict):
            budgets_data = {}
        breaker_data = guardrails_data.get("breaker", {})
        if not isinstance(breaker_data, dict):
            breaker_data = {}
        loop_breaker_data = guardrails_data.get("loop_breaker", {})
        if not isinstance(loop_breaker_data, dict):
            loop_breaker_data = {}
        autonomy_data = guardrails_data.get("autonomy", {})
        if not isinstance(autonomy_data, dict):
            autonomy_data = {}

        # Parse agents section into dict[str, AgentProfile]
        raw_agents = data.get("agents", {})
        agents: dict[str, AgentProfile] = {}
        if isinstance(raw_agents, dict):
            for name, entry in raw_agents.items():
                if isinstance(entry, dict):
                    agents[name] = AgentProfile(
                        provider=entry.get("provider", ""),
                        provider_agent=entry.get("provider_agent", ""),
                        acp_mode=entry.get("acp_mode", ""),
                        default_dir=entry.get("default_dir", ""),
                        memory_store=entry.get("memory_store", ""),
                        description=entry.get("description", ""),
                        system_prompt=entry.get("system_prompt", ""),
                        # Voice layer — MUST be read here (the loader-allowlist
                        # gotcha) or it's dropped on every config reload.
                        voice=entry.get("voice", ""),
                        # Reply style — the same loader-allowlist gotcha: unread here
                        # it would be dropped on every config reload. A value outside
                        # the closed set reads as "states nothing".
                        reply_style=_reply_style_choice(entry.get("reply_style"), ""),
                        model=entry.get("model", ""),
                        approval_mode=entry.get("approval_mode", ""),
                        skills=entry.get("skills", []),
                        tools=entry.get("tools", []),
                        # Renamed hooks→triggers. Migrate the legacy key on
                        # read so an existing personalclaw.json keeps its scoped
                        # lifecycle triggers; the write side only emits ``triggers``.
                        triggers=entry.get("triggers", entry.get("hooks", [])) or [],
                        source=entry.get("source", "personalclaw"),
                        # Agent routing metadata — MUST be read
                        # here (the loader-allowlist gotcha) or dropped on reload.
                        specialty=entry.get("specialty", ""),
                        route_hints=entry.get("route_hints", ""),
                    )

        # Parse memory_stores; synthesize default if missing
        raw_stores = data.get("memory_stores", {})
        memory_stores: dict[str, MemoryStoreConfig] = {}
        if isinstance(raw_stores, dict) and raw_stores:
            for name, entry in raw_stores.items():
                if isinstance(entry, dict):
                    memory_stores[name] = MemoryStoreConfig(
                        description=entry.get("description", ""),
                    )
        if not memory_stores:
            memory_stores["default"] = MemoryStoreConfig()

        # Parse top-level default_agent. The default agent is a single top-level
        # field; older config.json files also carried a hand-synced nested
        # ``agent.default_agent`` — migrate it (top-level wins; fall back to the
        # nested value for old files). The nested field is not re-read elsewhere
        # and is dropped on the next save (to_dict).
        default_agent_val = data.get("default_agent", "")
        if not isinstance(default_agent_val, str):
            default_agent_val = ""
        if not default_agent_val:
            _nested = agent_data.get("default_agent", "")
            if isinstance(_nested, str):
                default_agent_val = _nested

        cfg = cls(
            agent=AgentConfig(
                approval_mode=agent_data.get("approval_mode", AgentConfig.approval_mode),
                # Parse default is the in-process native loop (matches
                # AgentConfig.provider's field default). A config with no explicit
                # agent.provider is native, NOT the legacy "acp" — ACP is opt-in.
                provider=agent_data.get("provider", "native"),
                yolo=agent_data.get("yolo", False),
                approval_timeout_minutes=_approval_minutes(
                    agent_data.get("approval_timeout_minutes")
                ),
                yolo_ask_wait_minutes=_yolo_ask_minutes(agent_data.get("yolo_ask_wait_minutes")),
                approval_channel=_approval_channel(agent_data.get("approval_channel")),
                acp_concurrent_sessions=agent_data.get("acp_concurrent_sessions", False),
                # Defaults ON: caching is semantically
                # transparent — the model sees the same tokens either way and every
                # provider path degrades to a byte-identical no-op — so opt-out is the
                # honest default for a pure cost optimisation.
                prompt_cache_enabled=bool(agent_data.get("prompt_cache_enabled", True)),
                # Renamed conductor_skill → orchestrator_skill (2026-07). Back-read
                # the legacy key so a pre-rename install keeps the feature enabled;
                # the new key wins when both are present. Re-serialized under the new
                # name on the next save (to_dict uses the dataclass field).
                orchestrator_skill=agent_data.get(
                    "orchestrator_skill", agent_data.get("conductor_skill", False)
                ),
                max_subagents=agent_data.get("max_subagents", 3),
                spawn_min_memory_gb=float(agent_data.get("spawn_min_memory_gb", 4.0)),
                subagent_max_turns=agent_data.get("subagent_max_turns", 100),
                subagent_timeout_secs=agent_data.get("subagent_timeout_secs", 1800),
                subagent_cwd_allowed_roots=list(agent_data.get("subagent_cwd_allowed_roots", [])),
                log_level=agent_data.get("log_level", "WARNING").upper(),
                bot_name=_sanitize_bot_name(agent_data.get("bot_name", "")),
                reply_style=_reply_style_choice(agent_data.get("reply_style"), "default"),
                explain=_explain_choice(agent_data.get("explain")),
                soft_stop_budget_secs=_soft_stop_budget(agent_data),
                # Read plainly, defaulting OFF: this
                # gate REFUSES work, so a `_guard_flag`-style fail-ON read would start
                # blocking every existing install's unattended ACP runs on upgrade.
                unattended_requires_verified_adapter=bool(
                    agent_data.get("unattended_requires_verified_adapter", False)
                ),
                # Clamped to the same [60, 86400] window ``_EDITABLE_CONFIG`` enforces
                # on the PATCH path, so a hand-edited config.json cannot express a
                # staleness window the dashboard would refuse to save.
                runner_health_check_secs=max(
                    60, min(86_400, int(agent_data.get("runner_health_check_secs", 3600)))
                ),
                # Same [60, 86400] clamp as the
                # staleness window above and as ``_EDITABLE_CONFIG``, for the same
                # reason: a hand-edited config.json must not be able to express a TTL
                # the dashboard would refuse to save back.
                runner_idle_release_secs=max(
                    60, min(86_400, int(agent_data.get("runner_idle_release_secs", 1800)))
                ),
                # Read plainly, defaulting OFF: this
                # changes what a boot sweep does with a stale run, so a fail-ON read
                # would alter recovery behaviour on every existing install at upgrade.
                durable_sessions=bool(agent_data.get("durable_sessions", False)),
                self_qa=SelfQaConfig(
                    enabled=bool(self_qa_data.get("enabled", False)),
                    watched_repo=str(self_qa_data.get("watched_repo", "") or ""),
                    fix_branch_enabled=bool(self_qa_data.get("fix_branch_enabled", False)),
                    # Clamped to the same [1, 20] window ``_EDITABLE_CONFIG`` enforces, so a
                    # hand-edited config.json cannot express a ceiling the dashboard refuses.
                    max_scenarios_per_fire=max(
                        1, min(20, _safe_int(self_qa_data.get("max_scenarios_per_fire"), 3))
                    ),
                ),
            ),
            session=SessionConfig(
                timeout_secs=session_data.get("timeout_secs", DEFAULT_SESSION_TIMEOUT),
                max_idle_runtimes=_max_idle_runtimes(session_data),
                autocompact_pct=float(session_data.get("autocompact_pct", 90.0)),
                pool_size=int(session_data.get("pool_size", 0)),
                pool_agent=str(session_data.get("pool_agent", "")),
                pool_ttl_secs=int(session_data.get("pool_ttl_secs", 1800)),
                auto_archive_days=_safe_int(session_data.get("auto_archive_days"), 30),
                # Not validated here on purpose: only the registry knows which names exist, and
                # app bundles fill it after the config. `install_engine` resolves it, or falls back.
                context_engine=str(session_data.get("context_engine", "default") or "default"),
            ),
            loops=LoopsConfig(
                max_cycles_hard_cap=loops_data.get("max_cycles_hard_cap", 100),
                default_idle_secs=loops_data.get("default_idle_secs", 120),
                trust_ttl_secs=loops_data.get("trust_ttl_secs", 24 * 3600),
                judge_use_case=_judge_axis(loops_data.get("judge_use_case", "reasoning")),
                stagnation_window=_stagnation_window(loops_data.get("stagnation_window", 5)),
                check_work_stages=bool(loops_data.get("check_work_stages", False)),
                worktree_sparse=bool(loops_data.get("worktree_sparse", True)),
            ),
            memory=MemoryConfig(
                # A probability, clamped like `push_min_confidence`: a hand-edited 8 would make
                # memory refuse every learned fact, and a -1 would admit every guess.
                semantic_confidence_threshold=max(
                    0.0,
                    min(1.0, _safe_float(memory_data.get("semantic_confidence_threshold"), 0.8)),
                ),
                episodic_dedup_threshold=memory_data.get("episodic_dedup_threshold", 0.88),
                episodic_max_results=memory_data.get("episodic_max_results", 8),
                episodic_max_count=memory_data.get("episodic_max_count", 10_000),
                semantic_keys=memory_data.get("semantic_keys", []),
                history_idle_hours=memory_data.get("history_idle_hours", 3.0),
                history_max_days=memory_data.get("history_max_days", 365),
                migrated=memory_data.get("migrated", False),
                # Behavior + injection flags — were silently dropped on load (the
                # explicit mapping omitted them), so a saved toggle never took
                # effect and always read its dataclass default. Map them through.
                l1_manifest=memory_data.get("l1_manifest", True),
                active_recall=memory_data.get("active_recall", True),
                active_recall_timeout_ms=memory_data.get("active_recall_timeout_ms", 1500),
                proactive_commitments=memory_data.get("proactive_commitments", False),
                proactive_commitments_max_per_day=memory_data.get(
                    "proactive_commitments_max_per_day", 3
                ),
                auto_promote_enabled=memory_data.get("auto_promote_enabled", True),
                auto_promote_every_n=memory_data.get("auto_promote_every_n", 10),
                auto_promote_max_per_run=memory_data.get("auto_promote_max_per_run", 5),
                # Readable vault — same map-it-through discipline as the behavior
                # flags above, else a saved setting reads its default. The mode
                # back-reads the retired `vault_enabled` bool; see `_vault_mode`.
                vault_mode=_vault_mode(memory_data),
                vault_path=memory_data.get("vault_path", "memory-vault"),
                graph_enabled=_guard_flag(memory_data.get("graph_enabled")),
                # Opt-in, so a plain read defaulting False — NOT `_guard_flag`, which
                # fails ON and would silently enable volunteering for every existing
                # user on upgrade. Same shape as `vault_mode` above, which defaults to
                # "off". `_expose_flag` is reserved for flags that open a network
                # surface; this one doesn't.
                push_context=bool(memory_data.get("push_context", False)),
                push_min_confidence=max(
                    0.0, min(1.0, _safe_float(memory_data.get("push_min_confidence"), 0.7))
                ),
                # Both opt-in and both read
                # plainly, NOT through `_guard_flag`: a flag that fails ON would turn on
                # context spend (topology) and change how every fact renders (attribution)
                # for existing users on upgrade, which is the opposite of a safe default.
                graph_topology_in_context=bool(memory_data.get("graph_topology_in_context", False)),
                holder_attribution=bool(memory_data.get("holder_attribution", False)),
                # The Slots block budget. Read plainly and NOT clamped here: the
                # clamp lives in `memory_slots.resolve_block_limit`, at the one place the
                # value is consumed, so a hand-edited config.json cannot widen the block by
                # going around this loader (a CLI or a test that builds MemoryConfig
                # directly reaches the same ceiling).
                slot_size_cap=int(memory_data.get("slot_size_cap", 1400) or 1400),
            ),
            dashboard=DashboardConfig(
                url=dashboard_data.get("url", ""),
                public_url=str(dashboard_data.get("public_url", "") or ""),
                trusted_proxies=[
                    str(p)
                    for p in (dashboard_data.get("trusted_proxies", []) or [])
                    if isinstance(p, str) and str(p).strip()
                ],
                restore_sessions=dashboard_data.get("restore_sessions", False),
                restore_window_minutes=dashboard_data.get("restore_window_minutes", 30),
                user_name=dashboard_data.get("user_name", ""),
                # Normalized on READ as well as write, so a hand-edited config.json
                # can't introduce a non-canonical handle that then lands in records.
                username=_slug_username(dashboard_data.get("username", "")),
                merge_queued_messages=dashboard_data.get("merge_queued_messages", False),
                auto_tag_sessions=dashboard_data.get("auto_tag_sessions", True),
                mcp_probe_timeout_secs=_safe_int(
                    dashboard_data.get("mcp_probe_timeout_secs", 15), 15
                ),
                widget_density=dashboard_data.get("widget_density", "more"),
                send_on_enter=dashboard_data.get("send_on_enter", True),
                show_timestamps=dashboard_data.get("show_timestamps", False),
                show_thinking_inline=dashboard_data.get("show_thinking_inline", False),
                simplified_tool_names=dashboard_data.get("simplified_tool_names", False),
                followup_chips=dashboard_data.get("followup_chips", True),
                offer_check_work=bool(dashboard_data.get("offer_check_work", True)),
                keep_question_in_view=bool(dashboard_data.get("keep_question_in_view", False)),
                stream_reveal=dashboard_data.get("stream_reveal", "smooth"),
                auto_open_browser=dashboard_data.get("auto_open_browser", True),
                # Opt-in, read with a False default: a config.json that is missing the
                # key (every existing install) must NOT arrive with screen capture
                # available. `bool()` so a truthy-string hand-edit can't smuggle a
                # non-bool into the gate the route reads.
                screen_share_enabled=bool(dashboard_data.get("screen_share_enabled", False)),
                # `bool(...)`, NOT `_guard_flag` — a guard flag fails ON, which on upgrade would
                # hand every existing install a lossy re-render path it never asked for.
                document_editing=bool(dashboard_data.get("document_editing", False)),
                terminal=dashboard_data.get("terminal", {"enabled": True}),
            ),
            legibility=LegibilityConfig(
                discover_tips=bool(legibility_data.get("discover_tips", True)),
                context_adapters=bool(legibility_data.get("context_adapters", False)),
            ),
            ambient=AmbientConfig(
                tiles_enabled=bool(ambient_data.get("tiles_enabled", True)),
                max_tiles=_safe_int(ambient_data.get("max_tiles"), 12),
                default_refresh_ttl_secs=_safe_int(
                    ambient_data.get("default_refresh_ttl_secs"), 900
                ),
                genui_enabled=bool(ambient_data.get("genui_enabled", True)),
            ),
            companion=CompanionConfig(
                # Opt-in: a plain read defaulting False — a gateway that advertised
                # itself on the LAN when config is unreadable would announce a service
                # the user never asked to expose.
                discovery_enabled=bool(companion_data.get("discovery_enabled", False)),
                instance_name=str(companion_data.get("instance_name", "") or ""),
            ),
            buddy=BuddyConfig(
                # Opt-in, as the approved update asks: a plain read defaulting False, so an
                # unreadable config shows no buddy rather than one nobody turned on.
                show=buddy_data.get("show", False) is True,
                window=buddy_data.get("window", True) is not False,
                tray=buddy_data.get("tray", True) is not False,
                dock=buddy_data.get("dock", True) is not False,
                notifications=buddy_data.get("notifications", True) is not False,
                away_after_secs=_buddy_away(buddy_data.get("away_after_secs")),
            ),
            browse=BrowseConfig(
                # Opt-in for the same reason `discovery_enabled` directly above is: a plain
                # read defaulting False. A malformed config must not make the target that
                # inherits the operator's live logins available.
                user_browser_enabled=bool(browse_data.get("user_browser_enabled", False)),
            ),
            mobile=MobileConfig(
                # Unknown spelling → the DEFAULT transport, not "none": a typo in the
                # backend name must not silently turn off the approval push a user is
                # relying on, and `push.deliver` is already a no-op without keys.
                # 🪤 `or "webpush"` is LOAD-BEARING, not defensive. `"none"` is a legal
                # value of this enum, and `_safe_choice` stringifies its input — so a
                # MISSING key (or an explicit JSON null) arrives as `str(None)` == "none",
                # lands inside `PUSH_BACKENDS`, and silently turns push OFF for every
                # install that never wrote the section. Measured, not theorised: without
                # this, a fresh `AppConfig.load()` reported `push_backend='none'`.
                push_backend=_safe_choice(
                    mobile_data.get("push_backend") or "webpush", PUSH_BACKENDS, "webpush"
                ),
                # Kept verbatim. https is enforced where it can be EXPLAINED (the PATCH
                # write path) and where it matters (`push.send_ntfy` refuses a non-https
                # destination) rather than silently blanked here.
                ntfy_topic_url=str(mobile_data.get("ntfy_topic_url", "") or "").strip(),
                # Same treatment as ntfy_topic_url directly above: kept verbatim, and
                # `push.send_relay` is the fail-closed non-https refusal point.
                relay_url=str(mobile_data.get("relay_url", "") or "").strip(),
            ),
            local_models=LocalModelsConfig(
                # Clamped to a real percentage: a threshold of 0 would warn permanently
                # and one above 100 could never warn, and both read as "the bar is broken".
                pressure_warn_pct=min(
                    100, max(1, _safe_int(local_models_data.get("pressure_warn_pct"), 85))
                ),
                # 0 is a coherent choice ("never respawn"); negative is not.
                sidecar_restart_max=max(
                    0, _safe_int(local_models_data.get("sidecar_restart_max"), 3)
                ),
                # Clamped to the same 0-64 GB window the PATCH allowlist enforces: a
                # negative reserve would hand the fit verdict MORE memory than the machine
                # has, and a reserve larger than any real machine would make every model
                # read as unrunnable. The PATCH path rejects out-of-range edits outright;
                # this clamp only exists so a hand-edited config.json still loads.
                memory_reserve_gb=min(
                    64.0, max(0.0, _safe_float(local_models_data.get("memory_reserve_gb"), 3.0))
                ),
                # The filter default is ON: a plain read, since an unreadable value should
                # leave the shipped default rather than dumping an unrunnable catalog on a
                # small machine.
                hide_unrunnable_models=bool(local_models_data.get("hide_unrunnable_models", True)),
                # Clamped to a full day: 0 is a coherent "always re-check" choice; a negative
                # value is not, and an absurd upper bound would pin a stale verdict for years.
                # The PATCH allowlist enforces the same 0–86400 window; this clamp only exists
                # so a hand-edited config.json still loads.
                whoami_ttl_s=min(
                    86400, max(0, _safe_int(local_models_data.get("whoami_ttl_s"), 600))
                ),
                # Floored at 5s (a real call needs a moment) and capped at 10 minutes
                # (past that a hung model Test should just fail) — the same window the PATCH
                # allowlist enforces.
                selftest_timeout_s=min(
                    600, max(5, _safe_int(local_models_data.get("selftest_timeout_s"), 90))
                ),
            ),
            # Each clamped to the window the PATCH allowlist enforces, so a hand-edited file still
            # loads as limits that work: a time limit of a few seconds would stop every background
            # call before a model could answer, and an output limit of a few tokens would cut every
            # answer short.
            background=BackgroundConfig(
                call_timeout_secs=min(
                    3600.0,
                    max(30.0, _safe_float(background_data.get("call_timeout_secs"), 300.0)),
                ),
                max_output_tokens=min(
                    65536, max(512, _safe_int(background_data.get("max_output_tokens"), 4096))
                ),
                busy_model_wait_secs=min(
                    300.0,
                    max(0.0, _safe_float(background_data.get("busy_model_wait_secs"), 15.0)),
                ),
            ),
            sources=SourcesConfig(
                enabled=bool(sources_data.get("enabled", True)),
                poll_interval_default_secs=_safe_int(
                    sources_data.get("poll_interval_default_secs"), 3600
                ),
                network_floor_secs=_safe_int(sources_data.get("network_floor_secs"), 900),
                max_sources=_safe_int(sources_data.get("max_sources"), 100),
                max_items_per_poll=_safe_int(sources_data.get("max_items_per_poll"), 50),
            ),
            packs=PacksConfig(
                skill_catalogs=[
                    SkillCatalogConfig(
                        name=str(c.get("name", "")),
                        url=str(c.get("url", "")),
                        kind=str(c.get("kind", "index") or "index"),
                    )
                    for c in packs_data.get("skill_catalogs", [])
                    if isinstance(c, dict) and str(c.get("url", "")).strip()
                ],
                # Guard polarity: the fingerprint surface only ever PROPOSES, so an
                # unreadable value must not silently disable it — missing/garbage ⇒ ON.
                fingerprint_enabled=_guard_flag(packs_data.get("fingerprint_enabled")),
            ),
            apps=AppsConfig(
                # No _guard_flag/_expose_flag here, and that is measured, not lazy: the
                # schema type-gate earlier in load() has ALREADY replaced any non-bool at
                # this path with the field's dataclass default (`_apply_field_default`, the
                # "using default" warning), so by the time this line runs the value is a
                # real bool or the key is absent. A polarity helper could only ever see a
                # bool — a branch that cannot run is worse than no branch.
                #
                # The consequence, stated plainly because this flag's True is what adds a
                # default NETWORK source: a corrupted value resolves to the SHIPPED default
                # (registry on), not to off. That is the platform-wide config policy, not a
                # decision of this field — and the resulting source is visible in the Store
                # and removable there.
                registry_source_enabled=bool(apps_data.get("registry_source_enabled", True)),
                # Same polarity reasoning: a corrupted value resolves to the SHIPPED default
                # (bundled source listed). Losing the Store's only source on an unreadable
                # config is the worse failure, and the listing is disclosed on the surface
                # that triggers the fetch plus refusable from Settings → Apps.
                bundled_source_enabled=bool(apps_data.get("bundled_source_enabled", True)),
            ),
            hooks=data.get("hooks", {}),
            agents=agents,
            default_agent=default_agent_val,
            memory_stores=memory_stores,
            updates=UpdatesConfig(
                channel=updates_channel,
                pin=str(updates_data.get("pin", "") or ""),
                auto=updates_auto,
                # Plain read defaulting True: an unreadable value should leave the shipped
                # behavior (checks run) rather than silently going dark.
                check_enabled=bool(updates_data.get("check_enabled", True)),
                # Clamped to the same [1, 168] window `_EDITABLE_CONFIG` enforces on the
                # PATCH path, so a hand-edited config.json and the dashboard agree.
                check_interval_hours=min(
                    168, max(1, _safe_int(updates_data.get("check_interval_hours"), 12))
                ),
                last_version=str(updates_data.get("last_version", "") or ""),
            ),
            timezone=data.get("timezone", ""),
            snapshot_dir=data.get("snapshot_dir", ""),
            durability=DurabilityConfig(
                # Guard polarity: losing scheduled backups because a value was
                # unreadable is the failure this whole feature exists to prevent.
                auto_backup=_guard_flag(durability_data.get("auto_backup")),
                keep_daily=_safe_int(durability_data.get("keep_daily"), 14),
                keep_weekly=_safe_int(durability_data.get("keep_weekly"), 8),
                keep_monthly=_safe_int(durability_data.get("keep_monthly"), 12),
                restore_drills=_guard_flag(durability_data.get("restore_drills")),
                # Time-travel is fail-OPEN like the backups above and for the same
                # reason: it is a purely local, secret-excluding history, so the risk
                # of it running when config is unreadable is a few git commits, while
                # the risk of it NOT running is the unrecoverable edit this feature exists
                # to prevent.
                time_travel=_guard_flag(durability_data.get("time_travel")),
                # Sync is fail-CLOSED (unlike backups): a sync surface that turns itself
                # on when config is unreadable would move data off-box unexpectedly, so a
                # missing/garbage value reads False, not True.
                sync_enabled=bool(durability_data.get("sync_enabled", False)),
                sync_transport=str(durability_data.get("sync_transport", "") or ""),
                sync_stale_after_secs=_safe_int(durability_data.get("sync_stale_after_secs"), 900),
                # Encryption is fail-CLOSED in the same spirit: an unreadable or off-scale
                # value falls back to "auto" (per-transport default, ON for third-party
                # storage), never to "off". A typo must not silently disable a security
                # control on a path that moves the whole home off-machine.
                sync_encrypt=_safe_choice(
                    durability_data.get("sync_encrypt", "auto"), ("auto", "on", "off"), "auto"
                ),
            ),
            proactive=ProactiveConfig(
                # Both switches are fail-closed: an unreadable value reads False, so a
                # corrupt config can never start collecting or acting on its own.
                triage_enabled=bool(proactive_data.get("triage_enabled", False)),
                digest_schedule=str(proactive_data.get("digest_schedule", "") or "0 8 * * *"),
                auto_execute_enabled=bool(proactive_data.get("auto_execute_enabled", False)),
                max_auto_actions_per_run=_safe_int(
                    proactive_data.get("max_auto_actions_per_run"), 5
                ),
                # The gate is the spend floor, so it fails OPEN (on) — an unreadable
                # value must not silently send every collected item to the model.
                classifier_gate_enabled=bool(proactive_data.get("classifier_gate_enabled", True)),
                decision_default_horizon_days=_safe_int(
                    proactive_data.get("decision_default_horizon_days"), 90
                ),
            ),
            evals=EvalsConfig(
                enabled=bool(evals_data.get("enabled", False)),
                study_default_k=_safe_int(evals_data.get("study_default_k"), 5),
                judge_agreement_floor=_safe_float(evals_data.get("judge_agreement_floor"), 0.6),
                ablation_cadence_days=_safe_int(evals_data.get("ablation_cadence_days"), 30),
                bakeoff_capture_enabled=bool(evals_data.get("bakeoff_capture_enabled", False)),
                default_budget_usd=float(evals_data.get("default_budget_usd", 0.0) or 0.0),
                benchmark_model_ref=str(evals_data.get("benchmark_model_ref", "") or "").strip(),
            ),
            inbox=InboxConfig(
                enabled=bool(inbox_data.get("enabled", False)),
                user_id=str(inbox_data.get("user_id", "")),
                watched_channels=[
                    str(c) for c in inbox_data.get("watched_channels", []) if isinstance(c, str)
                ],
                poll_interval_seconds=max(30, int(inbox_data.get("poll_interval_seconds", 60))),
                style_rules=[
                    str(r) for r in inbox_data.get("style_rules", []) if isinstance(r, str)
                ],
                sort_messages=bool(inbox_data.get("sort_messages", True)),
                test_mode=bool(inbox_data.get("test_mode", False)),
                engagement_ranking_enabled=bool(
                    inbox_data.get("engagement_ranking_enabled", False)
                ),
                engagement_half_life_days=float(
                    inbox_data.get("engagement_half_life_days", 0.0) or 0.0
                ),
            ),
            rooms=RoomsConfig(
                enabled=bool(rooms_data.get("enabled", False)),
                # Clamped, not merely parsed: a 0 here would mean "inherit" to
                # every room whose own budget is 0 and resolve to an unbounded
                # loop, so the inheritable default can never itself be 0.
                round_budget=max(1, _safe_int(rooms_data.get("round_budget"), 6)),
                max_members=max(1, _safe_int(rooms_data.get("max_members"), 8)),
            ),
            tools=ToolsConfig(
                projection_rules=[
                    ProjectionRuleConfig(
                        name=str(r.get("name", "")),
                        match_regex=str(r.get("match_regex", "")),
                        strategy=str(r.get("strategy", "log")),
                        head=_safe_int(r.get("head") or 0, 0),
                        tail=_safe_int(r.get("tail") or 0, 0),
                        keep=str(r.get("keep", "")),
                        skip=str(r.get("skip", "")),
                        count=str(r.get("count", "")),
                    )
                    for r in tools_data.get("projection_rules", [])
                    if isinstance(r, dict) and str(r.get("match_regex", "")).strip()
                ],
                bg_compress_enabled=bool(tools_data.get("bg_compress_enabled", True)),
                bg_compress_idle_days=float(tools_data.get("bg_compress_idle_days", 7.0)),
                groups_enabled=bool(tools_data.get("groups_enabled", False)),
                group_defaults={
                    str(k): [str(g) for g in v if isinstance(g, str)]
                    for k, v in (tools_data.get("group_defaults") or {}).items()
                    if isinstance(k, str) and isinstance(v, list)
                },
            ),
            feedback=FeedbackConfig(
                enabled=bool(feedback_data.get("enabled", True)),
                retire_threshold=float(feedback_data.get("retire_threshold", 0.4)),
                min_n=int(feedback_data.get("min_n", 5)),
                window_days=int(feedback_data.get("window_days", 90)),
            ),
            external_access=ExternalAccessConfig(
                # Fail-CLOSED via `_expose_flag` at EVERY layer: only an explicit
                # true-spelling opens anything. Plain `bool()` would read the string
                # "false" as True — which on an inbound surface is a network exposure,
                # not a cosmetic parse bug.
                enabled=_expose_flag(external_access_data.get("enabled")),
                # Spelled out one surface and one FIELD at a time, NOT built by a
                # `**{s: … for s in EXTERNAL_ACCESS_SURFACES}` comprehension. The
                # comprehension worked at runtime and `test_point_b_load_maps_every_field`
                # proved it, but `config-four-points` — the scanner that exists precisely
                # to catch a `_meta`-bearing field missing from this mapping — cannot see
                # a field name that only exists as a loop variable, and reported all five
                # surfaces (then `allow_remote`) as unmapped. The rule this mapping is the
                # subject of has to be able to read it. Ten named lines are the cost, and
                # adding a sixth surface now fails loudly here instead of being swept in.
                openai=ExternalAccessSurfaceConfig(
                    enabled=_expose_flag(
                        _ea_surface_data(external_access_data, "openai").get("enabled")
                    ),
                    allow_remote=_expose_flag(
                        _ea_surface_data(external_access_data, "openai").get("allow_remote")
                    ),
                ),
                mcp=ExternalAccessSurfaceConfig(
                    enabled=_expose_flag(
                        _ea_surface_data(external_access_data, "mcp").get("enabled")
                    ),
                    allow_remote=_expose_flag(
                        _ea_surface_data(external_access_data, "mcp").get("allow_remote")
                    ),
                ),
                a2a=ExternalAccessSurfaceConfig(
                    enabled=_expose_flag(
                        _ea_surface_data(external_access_data, "a2a").get("enabled")
                    ),
                    allow_remote=_expose_flag(
                        _ea_surface_data(external_access_data, "a2a").get("allow_remote")
                    ),
                ),
                capture=CaptureSurfaceConfig(
                    enabled=_expose_flag(
                        _ea_surface_data(external_access_data, "capture").get("enabled")
                    ),
                    allow_remote=_expose_flag(
                        _ea_surface_data(external_access_data, "capture").get("allow_remote")
                    ),
                    retention_days=int(_capture_retention(external_access_data)),
                    upstream_allowlist=_str_list(
                        _ea_surface_data(external_access_data, "capture").get("upstream_allowlist")
                    ),
                ),
                bridge=ExternalAccessSurfaceConfig(
                    enabled=_expose_flag(
                        _ea_surface_data(external_access_data, "bridge").get("enabled")
                    ),
                    allow_remote=_expose_flag(
                        _ea_surface_data(external_access_data, "bridge").get("allow_remote")
                    ),
                ),
                public_url=str(external_access_data.get("public_url", "") or ""),
                rate_rps=_num(external_access_data.get("rate_rps"), 1.0),
                rate_burst=int(_num(external_access_data.get("rate_burst"), 20)),
                rate_concurrent=int(_num(external_access_data.get("rate_concurrent"), 4)),
                auto_disable_after_breaches=int(
                    _num(external_access_data.get("auto_disable_after_breaches"), 10)
                ),
                # Mirrored from the SAME resolution as capture.retention_days above, so
                # the legacy flat spelling and the nested field cannot drift. Without
                # this, the shipped ExternalAccessPanel control (which writes the flat
                # key) would be inert against the pruner (which reads the nested one) —
                # a wired-but-wrong control, the worse of the two failures available
                # while the flat key's PATCH entry and frontend control still exist.
                capture_retention_days=int(_capture_retention(external_access_data)),
            ),
            agents_routing=AgentsRoutingConfig(
                enabled=bool(agents_routing_data.get("enabled", True)),
                min_confidence=float(agents_routing_data.get("min_confidence", 0.62)),
                cooldown_hours=float(agents_routing_data.get("cooldown_hours", 24.0)),
            ),
            planning=PlanningConfig(
                scratchpad_path=str(planning_data.get("scratchpad_path", "") or ""),
            ),
            skills=SkillsConfig(
                max_triggered=int(skills_data.get("max_triggered", 3)),
                auto_create_from_sessions=bool(skills_data.get("auto_create_from_sessions", False)),
                auto_refine_on_deviation=bool(skills_data.get("auto_refine_on_deviation", False)),
                auto_min_tool_calls=int(skills_data.get("auto_min_tool_calls", 5)),
                auto_similarity_threshold=float(skills_data.get("auto_similarity_threshold", 0.85)),
                progressive_disclosure_threshold=int(
                    skills_data.get("progressive_disclosure_threshold", 2)
                ),
            ),
            workflows=WorkflowsConfig(
                enabled=bool(workflows_data.get("enabled", True)),
                self_schedule_max_outstanding=_safe_int(
                    workflows_data.get("self_schedule_max_outstanding", 20), 20
                ),
                default_node_timeout_total_secs=_safe_int(
                    workflows_data.get("default_node_timeout_total_secs", 900), 900
                ),
                default_node_timeout_stall_secs=_safe_int(
                    workflows_data.get("default_node_timeout_stall_secs", 300), 300
                ),
                retention_per_def=_safe_int(workflows_data.get("retention_per_def", 100), 100),
                max_concurrent_llm_nodes=_safe_int(
                    workflows_data.get("max_concurrent_llm_nodes", 4), 4
                ),
                max_concurrent_io_nodes=_safe_int(
                    workflows_data.get("max_concurrent_io_nodes", 2), 2
                ),
                model_tier_reasoning=str(
                    workflows_data.get("model_tier_reasoning", "reasoning") or "reasoning"
                ),
                model_tier_standard=str(
                    workflows_data.get("model_tier_standard", "orchestration") or "orchestration"
                ),
                model_tier_fast=str(
                    workflows_data.get("model_tier_fast", "background") or "background"
                ),
                match_threshold=max(
                    0.0, min(1.0, _safe_float(workflows_data.get("match_threshold"), 0.62))
                ),
                surface_mode_default=_surface_mode_default(
                    workflows_data.get("surface_mode_default")
                ),
                max_materialized_per_foreach=_safe_int(
                    workflows_data.get("max_materialized_per_foreach", 20), 20
                ),
                confirmation_ttl_secs=_safe_int(
                    workflows_data.get("confirmation_ttl_secs", 7 * 24 * 3600), 7 * 24 * 3600
                ),
                lease_ttl_secs=_safe_int(workflows_data.get("lease_ttl_secs", 900), 900),
                default_quiet_windows=str(
                    workflows_data.get("default_quiet_windows", "") or ""
                ).strip(),
                duty_gate_default=str(workflows_data.get("duty_gate_default", "") or "").strip(),
                workspace_default_mode=_workspace_default_mode(
                    workflows_data.get("workspace_default_mode")
                ),
                workspace_teardown_on_expiry=bool(
                    workflows_data.get("workspace_teardown_on_expiry", True)
                ),
            ),
            learning=LearningConfig(
                enabled=bool(learning_data.get("enabled", True)),
                min_tool_calls=int(learning_data.get("min_tool_calls", 4)),
                correction_heuristic=bool(learning_data.get("correction_heuristic", True)),
                surface_chip=bool(learning_data.get("surface_chip", True)),
                skill_ladder=bool(learning_data.get("skill_ladder", True)),
                min_evidence=int(learning_data.get("min_evidence", 3) or 3),
                # 0.0 is a MEANINGFUL value here (inject anything that exists), so this
                # one cannot use the `or default` idiom its integer siblings share —
                # that would silently rewrite a deliberate "no gate" into the default.
                min_lesson_confidence=_safe_float(learning_data.get("min_lesson_confidence"), 0.5),
                staging_enabled=bool(learning_data.get("staging_enabled", True)),
                self_model_enabled=bool(learning_data.get("self_model_enabled", True)),
                context_budget_tokens=int(learning_data.get("context_budget_tokens", 4000) or 4000),
                curator_enabled=bool(learning_data.get("curator_enabled", True)),
                propose_quota_per_run=int(learning_data.get("propose_quota_per_run", 5) or 5),
                replay_enabled=bool(learning_data.get("replay_enabled", False)),
                # `max(0.0, …)` rather than a bare float: a NEGATIVE ceiling would pass the
                # `<= 0.0` check in `replay.replay_budget` and read as "off", which is the safe
                # direction, but it would also reach `Budget(max_dollars=-1)` if anything else
                # ever read the field — and `Budget.is_unlimited` treats that as unlimited.
                replay_max_dollars=max(
                    0.0, _safe_float(learning_data.get("replay_max_dollars"), 0.0)
                ),
                run_end_enabled=bool(learning_data.get("run_end_enabled", True)),
                attribution_enabled=bool(learning_data.get("attribution_enabled", True)),
                identity_report_cadence=_identity_report_cadence(
                    learning_data.get("identity_report_cadence", "monthly")
                ),
            ),
            knowledge=KnowledgeConfig(
                require_citations=bool(knowledge_data.get("require_citations", True)),
                report_budget_chars=int(knowledge_data.get("report_budget_chars", 40000) or 40000),
                default_ttl=str(knowledge_data.get("default_ttl", "") or ""),
                max_mentions_per_claim=int(knowledge_data.get("max_mentions_per_claim", 20) or 20),
                synthesis_window=int(knowledge_data.get("synthesis_window", 20) or 20),
                embed_batch_size=int(knowledge_data.get("embed_batch_size", 32) or 32),
                embed_retry_budget=int(knowledge_data.get("embed_retry_budget", 3) or 3),
                maintenance_max_staleness_secs=int(
                    knowledge_data.get("maintenance_max_staleness_secs", 900) or 900
                ),
                # The three edge knobs. config.json is hand-editable and the
                # `_EDITABLE_CONFIG` bounds only guard the PATCH path, so each one enforces its
                # own floor here. A cosine floor of zero (or below) is not a LOOSER floor, it is
                # NO floor — every item becomes every other item's neighbour and the edge set
                # degenerates into "an arbitrary K per item" — so <= 0 resolves to the shipped
                # default rather than clamping to 0.0, while a value above 1.0 (unsatisfiable
                # for a cosine) clamps down to 1.0 = "near-identical only", which is at least a
                # coherent thing to have asked for.
                similarity_min_score=min(
                    1.0,
                    max(0.0, _safe_float(knowledge_data.get("similarity_min_score"), 0.55)) or 0.55,
                ),
                # Zero edges per item disables the pass without saying so, so 0 takes the
                # shipped default like its siblings in this block; a NEGATIVE is a typo with no
                # reading at all and clamps to the minimum useful value instead.
                similarity_top_k=max(1, _safe_int(knowledge_data.get("similarity_top_k"), 8) or 8),
                similarity_degree_cap=max(
                    1, _safe_int(knowledge_data.get("similarity_degree_cap"), 32) or 32
                ),
                consolidate_min_cluster=int(knowledge_data.get("consolidate_min_cluster", 5) or 5),
                consolidate_min_hours=_safe_int(knowledge_data.get("consolidate_min_hours"), 6),
                session_brief_max_tokens=_safe_int(
                    knowledge_data.get("session_brief_max_tokens"), 800
                ),
                auto_ingest_artifacts=bool(knowledge_data.get("auto_ingest_artifacts", True)),
                # Same three-valued vocabulary as `memory.vault_mode` (one tuple,
                # `MEMORY_VAULT_MODES`, not a second spelling), and it fails to `off` rather
                # than to the legacy back-read `_vault_mode` does: there is no retired flag to
                # inherit here, and an unreadable value must never START writing a projection
                # of the user's library to a path nobody confirmed.
                vault_mode=(
                    str(knowledge_data.get("vault_mode", "") or "").strip().lower()
                    if str(knowledge_data.get("vault_mode", "") or "").strip().lower()
                    in MEMORY_VAULT_MODES
                    else "off"
                ),
                vault_path=str(knowledge_data.get("vault_path", "") or "knowledge-vault"),
                # Same `or <default>` idiom as `max_mentions_per_claim` /
                # `synthesis_window` above: an unset or zero window falls back to the
                # shipped default; `_EDITABLE_CONFIG` bounds the PATCH path separately.
                rerank_enabled=bool(knowledge_data.get("rerank_enabled", False)),
                rerank_candidates=int(knowledge_data.get("rerank_candidates", 20) or 20),
                # #1783. `_safe_int` + a floor of 1, not the `or <default>` idiom above: these
                # two were read raw out of config.json for their whole life, so a file already
                # carrying a string or a 0 exists in the wild, and both values divide the turn
                # budget — a 0 here would offer no cards at all while reporting success.
                fetch_top_n=max(1, _safe_int(knowledge_data.get("fetch_top_n"), 3) or 3),
                fetch_max_tokens=max(
                    1, _safe_int(knowledge_data.get("fetch_max_tokens"), 4096) or 4096
                ),
            ),
            security=SecurityConfig(
                denied_commands=[
                    str(p) for p in security_data.get("denied_commands", []) if isinstance(p, str)
                ],
                # `is True`, NOT `bool(...)`: this gate decides where SECRETS are written, and
                # `bool("false")` is True. Every other boolean here coerces truthiness, which is
                # fine for a feature switch; a hand-edited `"credential_keychain": "false"` that
                # turned the keychain ON is not. Only a real JSON `true` opts in — the
                # fail-closed direction is `.env` at 0600.
                credential_keychain=security_data.get("credential_keychain") is True,
                # `is True` for the same reason: this switch lets a command past the baseline,
                # and a hand-edited `"allow_git_push": "false"` must not turn it on.
                allow_git_push=security_data.get("allow_git_push") is True,
                egress=EgressConfig(
                    allow_hosts=[
                        dialled_entry(h)
                        for h in (security_data.get("egress", {}) or {}).get("allow_hosts", [])
                        if isinstance(h, str)
                    ],
                    deny_hosts=[
                        dialled_entry(h)
                        for h in (security_data.get("egress", {}) or {}).get("deny_hosts", [])
                        if isinstance(h, str)
                    ],
                    allow_private=bool(
                        (security_data.get("egress", {}) or {}).get("allow_private", False)
                    ),
                ),
                autonomy_denylist=[
                    d
                    for d in (security_data.get("autonomy_denylist", []) or [])
                    if isinstance(d, dict)
                ],
                # An ALLOWLIST of MCP server names, so the filter direction is the
                # fail-closed one: a non-string entry is dropped rather than coerced, and
                # a blank name is dropped too — `""` would otherwise sit in the list
                # matching nothing while making the grant list look non-empty.
                mcp_elicitation_servers=[
                    s.strip()
                    for s in (security_data.get("mcp_elicitation_servers", []) or [])
                    if isinstance(s, str) and s.strip()
                ],
                # An allowlist too, filtered the same fail-closed way.
                outside_home=[
                    s.strip()
                    for s in (security_data.get("outside_home", []) or [])
                    if isinstance(s, str) and s.strip()
                ],
            ),
            auth=AuthConfigSection(
                login_enabled=bool(auth_data.get("login_enabled", False)),
                session_ttl=str(auth_data.get("session_ttl", "30d") or "30d"),
                require_totp=bool(auth_data.get("require_totp", False)),
                # Clamped, not rejected: a hand-edited 0 would mean "lock out on the zeroth
                # failure", i.e. nobody can ever log in. Floor at 1, and `_safe_int` so a
                # non-numeric typo falls back to the default instead of raising out of
                # load() — a config file that cannot be parsed is a bricked gateway.
                lockout_threshold=max(1, _safe_int(auth_data.get("lockout_threshold", 5), 5)),
                lockout_window=str(auth_data.get("lockout_window", "15m") or "15m"),
            ),
            # Routing: explicit field-by-field
            # mapping — an omission here is a silently dropped setting, which is why the
            # round-trip test exists. Every number is floored so a typo degrades to something
            # workable instead of, say, a zero timeout that fails every local attempt.
            routing=RoutingConfig(
                enabled=bool(routing_data.get("enabled", False)),
                local_timeout_secs=max(
                    0.0, _safe_float(routing_data.get("local_timeout_secs", 20.0), 20.0)
                ),
                min_samples=max(1, _safe_int(routing_data.get("min_samples", 5), 5)),
                weights=RoutingWeightsConfig(
                    success=max(0.0, _safe_float(routing_weights_data.get("success", 0.60), 0.60)),
                    feedback=max(
                        0.0, _safe_float(routing_weights_data.get("feedback", 0.40), 0.40)
                    ),
                ),
                hysteresis=max(0.0, _safe_float(routing_data.get("hysteresis", 0.05), 0.05)),
                cloud_quality_margin=max(
                    0.0, _safe_float(routing_data.get("cloud_quality_margin", 0.10), 0.10)
                ),
                energy_sampling=bool(routing_data.get("energy_sampling", False)),
                reproposal_cooldown_days=max(
                    0, _safe_int(routing_data.get("reproposal_cooldown_days", 14), 14)
                ),
            ),
            model_prices=ModelPricesConfig(overrides=price_overrides(data.get("model_prices"))),
            guardrails=GuardrailsConfig(
                budgets=BudgetConfig(
                    max_tokens_per_run=max(0, _ceiling(budgets_data, "max_tokens_per_run", int)),
                    max_tokens_per_day=max(0, _ceiling(budgets_data, "max_tokens_per_day", int)),
                    max_dollars_per_day=max(
                        0.0, _ceiling(budgets_data, "max_dollars_per_day", float)
                    ),
                ),
                breaker=BreakerConfig(
                    failure_threshold=max(1, _safe_int(breaker_data.get("failure_threshold"), 5)),
                    recovery_secs=max(0.0, _safe_float(breaker_data.get("recovery_secs"), 30.0)),
                ),
                # Floored at 1, not 0: the breaker compares `total_failures >
                # circuit_threshold`, so 0 would abort a run on its first failed tool
                # call. `_safe_int` so a typo falls back to the shipped 30 rather than
                # raising out of `load()`.
                loop_breaker=LoopBreakerConfig(
                    circuit_threshold=max(
                        1, _safe_int(loop_breaker_data.get("circuit_threshold", 30), 30)
                    ),
                ),
                # Rung-ladder thresholds. `_safe_int` + a floor on each, so a typo
                # cannot produce a bar of zero approvals (which would offer a promotion
                # to a type with no track record at all).
                autonomy=AutonomyConfig(
                    clean_approvals=max(1, _safe_int(autonomy_data.get("clean_approvals", 10), 10)),
                    min_days=max(0, _safe_int(autonomy_data.get("min_days", 7), 7)),
                    max_rejections=max(0, _safe_int(autonomy_data.get("max_rejections", 0), 0)),
                    cooldown_days=max(0, _safe_int(autonomy_data.get("cooldown_days", 14), 14)),
                    evidence_window_days=max(
                        1, _safe_int(autonomy_data.get("evidence_window_days", 30), 30)
                    ),
                ),
                scan_mode=(
                    str(guardrails_data.get("scan_mode", "redact"))
                    if guardrails_data.get("scan_mode", "redact") in ("warn", "redact", "block")
                    else "redact"
                ),
            ),
            voice=VoiceConfig(
                # Convenience knobs, not guards: an empty/malformed phrase list falls
                # back to the shipped defaults so hands-free mode stays operable, and
                # each boolean parses as a plain bool with its documented default.
                confirmation_phrases=(
                    _voice_phrases(voice_data.get("confirmation_phrases"))
                    or list(DEFAULT_CONFIRMATION_PHRASES)
                ),
                exit_phrases=(
                    _voice_phrases(voice_data.get("exit_phrases")) or list(DEFAULT_EXIT_PHRASES)
                ),
                # A blank or non-string chord falls back to the shipped default rather
                # than storing "" — an empty accelerator binds nothing, which would make
                # push-to-talk silently do nothing with no error anywhere. The GRAMMAR is
                # not second-guessed here: the shell refuses an unbindable chord with a
                # reason the Settings control shows, which is a better place to say so
                # than a config load that has no user watching it.
                push_to_talk_chord=(
                    str(voice_data.get("push_to_talk_chord") or "").strip()
                    or DEFAULT_PUSH_TO_TALK_CHORD
                ),
                echo_filter_enabled=bool(voice_data.get("echo_filter_enabled", True)),
                duplex_mute_enabled=bool(voice_data.get("duplex_mute_enabled", True)),
                clean_for_speech_enabled=bool(voice_data.get("clean_for_speech_enabled", True)),
                voice_disclaimer_enabled=bool(voice_data.get("voice_disclaimer_enabled", True)),
                session_map_audio_enabled=bool(voice_data.get("session_map_audio_enabled", False)),
            ),
            resilience=ResilienceConfig(
                # Guard-class: parse fail-safe — missing/unknown ⇒ enabled.
                doctor_enabled=_guard_flag(resilience_data.get("doctor_enabled")),
                degraded_indicator=_guard_flag(resilience_data.get("degraded_indicator")),
                mid_turn_policy=(
                    str(resilience_data.get("mid_turn_policy", "queue"))
                    if resilience_data.get("mid_turn_policy", "queue")
                    in ("queue", "steer", "cancel_and_replace")
                    else "queue"
                ),
                cancel_replace_min_interval_secs=max(
                    0.0, float(resilience_data.get("cancel_replace_min_interval_secs", 2.0))
                ),
                # Its numbers read safely: three keys deep, the validator leaves text for them.
                remediation=RemediationConfig(
                    enabled=_guard_flag(remedy.get("enabled")),
                    target_score=max(0, min(100, _safe_int(remedy.get("target_score"), 90))),
                    max_cost_usd=max(0.0, _safe_float(remedy.get("max_cost_usd"), 1.0)),
                    idle_minutes_healthy=max(1, _safe_int(remedy.get("idle_minutes_healthy"), 60)),
                    tick_minutes_degraded=max(1, _safe_int(remedy.get("tick_minutes_degraded"), 5)),
                ),
            ),
            sandbox=SandboxConfig(
                nofile=max(0, _safe_int(sandbox_data.get("nofile", 4096), 4096)),
                max_pids=max(0, _safe_int(sandbox_data.get("max_pids", 0), 0)),
                max_rss_mb=max(0, _safe_int(sandbox_data.get("max_rss_mb", 0), 0)),
                # Parsed fail-OFF, the same belt-and-braces the numeric siblings above use:
                # the derived JSON_SCHEMA already strips a non-boolean here, and load()
                # still coerces so an opt-in tier's ambiguity resolves to "not opted in".
                # `bool("false")` is True in Python — exactly the trap `_expose_flag` avoids.
                cgroup_scopes=_expose_flag(sandbox_data.get("cgroup_scopes")),
                env_passthrough=[
                    str(n).strip()
                    for n in (sandbox_data.get("env_passthrough") or [])
                    if str(n).strip()
                ],
            ),
            checkpoints=CheckpointsConfig(
                enabled=bool(checkpoints_data.get("enabled", True)),
                max_mb=max(0, _safe_int(checkpoints_data.get("max_mb", 200), 200)),
                max_turns=max(1, _safe_int(checkpoints_data.get("max_turns", 50), 50)),
                max_file_mb=max(0, _safe_int(checkpoints_data.get("max_file_mb", 8), 8)),
            ),
            observe_max_messages=max(1, int(data.get("observe_max_messages", 200))),
            observe_ttl_hours=max(0.0, float(data.get("observe_ttl_hours", 168.0))),
        )

        # Bring the parsed config up to the current shape. IN MEMORY ONLY: `load()` is a
        # pure read, so a module that merely reads config — including one imported during
        # pytest collection, before any fixture exists — can never rewrite the user's
        # `config.json`. The PERSISTING counterpart is
        # `personalclaw.config.migrations.load_and_persist_migrations()`, called from the
        # gateway's own boot path (`cli_server._boot_config`).
        #
        # The starting point `save()` diffs against is taken BEFORE migrating, so a save persists
        # the migration as a change like any other rather than treating it as already on disk.
        _read_from(cls._loaded(cfg), path, raw)
        try:
            from personalclaw.config.migrations import apply_config_migrations

            migrated = apply_config_migrations(cfg)
        except Exception as e:  # noqa: BLE001
            # A failed migration degrades to "read the config as written"; it never
            # blocks a read.
            logger.warning("Config migration failed: %s", e)
            migrated = False

        return cfg, migrated

    def to_dict(self) -> dict:
        """Serialize config to the JSON structure used by config.json."""
        from dataclasses import asdict

        d: dict = {
            "agent": asdict(self.agent),
            "sandbox": asdict(self.sandbox),
            "checkpoints": asdict(self.checkpoints),
            "session": asdict(self.session),
            "memory": asdict(self.memory),
            "dashboard": asdict(self.dashboard),
            "legibility": asdict(self.legibility),
            "ambient": asdict(self.ambient),
            "companion": asdict(self.companion),
            "buddy": asdict(self.buddy),
            "browse": asdict(self.browse),
            "mobile": asdict(self.mobile),
            "local_models": asdict(self.local_models),
            "background": asdict(self.background),
            "sources": asdict(self.sources),
            "packs": asdict(self.packs),
            "apps": asdict(self.apps),
            "hooks": self.hooks,
            "agents": {name: asdict(agent_cfg) for name, agent_cfg in self.agents.items()},
            "default_agent": self.default_agent,
            "memory_stores": {name: asdict(ms_cfg) for name, ms_cfg in self.memory_stores.items()},
            "inbox": asdict(self.inbox),
            "rooms": asdict(self.rooms),
            "tools": asdict(self.tools),
            "feedback": asdict(self.feedback),
            "external_access": asdict(self.external_access),
            "agents_routing": asdict(self.agents_routing),
            "planning": asdict(self.planning),
            "loops": asdict(self.loops),
            "skills": asdict(self.skills),
            "workflows": asdict(self.workflows),
            "learning": asdict(self.learning),
            "knowledge": asdict(self.knowledge),
            "security": asdict(self.security),
            "auth": asdict(self.auth),
            "guardrails": asdict(self.guardrails),
            "model_prices": asdict(self.model_prices),
            "routing": asdict(self.routing),
            "resilience": asdict(self.resilience),
            "voice": asdict(self.voice),
            "timezone": self.timezone,
            "updates": asdict(self.updates),
            "snapshot_dir": self.snapshot_dir,
            "durability": asdict(self.durability),
            "evals": asdict(self.evals),
            "proactive": asdict(self.proactive),
            # Channel-agnostic observe-buffer sizing — top-level keys (Slack config
            # lives in the slack-channel app's own store, not here).
            "observe_max_messages": self.observe_max_messages,
            "observe_ttl_hours": self.observe_ttl_hours,
        }
        return d

    def save(self) -> None:
        """Write what this config changed since it was loaded to ``config.json``.

        🔴 ONLY WHAT CHANGED, and under the config transaction (``config.transactions``). This
        used to serialise the whole object over the file, so an object loaded before another
        process saved put that process's field back to the value it had loaded — the gateway,
        the CLI and a second terminal each lost the others' settings, and every one of them
        printed success. Now the difference between the state it was loaded in and its state
        now is applied to the document as it is on disk at the moment of the write, while every
        other writer waits: distinct fields both survive, the same field is last writer wins.

        Every key this object does not model (``providers``, ``use_cases``, the legacy ``slack``
        block awaiting the channel app's one-time migration, and anything added next) stays as
        the file holds it — carried by the transaction, not by a list here (#951). An object
        built in memory (``AppConfig()``) has no earlier state, so it states the whole model. A
        save that changes nothing writes nothing; a save that changes something stamps ``meta``
        with the version and time. An unreadable file is refused
        (:class:`ConfigPreserveError`), and the webhook token reaches the file as a reference to
        the credential store, both inside the transaction.
        """
        from personalclaw.config.transactions import mutate_config

        pending = PendingConfigChanges(self)
        mutate_config(pending.apply)
        pending.commit()

    def load_credentials(self) -> dict[str, str]:
        """Load every stored credential, backend-transparently, plus env overrides.

        Union of both credential backends: ``.env`` (KEY=VALUE per line, ``#``
        comments, no quotes required, permissions repaired to 0600 on read) merged
        under the keychain, which wins on the key a partly-migrated install holds in
        both. Environment variables still override, as they always did.
        """
        # Imported HERE, not at module scope: `config.credentials` imports this module for
        # `AppConfig`/`env_path`, so a module-level import back would be a cycle. The
        # deferred direction is the safe one — by the time any credential is read, `loader`
        # is fully initialised.
        from personalclaw.config.credentials import _dotenv_credentials, _keychain_credentials

        creds: dict[str, str] = dict(_dotenv_credentials())
        creds.update(_keychain_credentials())

        for key, val in os.environ.items():
            # A channel's own owner key (``PERSONALCLAW_OWNER_ID_<PROVIDER>``) is named per
            # channel, so it is matched by prefix rather than listed.
            if val and (key in _CREDENTIAL_KEYS or key.startswith(f"{CRED_OWNER_ID}_")):
                creds[key] = val

        # Mirror NAMED credentials into the process environment, for this process and for a
        # child it starts with its own environment (`env.gateway_env`), such as an MCP server
        # of the owner's own from `mcp.json`. An agent CLI, the agent's shell, a hook, a cron
        # script, and an app's programs and MCP servers are started with the child allowlist
        # instead (`sandbox.build_child_env`), so they get none of these unless the owner
        # passes the name through in `sandbox.env_passthrough`. setdefault() preserves any
        # value the caller already set explicitly. An OWNED key (a provider's or an app
        # setting's secret) is read only through its settings reference, so it is never
        # exported — see `config.credentials.OWNED_KEY_PREFIX` — and neither is a name that
        # decides which programs run (`mirrored_into_the_environment`).
        from personalclaw.config.credentials import mirrored_into_the_environment

        for k, v in creds.items():
            if v and mirrored_into_the_environment(k):
                os.environ.setdefault(k, v)

        return creds

    def create_provider_factory(self) -> Callable:
        """Return a factory that creates ModelProvider instances from config.

        Provider resolution is delegated to the provider bridge, which reads the
        active model selected for the ``chat`` use case from
        ``~/.personalclaw/active_models.json`` and resolves it from the
        configured providers (config.json ``providers[]``). All model providers
        (ollama, anthropic, openai, vllm, bedrock) flow through that registry;
        ACP is the agent-runtime backend.
        """
        from personalclaw.providers.provider_bridge import (
            create_provider_factory as _create_ext_factory,
        )

        return _create_ext_factory("chat")


# ---------------------------------------------------------------------------
# Agent resolver and provider_agent validation
# ---------------------------------------------------------------------------


def resolve_agent_bindings(
    config: AppConfig,
    agent_name: str | None = None,
) -> ResolvedBindings:
    """Resolve workspace, memory store, and provider agent for a session.

    Resolution:
    1. If agent_name is given and exists in config.agents → use its bindings
    2. Otherwise use config.default_agent (guaranteed to exist by load())
    """
    import dataclasses as _dc

    # Step 1: explicit agent_name
    if agent_name and agent_name in config.agents:
        agent_cfg = config.agents[agent_name]
    elif config.default_agent and config.default_agent in config.agents:
        # Step 2: default_agent (guaranteed valid by load())
        agent_cfg = config.agents[config.default_agent]
    elif config.agents:
        # Defensive: default_agent not in agents, use first available
        first_name = next(iter(config.agents))
        logger.warning(
            "default_agent '%s' not found in agents, using '%s'",
            config.default_agent,
            first_name,
        )
        agent_cfg = config.agents[first_name]
    else:
        # No agents at all — return safe defaults
        logger.warning("No agents configured, using bare defaults")
        return ResolvedBindings(
            workspace_dir=workspace_root(),
            memory_store_name="",
            effective_memory_config=_dc.asdict(config.memory),
            provider_agent=config.default_agent,
        )

    # Resolve the agent's default working directory: an explicit raw path if
    # set, otherwise the workspace root. Memory is scoped by this cwd downstream.
    ws_dir = Path(agent_cfg.default_dir) if agent_cfg.default_dir else workspace_root()

    # Resolve memory store (empty = filesystem fallback scoped by cwd).
    # An explicitly-named store that doesn't exist falls back to the filesystem
    # store rather than a phantom name.
    store_name = agent_cfg.memory_store
    if store_name and store_name not in config.memory_stores:
        logger.warning("Agent memory_store '%s' not found; using filesystem fallback", store_name)
        store_name = ""

    provider_agent = agent_cfg.provider_agent
    acp_mode = getattr(agent_cfg, "acp_mode", "")

    # Per-agent provider supersedes the global default; empty inherits it.
    provider = getattr(agent_cfg, "provider", "") or config.agent.provider

    # Build effective memory config via dict-level merge
    store_cfg = config.memory_stores.get(store_name)
    store_dict = _dc.asdict(store_cfg) if store_cfg else {}
    top_level_memory = _dc.asdict(config.memory)
    effective_memory = resolve_memory_store_config(top_level_memory, store_dict)

    return ResolvedBindings(
        workspace_dir=ws_dir,
        memory_store_name=store_name,
        effective_memory_config=effective_memory,
        provider_agent=provider_agent,
        acp_mode=acp_mode,
        approval_mode=agent_cfg.approval_mode,
        triggers=list(getattr(agent_cfg, "triggers", []) or []),
        provider=provider,
    )


def resolve_session_workspace(
    config: "AppConfig", agent_name: str | None, current: str = "", *, project_folder: str = ""
) -> str:
    """The working directory a session should carry after binding *agent_name*.

    In the place's order (``place``): a folder set for the chat, then its project's bound folder
    (*project_folder*), then the agent's declared one, then the workspace. So a chat in a project
    that binds a folder keeps the folder it works in when its agent changes, and starts in the
    project's folder when it has none.

    Implements ``AgentProfile.default_dir``'s declared contract verbatim — *"Empty
    inherits the workspace root. Overridable per-session."*:

    * a NON-EMPTY ``default_dir`` is the profile's own opinion and wins;
    * an EMPTY one INHERITS — so an explicit per-session ``current`` survives, and a
      session with none falls back to the resolved workspace root.

    ``resolve_agent_bindings().workspace_dir`` cannot express this on its own: it
    collapses both cases to a concrete path, so a caller assigning it unconditionally
    lets a profile that declared NO directory silently relocate a session the user
    had explicitly bound elsewhere — the real-home escape, where the relocation
    also landed outside every configured home.
    """
    if project_folder.strip():
        return str(current or "").strip() or project_folder.strip()
    profile = (config.agents or {}).get(agent_name) if agent_name else None
    declared = str(getattr(profile, "default_dir", "") or "").strip() if profile else ""
    if declared:
        return declared
    return str(current or "").strip() or str(
        resolve_agent_bindings(config, agent_name).workspace_dir
    )
