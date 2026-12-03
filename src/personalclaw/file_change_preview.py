"""What one file-writing call changes: the file's before, from disk, and its after, from the call.

One reconstruction with two readers, so they cannot describe one call differently: the
file-change chip a turn shows once the call ran (``dashboard.file_changes._capture_file_change``)
and the change its approval shows before it is allowed (``approval_brief.compose_action``).

Only the native agent's write tools are reconstructed here. An agent CLI that declares its edit
states both sides itself (``acp.translate._declared_file_change``), and nothing is inferred for it.
"""

from __future__ import annotations

import difflib
import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from personalclaw.task_modes import tool_input_to_str

#: The native agent's write tools: the calls whose change is reconstructed.
WRITE_FILE_TOOLS = frozenset({"write_file", "edit_file"})
#: Each side's cap, in characters: a huge file's diff is no use inline, and bloats what is kept.
MAX_SNAPSHOT = 200_000
#: The lines of a diff an approval shows, its last line saying how many it left out.
DIFF_LINES = 400


@dataclass(frozen=True)
class FilePreview:
    """One file a write call changes. ``path`` is as the call names it; ``kind`` is ``create`` for
    a file that is not there yet, else ``edit``. ``shown`` is ``False`` when its contents were not
    read: a sensitive file, one outside the folder the call runs in, or one that is not text. Its
    ``before`` and ``after`` are then ``""``."""

    path: str
    kind: str
    before: str = ""
    after: str = ""
    shown: bool = True


def preview(
    tool: str, tool_input: object, *, base: Path, sensitive: Callable[[str], bool]
) -> FilePreview | None:
    """The change a native ``write_file``/``edit_file`` call makes, its paths resolved against
    *base* (the folder the tool resolves them against); ``None`` for any other call, or one that
    writes no file. Never raises.

    *sensitive* is ``security.is_sensitive_path``: a file it names is never read. Its callers
    pass it, so this module imports nothing of the security layer and stays out of the import
    cycle that layer is in (``structural-baseline.json``).

    ``before`` is read off disk (``""`` for a new file); ``after`` is worked out from the call's
    arguments: ``write_file``'s ``content``, and for ``edit_file`` *before* with its first
    ``old_str`` replaced (all of them with ``replace_all``), as the tool does."""
    if tool not in WRITE_FILE_TOOLS:
        return None
    try:
        args = (
            tool_input
            if isinstance(tool_input, dict)
            else json.loads(tool_input_to_str(tool_input))
        )
    except (TypeError, ValueError):
        return None
    if not isinstance(args, dict):
        return None
    rel = str(args.get("path") or "")
    if not rel or (tool == "write_file" and args.get("content") is None):
        return None  # a call with no text writes nothing (`_t_write_file` refuses it)
    try:
        target = (base / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
        kind = "edit" if target.is_file() else "create"
        # Inside the folder only (the tool's own gate), and never a secret's contents.
        if (base != target and base not in target.parents) or sensitive(str(target)):
            return FilePreview(rel, kind, shown=False)
        before = target.read_text(encoding="utf-8", errors="replace") if kind == "edit" else ""
    except (OSError, ValueError):
        return FilePreview(rel, "edit", shown=False)
    if tool == "write_file":
        after = str(args["content"])
    else:
        old, new = str(args.get("old_str", "")), str(args.get("new_str", ""))
        count = -1 if args.get("replace_all") else 1
        after = before.replace(old, new, count) if old and old in before else before
    return FilePreview(rel, kind, before, after)


def unified(before: str, after: str, path: str, *, limit: int = DIFF_LINES) -> tuple[str, bool]:
    """*before* to *after* as a unified diff of *path*, three lines of context, and whether it was
    cut: past *limit* lines it keeps the first *limit* and ends ``… {n} more lines``. Each side is
    read up to :data:`MAX_SNAPSHOT` characters."""
    cut = len(before) > MAX_SNAPSHOT or len(after) > MAX_SNAPSHOT
    lines = list(
        difflib.unified_diff(
            _lines(before[:MAX_SNAPSHOT]),
            _lines(after[:MAX_SNAPSHOT]),
            fromfile=path,
            tofile=path,
            n=3,
        )
    )
    text = [line.rstrip("\n") for line in lines]
    if len(text) > limit:
        return "\n".join([*text[:limit], f"… {len(text) - limit} more lines"]), True
    return "\n".join(text), cut


def _lines(text: str) -> list[str]:
    """*text*'s lines, each ending in a newline, the last one too."""
    if not text:
        return []
    return (text if text.endswith("\n") else text + "\n").splitlines(keepends=True)


__all__ = ["DIFF_LINES", "MAX_SNAPSHOT", "WRITE_FILE_TOOLS", "FilePreview", "preview", "unified"]
