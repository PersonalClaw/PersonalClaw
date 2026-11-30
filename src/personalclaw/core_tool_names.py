"""The name PersonalClaw's own tool server goes by, and the tool a call's title names on it.

Words, read by the families a call is said by (``tool_families``) and by the agent CLIs' server
declarations (``acp.mcp_servers``), and imported from neither: a unit of its own, below the import
cycle and importing only the standard library, so a module that needs the server's name is not
handed the families with it.
"""

from __future__ import annotations

#: The name PersonalClaw's own tool server goes by in every agent CLI's configuration, and so in
#: the titles each CLI gives a call to it (:func:`core_tool_titled`).
CORE_SERVER_NAME = "personalclaw-core"


def core_tool_titled(title: str) -> str:
    """The ``personalclaw-core`` tool a call's title names as claude-code, codex or kiro-cli titles
    a call to it (``acp.mcp_servers._core_call``), read from the title alone; ``""`` for any other
    title. For a record that keeps a call's title and nothing that could check it further (a
    declined call's)."""
    title = title or ""
    for prefix in (
        f"mcp__{CORE_SERVER_NAME}__",
        f"mcp.{CORE_SERVER_NAME}.",
        f"Running: @{CORE_SERVER_NAME}/",
    ):
        if title.startswith(prefix):
            return title[len(prefix) :]
    return ""
