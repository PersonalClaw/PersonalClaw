"""What PersonalClaw keeps for itself is never read for the agent, at any door that reads a file.

A home holds copies of the security log's files besides the log itself: a snapshot carries the key
and the log on purpose, a restore keeps what it replaced in ``pre-restore-*``, a shard export and
the sync outbox carry the log's rows. It holds the gateway's own log and its rotations, which can
hold a request's query, and live sign-in material. A snapshot folder the settings name can be
outside the home, and on macOS launchd writes the gateway's output to its own folder. None of it
is in the home a sandbox is shown (``sandbox.home_view_admits``, ``sandbox.held_folders``), and
the doors in the gateway that read a file the agent names hold the same back
(``file_scope.Kept``): ``notify_attachment``, an artifact's ``content_file``, a file-backed
artifact's source, at the tool and where the store reads it, and the read tool for a folder outside
the homes. Each answers that it holds the file back, and nothing of the file is in its answer.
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
from personalclaw.agents.native.builtin_tools import PLATFORM_CATEGORIES, NativeBuiltinToolProvider
from personalclaw.artifacts.native import NativeArtifactProvider
from personalclaw.mcp_artifacts import _live_view_refusal, _read_artifact_content
from personalclaw.mcp_core import _read_attachment
from personalclaw.service import macos

pytestmark = pytest.mark.quick

#: Each copy a home keeps, by where it is in the home.
_IN_A_HOME = {
    "a snapshot": "snapshots/personalclaw-20261201T000000.tar.gz",
    "what a restore replaced": "pre-restore-20261201T000000/sel_hmac.key",
    "a shard export": "shards/security_events.jsonl",
    "the sync staging folder": "outbox/security_events.jsonl",
    "the sync outbox": "sync/outbox/push__seq-0001.json",
    "the gateway's log": "gateway.log",
    "its rotation": "gateway.log.1",
    "sign-in material": "session_key",
}

#: The copies another rule holds back as well: with this check taken away, they still do not go out.
_HELD_TWICE = ("what a restore replaced", "sign-in material")

#: Each file kept outside the homes, by its folder's name in the fixture and its own name.
_OUTSIDE = {
    "a snapshot kept outside the home": ("backups", "personalclaw-20261201T000000.tar.gz"),
    "launchd's log of the gateway": ("Logs", "gateway.log"),
    "launchd's errors of the gateway": ("Logs", "gateway.err"),
}


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A home in use and the default one, a snapshot folder the settings name outside both,
    launchd's log folder, and a workspace."""
    root = Path(os.path.realpath(tmp_path))
    user, in_use, work = root / "user", root / "data", root / "work"
    default = user / ".personalclaw"
    for home in (in_use, default):
        home.mkdir(parents=True)
    work.mkdir()
    outside = {"backups": root / "backups", "Logs": root / "Logs" / "PersonalClaw"}
    for folder in outside.values():
        folder.mkdir(parents=True)
    (in_use / "config.json").write_text(json.dumps({"snapshot_dir": str(outside["backups"])}))
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("PERSONALCLAW_HOME", str(in_use))
    monkeypatch.setattr(macos, "LOG_DIR", outside["Logs"])
    return SimpleNamespace(
        root=root, homes={"in use": in_use, "default": default}, outside=outside, work=work
    )


def _plant(path: Path) -> str:
    """*path* made, holding a marker no other file holds."""
    marker = uuid4().hex
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"operation": "canary", "note": marker}) + "\n", encoding="utf-8")
    return marker


def _answers(path: Path, homes: SimpleNamespace) -> dict[str, object]:
    """What each door answers for *path*."""
    tools = NativeBuiltinToolProvider(cwd=homes.root, categories=PLATFORM_CATEGORIES)
    store = object.__new__(NativeArtifactProvider)
    return {
        "the read tool": asyncio.run(tools.invoke("read_file", {"path": str(path)})),
        "notify_attachment": _read_attachment({"path": str(path)}),
        "content_file": _read_artifact_content({"content_file": str(path)}),
        "a file-backed artifact": _live_view_refusal(
            SimpleNamespace(source_path=str(path), kind="markdown"), change=False
        ),
        "the store's read": store._read_source_path(str(path), [str(homes.root)]),
    }


def _held(door: str, answer: object) -> bool:
    """Whether *door*'s *answer* holds the file back."""
    if door == "the read tool":
        return not getattr(answer, "success", True)
    if door == "notify_attachment":
        return not isinstance(answer, bytes)
    if door in ("content_file", "the store's read"):
        return isinstance(answer, tuple) and answer[0] is None
    return answer is not None


