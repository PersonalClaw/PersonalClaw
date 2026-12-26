"""A merge restore brings a snapshot's knowledge library back, and its last line says what it left.

The knowledge library keeps a sqlite-vec index of its chunk vectors beside its full-text index. The
merge sent the full-text index's ``rebuild`` command to every virtual table, the vector index too,
so the statement failed ("no such module: vec0"), the library's whole merge rolled back, and the
restore still ended "✅ Merge complete." with status 0. Nothing of the snapshot's library came in,
in the terminal, on the Backups page (which runs the same merge) or in a folder sync (the same
executor, whose verdict said the database was consumed).
"""

from __future__ import annotations

import io
import struct
import tarfile
from pathlib import Path

import pytest

from personalclaw import snapshot
from personalclaw.durability import inventory as inv
from personalclaw.durability.cursor import CONSUMED, PAYLOAD_BAD
from personalclaw.durability.db_merge import make_db_merger
from personalclaw.knowledge.chunking import Chunk
from personalclaw.knowledge.store import KnowledgeStore
from personalclaw.sqlite_compat import sqlite3

LIBRARY = "workspace/knowledge/knowledge.db"


@pytest.fixture(autouse=True)
def _no_gateway(monkeypatch):
    monkeypatch.setattr("personalclaw.snapshot._running_gateway", lambda: None)


def _blob(*values: float) -> bytes:
    return struct.pack(f"{len(values)}f", *values)


def _library(path: Path, title: str, vector: tuple[float, ...]) -> None:
    """A knowledge library holding one note whose one chunk is embedded, as the store writes it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    store = KnowledgeStore(str(path))
    try:
        item = store.create_typed_item(item_type="note", title=title, content=f"{title} notes")
        store.replace_chunks(
            item,
            [
                Chunk(
                    text=f"{title} notes",
                    section=None,
                    line_start=1,
                    line_end=1,
                    embedding=_blob(*vector),
                )
            ],
        )
        assert store.vec_index.enabled, "sqlite-vec is a core dependency and must load here"
    finally:
        store.close()


def _titles(path: Path) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return sorted(r[0] for r in conn.execute("SELECT title FROM items"))
    finally:
        conn.close()


def _index_and_search(path: Path) -> tuple[dict, list[str]]:
    """The vector index's coverage as the store reads it, and the notes full-text search finds."""
    store = KnowledgeStore(str(path))
    try:
        coverage = store.vec_index.coverage()["dimensions"]
        found = sorted(r["title"] for r in store.search_items_fts("notes"))
        return coverage, found
    finally:
        store.close()


def test_a_merge_brings_the_snapshots_notes_and_their_vectors_in(tmp_path):
    snap, live = tmp_path / "snap.db", tmp_path / "live.db"
    _library(snap, "Garden plan", (1.0, 0.0, 0.0, 0.0))
    _library(live, "Kitchen quotes", (0.0, 1.0, 0.0, 0.0))

    for _ in range(2):  # a restore drill is run twice; the second changes nothing
        left: list[str] = []
        snapshot._merge_sqlite_attach(snap, live, LIBRARY, left_unchanged=left)
        assert left == []
        assert _titles(live) == ["Garden plan", "Kitchen quotes"]
        coverage, found = _index_and_search(live)
        assert coverage == {"4": {"indexed": 2, "live": 2}}
        assert found == ["Garden plan", "Kitchen quotes"]


