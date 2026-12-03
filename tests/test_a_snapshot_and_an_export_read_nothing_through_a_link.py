"""A snapshot and the Settings export read nothing of the home through a link.

Restore, import, the locks and the sync and backup exports already refuse a link in the home
(``durability.home_paths``). The snapshot and the Settings export checked a path's last part for a
symbolic link at most: a linked workspace, skills or run-history folder was copied whole from
wherever it pointed, a hard-linked file went in as the file it shares its bytes with, and the
snapshot's checkpoint of a declared database connected through a link and wrote to its target.

The rule now: each reads every database, file and folder of the home through the home's own check
(``home_paths.export_path``, ``home_paths.not_read``), leaves out what a link is in the way of, and
names it (the archive's manifest, ``left_out``). Differential rows: the same content kept in the
home itself goes in.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import sqlite3
import tarfile
import zipfile
from pathlib import Path

import pytest

pytestmark = [pytest.mark.security, pytest.mark.quick]

OUTSIDE = "kept outside the home, never meant for its backups"
INSIDE = "the owner's own workspace note"


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(h))
    monkeypatch.setattr("personalclaw.config.loader.config_dir", lambda: h)
    return h


@pytest.fixture
def outside(tmp_path) -> Path:
    o = tmp_path / "outside"
    o.mkdir()
    (o / "secret.txt").write_text(OUTSIDE, encoding="utf-8")
    return o


def _snapshot(tmp_path) -> tuple[dict[str, bytes], dict]:
    from personalclaw.snapshot import snapshot_main

    out = tmp_path / "snapshots"
    assert (
        snapshot_main(parsed=argparse.Namespace(output_dir=str(out), keep=5, list_snapshots=False))
        == 0
    )
    (archive,) = sorted(out.glob("personalclaw-snapshot-*.tar.gz"))
    files: dict[str, bytes] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile():
                fh = tar.extractfile(member)
                files[member.name.split("/", 1)[1]] = fh.read() if fh else b""
    return files, json.loads(files["MANIFEST.json"])


def _export() -> tuple[dict[str, bytes], dict]:
    from personalclaw.portability import create_export_zip

    data, manifest = create_export_zip()
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        files = {n.split("/", 1)[1]: zf.read(n) for n in zf.namelist() if not n.endswith("/")}
    return files, manifest


TAKEN = {"snapshot": _snapshot, "export": lambda _tmp: _export()}


def _carried(files: dict[str, bytes], text: str) -> list[str]:
    return [name for name, raw in files.items() if text.encode() in raw]


@pytest.mark.parametrize("taken", sorted(TAKEN))
@pytest.mark.parametrize("folder", ["workspace", "skills"])
def test_a_linked_folder_is_not_followed_out_of_the_home(home, outside, tmp_path, taken, folder):
    os.symlink(outside, home / folder)
    files, manifest = TAKEN[taken](tmp_path)
    assert not _carried(files, OUTSIDE), "a file from outside the home went in"
    assert any(item.startswith(folder) for item in manifest.get("left_out", [])), manifest


def test_the_exports_linked_run_history_is_not_followed(home, outside, tmp_path):
    os.symlink(outside, home / "cron-history")
    files, manifest = _export()
    assert not _carried(files, OUTSIDE)
    assert any(item.startswith("cron-history") for item in manifest.get("left_out", []))


@pytest.mark.parametrize("taken", sorted(TAKEN))
def test_a_hard_linked_file_is_left_out(home, outside, tmp_path, taken):
    (home / "workspace").mkdir()
    os.link(outside / "secret.txt", home / "workspace" / "notes.txt")
    files, manifest = TAKEN[taken](tmp_path)
    assert not _carried(files, OUTSIDE)
    assert any("workspace/notes.txt" in item for item in manifest.get("left_out", [])), manifest


@pytest.mark.parametrize("taken", sorted(TAKEN))
def test_the_same_content_kept_in_the_home_goes_in(home, tmp_path, taken):
    (home / "workspace").mkdir()
    (home / "workspace" / "notes.txt").write_text(INSIDE, encoding="utf-8")
    files, manifest = TAKEN[taken](tmp_path)
    assert _carried(files, INSIDE)
    assert "left_out" not in manifest


def _waiting_log(db: Path) -> sqlite3.Connection:
    """A database in WAL mode whose log still holds a write, kept so by an open connection."""
    conn = sqlite3.connect(db)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA wal_autocheckpoint=0")
    conn.execute("CREATE TABLE t (x TEXT)")
    conn.execute("INSERT INTO t VALUES (?)", (OUTSIDE,))
    conn.commit()
    return conn


@pytest.mark.parametrize("taken", sorted(TAKEN))
def test_a_linked_database_is_neither_checkpointed_nor_carried(home, outside, tmp_path, taken):
    target = outside / "memory.db"
    conn = _waiting_log(target)
    try:
        before = (outside / "memory.db-wal").stat().st_size
        assert before > 0
        os.symlink(target, home / "memory.db")
        files, manifest = TAKEN[taken](tmp_path)
        assert (outside / "memory.db-wal").stat().st_size == before, "the checkpoint wrote out"
        assert "memory.db" not in files
        assert any(item.startswith("memory.db") for item in manifest.get("left_out", []))
    finally:
        conn.close()


@pytest.mark.parametrize("taken", sorted(TAKEN))
def test_a_link_inside_a_folder_is_named_as_left_out(home, outside, tmp_path, taken):
    (home / "workspace").mkdir()
    (home / "workspace" / "notes.txt").symlink_to(outside / "secret.txt")
    files, manifest = TAKEN[taken](tmp_path)
    assert not _carried(files, OUTSIDE)
    assert any("workspace/notes.txt" in item for item in manifest.get("left_out", [])), manifest


def test_a_snapshot_names_a_few_of_what_it_left_out_and_counts_the_rest(
    home, outside, tmp_path, capsys
):
    (home / "workspace").mkdir()
    for n in range(8):
        os.link(outside / "secret.txt", home / "workspace" / f"object-{n}")
    capsys.readouterr()
    _files, manifest = _snapshot(tmp_path)
    said = capsys.readouterr().err
    assert len(manifest["left_out"]) == 8
    assert said.count("Left out of the snapshot:") == 5, said
    assert "and 3 more left out, each named in the snapshot's manifest" in said, said
