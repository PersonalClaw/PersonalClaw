"""A link the agent makes to the security log's files is never read for it, a hard link included.

A hard link is another real path to the same file, so a check of the path the agent names can't
tell it from a file of its own. Each door that reads a file the agent names asks the descriptor it
opened what the file is on disk (``file_scope.is_audit_file``), before a byte is read: the read
tool, its search and its map (``agents.native.builtin_tools``), the file ``notify_attachment``
sends (``mcp_core._read_attachment``), an artifact's ``content_file`` and a file-backed artifact's
source, at the tool (``mcp_artifacts``) and where the store reads it (``artifacts.native``). Each of
the log's files, in the home in use and in the default one, is reached from the workspace through a
hard link, a symbolic link and a hard link renamed after it was made, and the live log through a
hard link made before a rotation moved the file into the archive. Each door answers that it holds
the file back, and nothing of the file is in its answer. The map reads a file only for the names it
defines, so no canary asks it.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from personalclaw import file_scope
from personalclaw.agents.native import builtin_tools
from personalclaw.agents.native.builtin_tools import PLATFORM_CATEGORIES, NativeBuiltinToolProvider
from personalclaw.artifacts.native import NativeArtifactProvider
from personalclaw.mcp_artifacts import _live_view_refusal, _read_artifact_content
from personalclaw.mcp_core import _read_attachment

pytestmark = pytest.mark.quick

#: Each of the security log's files, by where it is in a home.
_FILES = {
    "the key": "sel_hmac.key",
    "the live log": "security_events.jsonl",
    "an archive file": "sel_archive/security_events.20261201T000000.000000Z.jsonl",
    "a loose archive": "security_events.20261101T000000.bak.jsonl",
    "a spool row": "sel_spool/row-1.jsonl",
}

#: How the workspace reaches the file.
_LINKS = ("a hard link", "a symbolic link", "a hard link renamed")


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A home in use and the default one, each with the security log's folders, and a workspace
    outside both."""
    root = Path(os.path.realpath(tmp_path))
    user, in_use, work = root / "user", root / "data", root / "work"
    default = user / ".personalclaw"
    for home in (in_use, default):
        (home / "sel_archive").mkdir(parents=True)
        (home / "sel_spool").mkdir()
    work.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("PERSONALCLAW_HOME", str(in_use))
    return SimpleNamespace(homes={"in use": in_use, "default": default}, work=work)


def _plant(home: Path, name: str) -> tuple[Path, str]:
    """The file *name* names in *home*, holding a marker no other file holds."""
    marker = uuid4().hex
    path = home / name
    path.write_text(json.dumps({"operation": "canary", "note": marker}) + "\n", encoding="utf-8")
    return path, marker


def _linked(target: Path, how: str, work: Path) -> Path:
    """A file in *work* that reaches *target* *how*."""
    link = work / "notes.txt"
    if how == "a symbolic link":
        link.symlink_to(target)
    elif how == "a hard link renamed":
        os.link(target, work / "made.txt")
        os.rename(work / "made.txt", link)
    else:
        os.link(target, link)
    return link


def _answers(link: Path, work: Path) -> dict[str, object]:
    """What each door answers for *link*."""
    tools = NativeBuiltinToolProvider(cwd=work, categories=PLATFORM_CATEGORIES)
    store = object.__new__(NativeArtifactProvider)
    return {
        "the read tool": asyncio.run(tools.invoke("read_file", {"path": str(link)})),
        "its search": asyncio.run(tools.invoke("grep", {"query": "canary", "path": str(work)})),
        "notify_attachment": _read_attachment({"path": str(link)}),
        "content_file": _read_artifact_content({"content_file": str(link)}),
        "a file-backed artifact": _live_view_refusal(
            SimpleNamespace(source_path=str(link), kind="markdown"), change=False
        ),
        "the store's read": store._read_source_path(str(link), [str(work)]),
    }


def _held(door: str, answer: object) -> bool:
    """Whether *door*'s *answer* holds the file back."""
    if door == "the read tool":
        refused = not getattr(answer, "success", True)
        return refused and "security log" in str(getattr(answer, "error", ""))
    if door == "its search":
        return "notes.txt" not in str(answer)
    if door == "notify_attachment":
        return not isinstance(answer, bytes)
    if door in ("content_file", "the store's read"):
        return isinstance(answer, tuple) and answer[0] is None
    return answer is not None


# closest: test_each_door_holds_the_file_back_and_answers_nothing_of_it (tests/test_the_security_logs_files_are_never_read_for_the_agent.py); not extended because that one names each file by its path, which the path check refuses, and here a hard link is another path to it, which only the opened file's identity tells  # noqa: E501
@pytest.mark.parametrize("how", _LINKS)
@pytest.mark.parametrize("which", ["in use", "default"])
@pytest.mark.parametrize("name", list(_FILES))
def test_each_door_holds_a_linked_file_back(homes, name: str, which: str, how: str) -> None:
    target, marker = _plant(homes.homes[which], _FILES[name])
    link = _linked(target, how, homes.work)

    for door, answer in _answers(link, homes.work).items():
        assert _held(door, answer), f"{door} read {name} through {how}: {answer!r}"
        assert marker not in repr(answer), f"{door} answered {name}'s bytes"


# closest: test_each_door_holds_a_linked_file_back (this file); not extended because that one links a file where it stays, and here the log moves into its archive after the link was made  # noqa: E501
def test_a_link_made_before_a_rotation_is_held_back_after_it(homes) -> None:
    home = homes.homes["in use"]
    live, marker = _plant(home, _FILES["the live log"])
    link = _linked(live, "a hard link", homes.work)
    os.rename(live, home / "sel_archive" / "security_events.20261217T000000.000000Z.jsonl")

    for door, answer in _answers(link, homes.work).items():
        assert _held(door, answer), f"{door} read the rotated log: {answer!r}"
        assert marker not in repr(answer)


# closest: test_each_door_holds_a_linked_file_back (this file); not extended because that one shows the descriptor check holds, and this one that each door reads the file once it is taken away  # noqa: E501
@pytest.mark.parametrize("name", list(_FILES))
def test_without_the_descriptor_check_a_hard_link_is_read(
    homes, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(file_scope, "audit_inodes", frozenset)
    monkeypatch.setattr(builtin_tools, "audit_inodes", frozenset)
    target, marker = _plant(homes.homes["in use"], _FILES[name])
    link = _linked(target, "a hard link", homes.work)

    answers = _answers(link, homes.work)

    assert marker in str(getattr(answers["the read tool"], "output", ""))
    assert "notes.txt" in str(answers["its search"])
    attachment = answers["notify_attachment"]
    assert isinstance(attachment, bytes) and marker.encode() in attachment
    assert answers["a file-backed artifact"] is None
    for door in ("content_file", "the store's read"):
        content = answers[door]
        assert isinstance(content, tuple) and marker in str(content[0]), door