def _home_with_library(home: Path, title: str, vector: tuple[float, ...], monkeypatch) -> None:
    home.mkdir(parents=True)
    (home / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    _library(home / LIBRARY, title, vector)


def _snapshot_of(home: Path, out: Path, monkeypatch) -> Path:
    monkeypatch.setenv("PERSONALCLAW_HOME", str(home))
    out.mkdir()
    assert snapshot.snapshot_main([str(out)]) == 0
    return next(out.glob("personalclaw-snapshot-*.tar.gz"))


def _with_unreadable_library(tarball: Path, tmp_path: Path) -> Path:
    """The same archive, its knowledge library replaced by bytes that are no database."""
    work = tmp_path / "unpacked"
    with tarfile.open(str(tarball)) as tar:
        tar.extractall(work, filter="data")
    root = next(work.iterdir())
    (root / LIBRARY).write_bytes(b"not a database")
    damaged = tmp_path / "damaged.tar.gz"
    with tarfile.open(str(damaged), "w:gz") as tar:
        tar.add(str(root), arcname=root.name)
    return damaged


def test_the_terminal_restore_brings_the_library_back_and_ends_complete(
    tmp_path, monkeypatch, capsys
):
    _home_with_library(tmp_path / "before", "Garden plan", (1.0, 0.0, 0.0, 0.0), monkeypatch)
    tarball = _snapshot_of(tmp_path / "before", tmp_path / "snapshots", monkeypatch)
    _home_with_library(tmp_path / "now", "Kitchen quotes", (0.0, 1.0, 0.0, 0.0), monkeypatch)

    assert snapshot.restore_main([str(tarball), "--mode", "merge"]) == 0

    captured = capsys.readouterr()
    out = captured.out
    assert "merge failed" not in out + captured.err
    assert "✅ Merge complete." in out
    assert _titles(tmp_path / "now" / LIBRARY) == ["Garden plan", "Kitchen quotes"]


def test_a_restore_that_leaves_a_part_unchanged_says_which_and_fails(tmp_path, monkeypatch, capsys):
    _home_with_library(tmp_path / "before", "Garden plan", (1.0, 0.0, 0.0, 0.0), monkeypatch)
    tarball = _snapshot_of(tmp_path / "before", tmp_path / "snapshots", monkeypatch)
    damaged = _with_unreadable_library(tarball, tmp_path)
    _home_with_library(tmp_path / "now", "Kitchen quotes", (0.0, 1.0, 0.0, 0.0), monkeypatch)

    assert snapshot.restore_main([str(damaged), "--mode", "merge"]) == 1

    out, err = capsys.readouterr()
    assert "✅ Merge complete." not in out
    assert f"⚠️  Merge finished, but 1 part was left unchanged: {LIBRARY}." in err
    assert _titles(tmp_path / "now" / LIBRARY) == ["Kitchen quotes"]


def test_the_backups_page_merge_names_what_it_left_unchanged(tmp_path, monkeypatch):
    _home_with_library(tmp_path / "before", "Garden plan", (1.0, 0.0, 0.0, 0.0), monkeypatch)
    tarball = _snapshot_of(tmp_path / "before", tmp_path / "snapshots", monkeypatch)
    damaged = _with_unreadable_library(tarball, tmp_path)
    _home_with_library(tmp_path / "now", "Kitchen quotes", (0.0, 1.0, 0.0, 0.0), monkeypatch)

    whole = snapshot.restore_merge(tarball, None)
    assert whole["ok"] is True and whole["left_unchanged"] == []
    assert _titles(tmp_path / "now" / LIBRARY) == ["Garden plan", "Kitchen quotes"]

    partial = snapshot.restore_merge(damaged, None)
    assert partial["ok"] is True and partial["left_unchanged"] == [LIBRARY]


def _library_entry() -> inv.StateEntry:
    return next(e for e in inv.sqlite_entries() if e.path == LIBRARY)


def test_a_folder_sync_merges_the_library_and_says_when_it_could_not(tmp_path):
    home = tmp_path / "home"
    _library(home / LIBRARY, "Kitchen quotes", (0.0, 1.0, 0.0, 0.0))
    entry = _library_entry()
    shard = tmp_path / "shard"
    (shard / "db").mkdir(parents=True)
    _library(shard / "db" / f"{entry.id}.db", "Garden plan", (1.0, 0.0, 0.0, 0.0))

    assert make_db_merger(home)(entry, shard) == CONSUMED
    assert _titles(home / LIBRARY) == ["Garden plan", "Kitchen quotes"]

    (shard / "db" / f"{entry.id}.db").write_bytes(b"not a database")
    assert make_db_merger(home)(entry, shard) == PAYLOAD_BAD


def test_an_archive_import_says_when_it_left_the_memories_unchanged(tmp_path, monkeypatch):
    """Settings → Import / Export's merge runs the memory merge too, and listed "memory (merged)"
    after skipping a memory store it could not read."""
    import zipfile

    from personalclaw.portability import apply_import_zip, create_export_zip

    source = tmp_path / "before"
    source.mkdir()
    (source / "config.json").write_text("{}", encoding="utf-8")
    sqlite3.connect(str(source / "memory.db")).close()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(source))
    archive, _ = create_export_zip()
    damaged = tmp_path / "damaged.zip"
    with zipfile.ZipFile(io.BytesIO(archive)) as zin, zipfile.ZipFile(damaged, "w") as zout:
        for info in zin.infolist():
            body = b"not a database" if info.filename.endswith("memory.db") else zin.read(info)
            zout.writestr(info, body)

    target = tmp_path / "now"
    target.mkdir()
    (target / "config.json").write_text("{}", encoding="utf-8")
    sqlite3.connect(str(target / "memory.db")).close()
    monkeypatch.setenv("PERSONALCLAW_HOME", str(target))

    summary = apply_import_zip(damaged, "merge")
    items = summary["items"]
    assert "memory (left unchanged: the archive's copy could not be merged)" in items
    assert "memory (merged)" not in items
    assert summary["left_unchanged"] == ["memory.db"]


