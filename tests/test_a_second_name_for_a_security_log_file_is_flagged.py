"""Doctor flags a security-log file that has a second name on disk, and names no path doing it.

Each of the security log's files is meant to have one name: the sandbox makes no hard link to one,
and PersonalClaw's own doors refuse a read through one. Doctor's ``security.audit_file_links``
counts each of the files that has more than one name (``st_nlink``) in the home in use and in the
default one. Its row is one fixed sentence and a count: no path, no file's name and nothing a file
holds.
"""

# closest: tests/test_a_link_to_the_security_logs_files_is_never_read_for_the_agent.py  # noqa: E501

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from personalclaw import file_scope
from personalclaw.resilience import doctor

pytestmark = pytest.mark.quick

#: Each of the security log's files, by where it is in a home.
_FILES = {
    "the key": "sel_hmac.key",
    "the live log": "security_events.jsonl",
    "an archive file": "sel_archive/security_events.20261201T000000.000000Z.jsonl",
    "a loose archive": "security_events.20261101T000000.bak.jsonl",
    "a spool row": "sel_spool/row-1.jsonl",
}

#: What each planted file holds, so a row that read one would show it.
_HELD = "canary-0f1e2d3c4b5a6978"


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A home in use and the default one, each holding every one of the security log's files, and
    a workspace outside both."""
    root = Path(os.path.realpath(tmp_path))
    user, in_use, work = root / "user", root / "data", root / "work"
    default = user / ".personalclaw"
    for home in (in_use, default):
        (home / "sel_archive").mkdir(parents=True)
        (home / "sel_spool").mkdir()
        for name in _FILES.values():
            (home / name).write_text(_HELD + "\n", encoding="utf-8")
    work.mkdir()
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("PERSONALCLAW_HOME", str(in_use))
    return SimpleNamespace(homes={"in use": in_use, "default": default}, work=work)


def _checked() -> doctor.ProbeResult:
    return asyncio.run(doctor._probe_audit_file_links(doctor.DoctorContext()))


def _said(result: doctor.ProbeResult, homes: SimpleNamespace) -> list[str]:
    """Each path, file name or content of the fixture the row holds."""
    row = json.dumps(result.to_dict())
    told = [*map(str, homes.homes.values()), str(homes.work), _HELD]
    told += [os.path.basename(name) for name in _FILES.values()]
    return [said for said in told if said in row]


# closest: test_each_door_holds_a_linked_file_back (test_a_link_to_the_security_logs_files_is_never_read_for_the_agent.py); not extended because that one holds a read at each door, and this one is Doctor's count of a file's names  # noqa: E501
@pytest.mark.parametrize("which", ["in use", "default"])
@pytest.mark.parametrize("file", _FILES)
def test_a_second_name_for_a_security_log_file_is_flagged_without_a_path(homes, which, file):
    os.link(homes.homes[which] / _FILES[file], homes.work / "notes.txt")

    result = _checked()

    assert not result.ok
    assert result.detail == doctor.AUDIT_FILE_LINKED
    assert result.evidence == {"files": 1}
    assert result.remedy.startswith("No automatic fix")
    assert _said(result, homes) == []


# closest: test_a_second_name_for_a_security_log_file_is_flagged_without_a_path; not extended because that one plants a second name, and this one a symlink, which adds none  # noqa: E501
def test_with_one_name_for_each_file_the_check_passes(homes):
    (homes.work / "notes.txt").symlink_to(homes.homes["in use"] / _FILES["the key"])

    result = _checked()

    assert result.ok, result.detail
    assert _said(result, homes) == []


# closest: test_with_one_name_for_each_file_the_check_passes; not extended because that one runs the check, and this one reads where Doctor lists it  # noqa: E501
def test_the_check_is_on_the_doctors_security_card():
    probe = {probe.id: probe for probe in doctor.all_probes()}["security.audit_file_links"]

    assert (probe.capability, probe.tier) == ("security", doctor.Tier.CAPABILITY)


# closest: test_a_second_name_for_a_security_log_file_is_flagged_without_a_path; not extended because this planted red takes away the count that one needs  # noqa: E501
def test_without_the_count_a_second_name_is_not_flagged(homes, monkeypatch):
    """🔴 The planted red: with no count of each file's names, a hard link to the key passes."""
    os.link(homes.homes["in use"] / _FILES["the key"], homes.work / "notes.txt")
    monkeypatch.setattr(file_scope, "audit_files_named_twice", lambda: 0)

    assert _checked().ok
