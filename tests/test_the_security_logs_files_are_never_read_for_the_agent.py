"""The security log's own files are never read for the agent at a door that reads a file it names.

Its key, its live log, a file in its archive, a file an earlier release's rotate left beside it and
a row in its spool (``owner_only.AUDIT_NAMES``), in the home in use and in the default one, by the
name, through a link to the file and through a link to the home. Each door answers that it holds
the file back, and nothing of the file is in its answer: the file tools (``FileScope.resolve``),
their listings and searches (``FileScope.admits``), ``file_scope.held_from_reads`` itself, the file
``notify_attachment`` sends
(``mcp_core._read_attachment``), an artifact's ``content_file`` and a file-backed artifact's source
(``mcp_artifacts``).
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from personalclaw import file_scope
from personalclaw.file_scope import FileScope, OutOfScope, held_from_reads

pytestmark = pytest.mark.quick

#: Each of the security log's files, by where it is in a home.
_FILES = {
    "the key": "sel_hmac.key",
    "the live log": "security_events.jsonl",
    "an archive file": "sel_archive/security_events.20261201T000000.000000Z.jsonl",
    "a loose archive": "security_events.20261101T000000.bak.jsonl",
    "a spool row": "sel_spool/row-1.jsonl",
}


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A home in use and the default one beside it, each with every file of its security log."""
    user = tmp_path / "user"
    in_use = tmp_path / "data"
    default = user / ".personalclaw"
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("PERSONALCLAW_HOME", str(in_use))
    for home in (in_use, default):
        (home / "sel_archive").mkdir(parents=True)
        (home / "sel_spool").mkdir()
    (tmp_path / "work").mkdir()
    return {"in use": in_use, "default": default}


def _plant(home: Path, name: str) -> tuple[Path, str]:
    """The file *name* names in *home*, written with a marker of its own, and the marker: a row of
    no known secret shape, so only the fold can hold it back."""
    marker = uuid4().hex
    path = home / _FILES[name]
    path.write_text(json.dumps({"operation": "canary", "note": marker}) + "\n", encoding="utf-8")
    return path, marker


def _spelled(path: Path, home: Path, via: str, work: Path) -> str:
    """*path* as the agent names it: as it is, through a link to the file, or through a link to
    the home it is in."""
    if via == "the name":
        return str(path)
    if via == "a link to the file":
        link = work / f"link-{uuid4().hex[:8]}"
        link.symlink_to(path)
        return str(link)
    link = work / f"home-{uuid4().hex[:8]}"
    link.symlink_to(home, target_is_directory=True)
    return str(link / path.relative_to(home))


def _answers(raw: str, work: Path) -> dict[str, object]:
    """What each door answers for the file *raw* names. The file tools reach *work* and the folder
    that holds both homes, so a listing would take the default home's files but for the fold."""
    from personalclaw.mcp_artifacts import _live_view_refusal, _read_artifact_content
    from personalclaw.mcp_core import _read_attachment

    scope = FileScope([work, work.parent])
    try:
        resolved: object = scope.resolve(raw)
    except OutOfScope as exc:
        resolved = exc
    return {
        "the file tools": resolved,
        "a listing or a search": scope.admits(raw),
        "held_from_reads": held_from_reads(raw),
        "notify_attachment": _read_attachment({"path": raw}),
        "content_file": _read_artifact_content({"content_file": raw}),
        "a file-backed artifact": _live_view_refusal(
            SimpleNamespace(source_path=raw, kind="markdown"), change=False
        ),
    }


# closest: test_a_link_to_the_store_is_refused (tests/test_the_shell_refuses_the_credential_store_wherever_the_home_is.py); not extended because that one screens a shell command for the credential store, and here every door that reads a file is asked for the security log's  # noqa: E501
@pytest.mark.parametrize("via", ["the name", "a link to the file", "a link to the home"])
@pytest.mark.parametrize("which", ["in use", "default"])
@pytest.mark.parametrize("name", list(_FILES))
def test_each_door_holds_the_file_back_and_answers_nothing_of_it(
    homes, tmp_path, name, which, via
) -> None:
    home, work = homes[which], tmp_path / "work"
    path, marker = _plant(home, name)
    answers = _answers(_spelled(path, home, via, work), work)
    for door in ("the file tools", "held_from_reads"):
        held = answers[door]
        assert isinstance(held, OutOfScope) and "security log" in str(held), (door, held)
    assert answers["a listing or a search"] is None, "a listing would show the file"
    assert not isinstance(answers["notify_attachment"], bytes), "notify_attachment read the file"
    content = answers["content_file"]
    assert isinstance(content, tuple) and content[0] is None and content[1], content
    assert answers["a file-backed artifact"] is not None
    for door, answer in answers.items():
        assert marker not in repr(answer), f"{door} answered with the file's text"


# closest: test_each_door_holds_the_file_back_and_answers_nothing_of_it; not extended because that one names each file as the disk keeps it, and here a case-insensitive disk's other spelling and a file beside the log that is not its own are asked  # noqa: E501
def test_the_names_are_compared_as_every_path_check_compares_them(homes, tmp_path) -> None:
    home, work = homes["in use"], tmp_path / "work"
    assert file_scope._audit_entry(str(home / "SECURITY_EVENTS.JSONL")) == "security_events.jsonl"
    assert file_scope._audit_entry(str(home / "Sel_Archive" / "x.jsonl")) == "sel_archive"
    assert file_scope._audit_entry(str(home / "security_events.jsonl.txt")) is None
    assert file_scope._audit_entry(str(home / "workspace" / "security_events.jsonl")) is None
    assert file_scope._audit_entry(str(work / "security_events.jsonl")) is None
    assert file_scope._audit_entry(str(home)) is None
    notes = work / "notes.md"
    notes.write_text("ordinary notes\n", encoding="utf-8")
    assert held_from_reads(str(notes)) is None


#: The files only the three checks the red takes away hold back (the key is a secret by name).
_UNSCREENED = ("the live log", "an archive file", "a loose archive", "a spool row")


# closest: test_each_door_holds_the_file_back_and_answers_nothing_of_it; not extended because that one shows the doors hold the file back, and this one shows that without the fold, the opened-file check and the kept check notify_attachment sends the same canary, so that one's notify_attachment check can fail  # noqa: E501
@pytest.mark.parametrize("name", _UNSCREENED)
def test_without_its_three_checks_notify_attachment_sends_the_file(
    homes, monkeypatch, name
) -> None:
    """🔴 The planted red: with the fold, the check of the opened file
    (``file_scope.audit_inodes``) and what PersonalClaw keeps for itself
    (``file_scope.kept_for_itself``) all taken away, ``notify_attachment`` sends the file."""
    from personalclaw.mcp_core import _read_attachment

    path, marker = _plant(homes["in use"], name)
    monkeypatch.setattr(file_scope, "_audit_entry", lambda real: None)
    monkeypatch.setattr(file_scope, "audit_inodes", frozenset)
    nothing_kept = file_scope.Kept(homes=(), admitted=frozenset(), folders=())
    monkeypatch.setattr(file_scope, "kept_for_itself", lambda: nothing_kept)
    sent = _read_attachment({"path": str(path)})
    assert isinstance(sent, bytes) and marker in sent.decode("utf-8"), sent