def _filed(path: Path, title: str, *tags: str, parent: tuple[str, str] | None = None) -> None:
    """A library holding one note filed under *tags*, and (*child*, *parent*) nested."""
    path.parent.mkdir(parents=True, exist_ok=True)
    store = KnowledgeStore(str(path))
    try:
        assert store.create_typed_item(
            item_type="note", title=title, content=f"{title} notes", tags=list(tags)
        )
        if parent is not None:
            ids = {t["name"]: t["id"] for t in store.list_tags()}
            assert store.set_tag_parent(ids[parent[0]], ids[parent[1]])
    finally:
        store.close()


def _filing(path: Path) -> tuple[dict, dict, dict]:
    """Each note's tags by name, each tag's parent by name, and the notes a search finds by tag."""
    store = KnowledgeStore(str(path))
    try:
        ids = [r[0] for r in store.db.execute("SELECT id FROM items")]
        notes = {store.get_item(i)["title"]: sorted(store.get_item(i)["tags"]) for i in ids}
        tree = {t["name"]: t["parent_name"] for t in store.list_tags()}
        found = {
            tag: sorted(r["title"] for r in store.search_items_fts(tag))
            for tag in ("garden", "kitchen", "seasonal")
        }
        return notes, tree, found
    finally:
        store.close()


#: What a merge of the two libraries below holds: each note under the tags it was filed under,
#: the tag both have once, and each nested tag under the parent it had.
MERGED = (
    {
        "Garden plan": ["garden", "outdoors", "seasonal"],
        "Kitchen quotes": ["indoors", "kitchen", "seasonal"],
    },
    {
        "garden": "outdoors",
        "indoors": None,
        "kitchen": "indoors",
        "outdoors": None,
        "seasonal": None,
    },
    {
        "garden": ["Garden plan"],
        "kitchen": ["Kitchen quotes"],
        "seasonal": ["Garden plan", "Kitchen quotes"],
    },
)


def _two_libraries(snap: Path, live: Path) -> None:
    """Two libraries whose tags are numbered alike: each library's first tag is 1."""
    _filed(snap, "Garden plan", "outdoors", "garden", "seasonal", parent=("garden", "outdoors"))
    _filed(live, "Kitchen quotes", "indoors", "kitchen", "seasonal", parent=("kitchen", "indoors"))


def test_a_merge_files_each_note_under_its_own_tags(tmp_path):
    """A library numbers its tags itself, so another library's tag 1 is not this one's. Merged by
    number, the snapshot's note came in filed under this library's tags and its own were dropped."""
    snap, live = tmp_path / "snap.db", tmp_path / "live.db"
    _two_libraries(snap, live)

    for _ in range(2):  # a restore drill is run twice; the second changes nothing
        left: list[str] = []
        snapshot._merge_sqlite_attach(snap, live, LIBRARY, left_unchanged=left)
        assert left == []
        assert _filing(live) == MERGED


def test_a_folder_sync_files_each_note_under_its_own_tags(tmp_path):
    home = tmp_path / "home"
    entry = _library_entry()
    shard = tmp_path / "shard"
    _two_libraries(shard / "db" / f"{entry.id}.db", home / LIBRARY)

    assert make_db_merger(home)(entry, shard) == CONSUMED
    assert _filing(home / LIBRARY) == MERGED