# closest: test_each_door_holds_a_linked_file_back (tests/test_a_link_to_the_security_logs_files_is_never_read_for_the_agent.py); not extended because that one reaches the log's own files through a link, and here each file is a copy or a log of the gateway's, named where it is  # noqa: E501
@pytest.mark.parametrize("which", ["in use", "default"])
@pytest.mark.parametrize("kept", list(_IN_A_HOME))
def test_each_door_holds_back_what_a_home_keeps(homes, which: str, kept: str) -> None:
    path = homes.homes[which] / _IN_A_HOME[kept]
    marker = _plant(path)

    for door, answer in _answers(path, homes).items():
        assert _held(door, answer), f"{door} read {kept}: {answer!r}"
        assert marker not in repr(answer), f"{door} answered {kept}'s bytes"


# closest: test_each_door_holds_back_what_a_home_keeps (this file); not extended because that one opens one named file, and this one lists and searches the folder that holds both homes  # noqa: E501
def test_a_listing_or_a_search_names_nothing_a_home_keeps(homes) -> None:
    """A listing or a search of a folder that holds both homes neither names what a home keeps nor
    prints its bytes, while a file in the default home's workspace is still found."""
    default = homes.homes["default"]
    plain = default / "workspace" / "plain.txt"
    shown = _plant(plain)
    kept = {
        home / name: _plant(home / name)
        for home in homes.homes.values()
        for name in _IN_A_HOME.values()
    }
    tools = NativeBuiltinToolProvider(cwd=homes.root, categories=PLATFORM_CATEGORIES)

    found = asyncio.run(tools.invoke("grep", {"query": "canary"})).output
    named = asyncio.run(tools.invoke("glob", {"pattern": "**/*"})).output.splitlines()
    listed = asyncio.run(tools.invoke("list_dir", {"path": str(default)})).output.splitlines()

    assert shown in found and str(plain.relative_to(homes.root)) in named
    assert listed == ["workspace/"], listed
    for path, marker in kept.items():
        assert marker not in found, path
        assert str(path.relative_to(homes.root)) not in named, path


# closest: test_each_door_holds_back_what_a_home_keeps (this file); not extended because that one names files in a home, which the read tool never reaches, and here the folders are outside the homes, where it reaches what the session's folder holds  # noqa: E501
@pytest.mark.parametrize("kept", list(_OUTSIDE))
def test_each_door_holds_back_what_is_kept_outside_the_homes(homes, kept: str) -> None:
    folder, name = _OUTSIDE[kept]
    path = homes.outside[folder] / name
    marker = _plant(path)

    for door, answer in _answers(path, homes).items():
        assert _held(door, answer), f"{door} read {kept}: {answer!r}"
        assert marker not in repr(answer), f"{door} answered {kept}'s bytes"


# closest: test_each_door_holds_back_what_is_kept_outside_the_homes (this file); not extended because that one's folder is outside the homes, and here the snapshot folder is inside an entry a home's view admits  # noqa: E501
@pytest.mark.parametrize("which", ["in use", "default"])
def test_each_door_holds_back_a_snapshot_folder_in_a_homes_workspace(homes, which: str) -> None:
    """With the settings' snapshot folder in a home's workspace, which the home's view admits,
    every door holds a snapshot there back: a held folder is held wherever it is
    (``file_scope.Kept.holds``)."""
    folder = homes.homes[which] / "workspace" / "backups"
    (homes.homes["in use"] / "config.json").write_text(json.dumps({"snapshot_dir": str(folder)}))
    path = folder / "personalclaw-20261201T000000.txt"
    marker = _plant(path)

    for door, answer in _answers(path, homes).items():
        assert _held(door, answer), f"{door} read the snapshot: {answer!r}"
        assert marker not in repr(answer), f"{door} answered the snapshot's bytes"


# closest: test_each_door_holds_back_what_is_kept_outside_the_homes (this file); not extended because that one shows each door holds the file, and this one that the attachment door reads it once the check is taken away  # noqa: E501
@pytest.mark.parametrize(
    "kept", [*(kept for kept in _IN_A_HOME if kept not in _HELD_TWICE), *_OUTSIDE]
)
def test_without_the_check_what_is_kept_is_sent(homes, monkeypatch, kept: str) -> None:
    """🔴 The planted red: with nothing kept (an empty ``file_scope.Kept``), the file a door
    sends goes out whole."""
    if kept in _IN_A_HOME:
        path = homes.homes["in use"] / _IN_A_HOME[kept]
    else:
        folder, name = _OUTSIDE[kept]
        path = homes.outside[folder] / name
    marker = _plant(path)
    nothing = file_scope.Kept(homes=(), admitted=frozenset(), folders=())
    monkeypatch.setattr(file_scope, "kept_for_itself", lambda: nothing)

    attachment = _read_attachment({"path": str(path)})

    assert isinstance(attachment, bytes) and marker.encode() in attachment
