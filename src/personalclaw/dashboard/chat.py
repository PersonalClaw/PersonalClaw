"""Dashboard chat — facade module.

Re-exports all public symbols from the chat_*.py submodules so that
``from personalclaw.dashboard.chat import X`` resolves regardless of which
submodule defines ``X``.

The actual implementation lives in:
- chat_utils.py       — shared helpers, redaction, model normalization
- chat_persistence.py — session save/restore, history
- chat_runner.py      — run_chat, streaming, prompt expansion
- chat_handlers.py    — HTTP API endpoints
- chat_title.py       — title generation, plan metadata
- chat_regenerate.py  — regenerate, variant switch, edit-resend
- chat_folders.py     — folder CRUD, pin, assignment
- chat_voice.py       — Piper TTS config + synthesis
- chat_channel.py     — channel link, handoff, channels
- chat_fork.py        — fork session
- chat_session_map.py — durable session-map endpoint + per-turn telemetry
- chat_tags.py        — tag vocabulary + tag-column CRUD
- chat_plan.py        — chat plan mode bound to the shared planning walkthrough
"""

# Re-export names that tests monkeypatch on this module
import asyncio  # noqa: F401

from personalclaw.config import loader as config_loader
from personalclaw.config.loader import AppConfig, resolve_agent_bindings  # noqa: F401
from personalclaw.dashboard.chat_boundary import api_chat_boundary  # noqa: F401
from personalclaw.dashboard.chat_channel import (  # noqa: F401
    api_channel_reply_targets,
    api_chat_session_channel_link,
    api_chat_session_handoff,
)
from personalclaw.dashboard.chat_file_rewind import (  # noqa: F401
    api_chat_session_rewind,
    api_chat_session_rewind_preview,
)
from personalclaw.dashboard.chat_folders import (  # noqa: F401
    _generate_folder_icon,
    api_chat_folder_create,
    api_chat_folder_delete,
    api_chat_folder_update,
    api_chat_folders,
    api_chat_session_folder,
    api_chat_session_pin,
)
from personalclaw.dashboard.chat_forget import api_chat_session_runs_going  # noqa: F401
from personalclaw.dashboard.chat_fork import (  # noqa: F401
    api_chat_session_fork,
    api_chat_session_fork_rewound,
)
from personalclaw.dashboard.chat_handlers import (  # noqa: F401
    MAX_COLOR_INDEX,
    api_chat,
    api_chat_image_input,
    api_chat_mode,
    api_chat_own_reply_style_delete,
    api_chat_own_reply_style_put,
    api_chat_reply_styles,
    api_chat_screen_frame,
    api_chat_screen_frame_pin,
    api_chat_screen_state,
    api_chat_session_acp_agent,
    api_chat_session_agent,
    api_chat_session_approve,
    api_chat_session_color,
    api_chat_session_context,
    api_chat_session_create,
    api_chat_session_delete,
    api_chat_session_detail,
    api_chat_session_explain,
    api_chat_session_helpers,
    api_chat_session_interrupt,
    api_chat_session_model,
    api_chat_session_model_reach,
    api_chat_session_place,
    api_chat_session_queue_cancel,
    api_chat_session_reasoning_effort,
    api_chat_session_reply_style,
    api_chat_session_resume,
    api_chat_session_stop,
    api_chat_session_workspace_dir,
    api_chat_sessions,
    api_chat_sessions_cleanup,
    api_chat_task_mode,
    api_chat_tool_result,
    api_nav_resolve_links,
    api_recent_projects,
)
from personalclaw.dashboard.chat_persistence import (  # noqa: F401
    _attach_variants,
    _rehydrate_session_from_history,
    prior_turns_transcript,
    restore_recent_sessions,
    save_all_sessions_to_history,
    save_session_to_history,
)
from personalclaw.dashboard.chat_plan import (  # noqa: F401
    api_chat_plan_activate,
    api_chat_plan_approve,
    api_chat_plan_cancel,
    api_chat_plan_comment,
    api_chat_plan_edit,
    api_chat_plan_session,
)
from personalclaw.dashboard.chat_regenerate import (  # noqa: F401
    _MAX_VARIANTS,
    api_chat_session_edit_resend,
    api_chat_session_regenerate,
    api_chat_session_switch_variant,
)
from personalclaw.dashboard.chat_runner import _flush_segment, run_chat  # noqa: F401
from personalclaw.dashboard.chat_session_map import (  # noqa: F401
    SESSION_MARK_KINDS,
    TURN_TELEMETRY_KEY,
    api_chat_session_map,
    session_map_marks,
)
from personalclaw.dashboard.chat_switch_price import api_chat_switch_price  # noqa: F401
from personalclaw.dashboard.chat_tags import (  # noqa: F401
    api_chat_session_drop,
    api_chat_session_tags,
    api_chat_tag_column_create,
    api_chat_tag_column_delete,
    api_chat_tag_column_update,
    api_chat_tag_columns,
    api_chat_tag_columns_reorder,
    api_chat_tag_create,
    api_chat_tag_delete,
    api_chat_tag_update,
    api_chat_tags,
)
from personalclaw.dashboard.chat_title import (  # noqa: F401
    _build_title_prompt,
    _generate_title_via_provider,
    _maybe_auto_title,
    _persist_title,
    api_chat_session_generate_title,
    api_chat_session_rename,
    owe_untitled_chats,
)
from personalclaw.dashboard.chat_undo import api_chat_session_undo  # noqa: F401
from personalclaw.dashboard.chat_utils import (  # noqa: F401
    _BLOCKED_SLASH_COMMANDS,
    _SLASH_COMMANDS,
    _apply_incognito_prefix,
    _broadcast_auto_tool,
    _broadcast_compaction_result,
    _build_stream_chunk,
    _cached_persona,
    _dequeue_next_message,
    _emit_agent_assignment,
    _extract_bash_command,
    _history_key_for,
    _maybe_consolidate,
    _maybe_inject_persona,
    _normalize_model,
    _prepare_messages,
    _redact_deep,
    _redact_for_display,
    _remove_queued_by_id,
    _validate_tool_name,
    is_deprecated_model,
)
from personalclaw.dashboard.chat_voice import api_voice_synthesize  # noqa: F401
from personalclaw.dashboard.referenced_content import _expand_prompt_mention  # noqa: F401
from personalclaw.dashboard.side import (  # noqa: F401
    api_side_close,
    api_side_open,
    api_side_turn,
)
from personalclaw.security import is_sensitive_path  # noqa: F401
from personalclaw.sel import sel  # noqa: F401


def config_dir():
    """The active home, re-resolved per call — see :func:`personalclaw.config.loader.config_dir`.

    DEFINED here rather than imported: this module can be imported lazily, and an
    import-time binding captures whatever the name pointed at on first use (#2443).
    """
    return config_loader.config_dir()