# closest: test_a_folder_sync_files_each_note_under_its_own_tags; not extended because that reads
# what came out, and this which tables the copy by name was given
def test_no_table_that_files_rows_under_a_numbered_table_is_copied_by_name(tmp_path, monkeypatch):
    """A by-name copy keeps the archive's numbers, so ``item_tags`` copied by name files each note
    under this library's tag of that number. The copy only ever sees tables that reference no
    numbered table: ``items`` goes through it, ``tags`` and ``item_tags`` never do, and no table it
    copied declares a reference into a table the merge numbered."""
    from personalclaw.durability import by_name_rows, numbered_rows

    snap, live = tmp_path / "snap.db", tmp_path / "live.db"
    _two_libraries(snap, live)
    copied: list[str] = []
    numbered: dict[str, tuple[str, ...]] = {}
    by_name = by_name_rows.by_name_insert
    numbered_of = numbered_rows.numbered_tables

    def recorded(conn, table):
        copied.append(table)
        return by_name(conn, table)

    def seen(conn, tables):
        found = numbered_of(conn, tables)
        numbered.update(found)
        return found

    monkeypatch.setattr(by_name_rows, "by_name_insert", recorded)
    monkeypatch.setattr(numbered_rows, "numbered_tables", seen)

    left: list[str] = []
    snapshot._merge_sqlite_attach(snap, live, LIBRARY, left_unchanged=left)

    assert left == []
    assert "tags" in numbered and "items" in copied
    assert {"tags", "item_tags"}.isdisjoint(copied)
    conn = sqlite3.connect(live)
    try:
        assert [t for t in copied if numbered_rows.references(conn, t, numbered)] == []
    finally:
        conn.close()
    assert _filing(live) == MERGED


def test_a_merge_restore_opens_the_snapshots_documents_here(tmp_path, monkeypatch):
    """A snapshot of another home names that home's files folder for each document; merged in,
    each points at its copy in this home's folder at once, while the gateway that ran the merge
    keeps the library open."""
    before = tmp_path / "before"
    _home_with_library(before, "Garden plan", (1.0, 0.0, 0.0, 0.0), monkeypatch)
    files = before / "workspace" / "knowledge" / "files"
    files.mkdir(parents=True)
    store = KnowledgeStore(str(before / LIBRARY))
    try:
        item = store.create_typed_item(item_type="document", title="planting-calendar.txt")
        (files / f"{item}.txt").write_bytes(b"sow beans in May")
        store.update_item(item, file_path=str(files / f"{item}.txt"), mime_type="text/plain")
        store.db.commit()
    finally:
        store.close()
    tarball = _snapshot_of(before, tmp_path / "snapshots", monkeypatch)
    now = tmp_path / "now"
    _home_with_library(now, "Kitchen quotes", (0.0, 1.0, 0.0, 0.0), monkeypatch)

    assert snapshot.restore_merge(tarball, None)["left_unchanged"] == []

    conn = sqlite3.connect(str(now / LIBRARY))
    try:
        kept = conn.execute("SELECT file_path FROM items WHERE id = ?", (item,)).fetchone()[0]
    finally:
        conn.close()
    assert kept == str(now / "workspace" / "knowledge" / "files" / f"{item}.txt")


def _folder_file(path: Path) -> tuple[str, str]:
    """A watched folder's source row in the library at *path*, and one file it brought in."""
    store = KnowledgeStore(str(path))
    try:
        folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
        code = store.create_typed_item(
            item_type="gist",
            title="app.py",
            content="def handler(): pass",
            provider="watched-dir",
            source_id=folder,
            guid="app.py",
        )
        assert code
        return folder, code
    finally:
        store.close()


def _alter(path: Path, *statements: str) -> None:
    conn = sqlite3.connect(str(path))
    try:
        for statement in statements:
            conn.execute(statement)
        conn.commit()
    finally:
        conn.close()


def _columns(path: Path, table: str) -> list[str]:
    conn = sqlite3.connect(str(path))
    try:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
    finally:
        conn.close()


LISTING_COLUMNS = (("sources", "listed"), ("items", "source_listed"))


def test_a_merge_of_an_archive_from_before_the_listing_columns_brings_its_rows_in(tmp_path):
    """An archive taken before ``sources.listed`` and ``items.source_listed`` has one column fewer
    in each; its rows come in by name with both NULL, and its folder's file stays found, not
    listed, because its folder's row came too."""
    snap, live = tmp_path / "snap.db", tmp_path / "live.db"
    _library(snap, "Garden plan", (1.0, 0.0, 0.0, 0.0))
    folder, code = _folder_file(snap)
    _alter(
        snap,
        *(
            f"ALTER TABLE {table} DROP COLUMN {column}"
            for table, column in LISTING_COLUMNS
            if column in _columns(snap, table)
        ),
    )
    _library(live, "Kitchen quotes", (0.0, 1.0, 0.0, 0.0))
    assert all(column in _columns(live, table) for table, column in LISTING_COLUMNS)

    left: list[str] = []
    snapshot._merge_sqlite_attach(snap, live, LIBRARY, left_unchanged=left)

    assert left == []
    assert _titles(live) == ["Garden plan", "Kitchen quotes", "app.py"]
    conn = sqlite3.connect(str(live))
    try:
        assert conn.execute("SELECT listed FROM sources WHERE id = ?", (folder,)).fetchall() == [
            (None,)
        ]
        stamps = conn.execute("SELECT source_listed FROM items").fetchall()
    finally:
        conn.close()
    assert stamps == [(None,)] * 3
    store = KnowledgeStore(str(live))
    try:
        stats = store.get_stats()
    finally:
        store.close()
    assert (stats["items"], stats["indexed_items"]) == (2, 1)


def test_a_merge_still_skips_a_table_whose_archive_has_a_column_this_build_lacks(tmp_path):
    snap, live = tmp_path / "snap.db", tmp_path / "live.db"
    _library(snap, "Garden plan", (1.0, 0.0, 0.0, 0.0))
    _alter(snap, "ALTER TABLE items ADD COLUMN later_column TEXT")
    _library(live, "Kitchen quotes", (0.0, 1.0, 0.0, 0.0))

    left: list[str] = []
    snapshot._merge_sqlite_attach(snap, live, LIBRARY, left_unchanged=left)

    assert left == [f"{LIBRARY} (items)"]
    assert _titles(live) == ["Kitchen quotes"]


def _attached(tmp_path: Path, live_table: str, archive_table: str) -> sqlite3.Connection:
    """A live file holding *live_table* with an archive holding *archive_table* attached as
    ``src``, one row in it."""
    archive = tmp_path / "archive.db"
    _alter(archive, archive_table, "INSERT INTO things (id, name) VALUES ('a', 'Garden plan')")
    conn = sqlite3.connect(str(tmp_path / "live.db"))
    conn.execute(live_table)
    conn.execute("ATTACH DATABASE ? AS src", (str(archive),))
    return conn


def _by_name(conn: sqlite3.Connection, table: str) -> str:
    """``durability.by_name_rows.by_name_insert``, imported when called, so a tree without that
    module fails each by-name case on its own."""
    from personalclaw.durability import by_name_rows

    return by_name_rows.by_name_insert(conn, table)


def test_a_by_name_copy_matches_names_without_case_and_fills_what_the_archive_lacks(tmp_path):
    conn = _attached(
        tmp_path,
        'CREATE TABLE things (ID TEXT PRIMARY KEY, "Name" TEXT, added INTEGER, '
        "kept INTEGER NOT NULL DEFAULT 1)",
        "CREATE TABLE things (id TEXT PRIMARY KEY, name TEXT)",
    )
    try:
        conn.execute(_by_name(conn, "things"))
        assert conn.execute("SELECT * FROM main.things").fetchall() == [
            ("a", "Garden plan", None, 1)
        ]
    finally:
        conn.close()


def test_a_by_name_copy_folds_only_the_ascii_letters_as_sqlite_does(tmp_path):
    """SQLite takes ``Straße`` and ``strasse`` for two columns, so the archive's ``strasse`` fills
    the live ``strasse`` alone, and an archive's ``STRASSE`` is not the live ``Straße``."""
    conn = _attached(
        tmp_path,
        'CREATE TABLE things (id TEXT PRIMARY KEY, name TEXT, "Straße" TEXT, strasse TEXT)',
        "CREATE TABLE things (id TEXT PRIMARY KEY, name TEXT, STRASSE TEXT)",
    )
    try:
        conn.execute("UPDATE src.things SET STRASSE = 'Hauptstraße 1'")
        conn.execute(_by_name(conn, "things"))
        assert conn.execute("SELECT * FROM main.things").fetchall() == [
            ("a", "Garden plan", None, "Hauptstraße 1")
        ]
        conn.execute('ALTER TABLE main.things DROP COLUMN "strasse"')
        with pytest.raises(sqlite3.OperationalError):
            _by_name(conn, "things")
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("live_table", "archive_table"),
    [
        (
            "CREATE TABLE things (id TEXT PRIMARY KEY, name TEXT)",
            "CREATE TABLE things (id TEXT PRIMARY KEY, name TEXT, extra TEXT)",
        ),
        (
            "CREATE TABLE things (id TEXT PRIMARY KEY, name TEXT, added INTEGER NOT NULL)",
            "CREATE TABLE things (id TEXT PRIMARY KEY, name TEXT)",
        ),
    ],
)
def test_a_by_name_copy_refuses_what_it_cannot_fill(tmp_path, live_table, archive_table):
    conn = _attached(tmp_path, live_table, archive_table)
    try:
        with pytest.raises(sqlite3.OperationalError):
            _by_name(conn, "things")
        assert conn.execute("SELECT COUNT(*) FROM main.things").fetchone() == (0,)
    finally:
        conn.close()
