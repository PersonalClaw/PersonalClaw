"""What the Library lists of what a source brought in, as the knowledge store writes and counts it.

`semantics.listed_by_source_sql` says whether the Library lists one item. This module keeps that
answer true while its inputs change: a removed source's stamp, written in the delete's transaction;
an undo that puts an item back without lowering a stamp or losing a carrier written since; and the
stats' counts, what the Library lists beside the indexed files search reaches, in one scan.

``removed_sources`` keeps each removed source's id and whether the Library listed what it brought
in, so an undo that inserts again an item of that source stamps it as the removal stamped its
siblings. A listed stamp is never lowered.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .semantics import carriers_sql, listed_by_source_sql, source_lists_its_items

REMOVED_SOURCES_DDL = (
    "CREATE TABLE IF NOT EXISTS removed_sources (id TEXT PRIMARY KEY, listed INTEGER NOT NULL)"
)


def listed_column(value: Any) -> int | None:
    """A source's ``listed`` as its column keeps it: ``NULL`` for "by its kind", else 0 or 1."""
    return None if value is None else (1 if value else 0)


def stamp_removed_source(db: Any, source: Mapping[str, Any]) -> None:
    """Stamp what *source* (a ``sources`` row, serialized) brought in with whether the Library
    listed it (`source_lists_its_items`), before its row is deleted: `semantics.item_is_listed`
    reads the stamp (``items.source_listed``) once the row is gone, and a listed stamp is never
    lowered. A source that lists its items also stamps listed every item it carried as a second
    source (``also_seen_in``), so a followed feed's post merged into a hidden source's item stays
    listed after the feed is removed. The removal is kept in ``removed_sources`` too. The caller
    holds the transaction."""
    source_id = source["id"]
    stamp = int(source_lists_its_items(source))
    db.execute(
        "UPDATE items SET source_listed = MAX(COALESCE(source_listed, 0), ?) WHERE source_id = ?",
        (stamp, source_id),
    )
    if stamp:
        db.execute(
            "UPDATE items SET source_listed = 1 WHERE EXISTS "
            f"(SELECT 1 FROM {carriers_sql('items')} WHERE j.value = ?)",
            (source_id,),
        )
    db.execute(
        "INSERT INTO removed_sources (id, listed) VALUES (?, ?) "
        "ON CONFLICT(id) DO UPDATE SET listed = MAX(listed, excluded.listed)",
        (source_id, stamp),
    )


def _doc(value: Any) -> dict:
    """``file_metadata`` as the object it holds, or ``{}`` for none or for text that is not one."""
    try:
        doc = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def _carried_by(doc: Mapping[str, Any]) -> list:
    """The ``also_seen_in`` list of *doc*, or ``[]`` when it holds none."""
    seen = doc.get("also_seen_in")
    return list(seen) if isinstance(seen, list) else []


def _a_removed_carrier_listed(db: Any, carriers: list) -> bool:
    """Whether a source in *carriers* (an item's ``also_seen_in``) was removed while the Library
    listed what it brought in, with no source of that id now: that removal stamped listed every
    item it carried, so an item not there to stamp takes the stamp when an undo puts it back."""
    ids = [c for c in carriers if isinstance(c, str) and c]
    if not ids:
        return False
    found = db.execute(
        "SELECT 1 FROM removed_sources r WHERE r.listed = 1 "
        "AND r.id IN (SELECT value FROM json_each(?)) "
        "AND NOT EXISTS (SELECT 1 FROM sources s WHERE s.id = r.id) LIMIT 1",
        (json.dumps(ids),),
    ).fetchone()
    return found is not None


def restored_row(db: Any, row: Mapping[str, Any], live: Mapping[str, Any] | None) -> dict:
    """*row*, an ``items`` row an undo puts back (`KnowledgeStore.snapshot_items`), with the listing
    inputs written since the snapshot kept rather than replayed. *live* is the row as it is now (its
    ``source_listed`` and ``file_metadata``), or None when the undo inserts it again.

    The stamp is the higher of the snapshot's and the live row's, and NULL only when both are, since
    NULL is what lists an item with no source. An item inserted again whose source, or a source that
    carried it (its ``also_seen_in``), has been removed since takes the stamp that removal gave the
    items it stamped (``removed_sources``). ``also_seen_in`` is the snapshot's list with the live
    row's later carriers added. So an undo never lowers a removal's stamp and never loses a
    carrier."""
    out = dict(row)
    kept = (row.get("source_listed"), live["source_listed"] if live is not None else None)
    stamps = [s for s in kept if s is not None]
    source_id = row.get("source_id")
    if live is None and source_id:
        gone = db.execute(
            "SELECT listed FROM removed_sources WHERE id = ? "
            "AND NOT EXISTS (SELECT 1 FROM sources WHERE id = ?)",
            (source_id, source_id),
        ).fetchone()
        if gone is not None:
            stamps.append(gone[0])
    if live is None and _a_removed_carrier_listed(db, _carried_by(_doc(row.get("file_metadata")))):
        stamps.append(1)
    if stamps or "source_listed" in row:
        out["source_listed"] = max(stamps) if stamps else None
    if live is not None:
        doc = _doc(row.get("file_metadata"))
        mine = _carried_by(doc)
        later = [c for c in _carried_by(_doc(live["file_metadata"])) if c not in mine]
        if later:
            out["file_metadata"] = json.dumps({**doc, "also_seen_in": [*mine, *later]})
    return out


def library_counts(db: Any, artifact_type: str) -> dict[str, int]:
    """The stats' ``items``, what the Library lists (an artifact's mirror, typed *artifact_type*,
    left out), and ``indexed_items``, the active files it does not list, which search reaches. One
    scan, which reads each row's listing once (`listed_by_source_sql`). ``items`` counts archived
    rows, as it always has."""
    counts = {"items": 0, "indexed_items": 0}
    for listed, reached, count in db.execute(
        f"SELECT {listed_by_source_sql('items')} AS listed, "
        "(status = 'active' AND COALESCE(is_archived, 0) = 0) AS reached, COUNT(*) "
        "FROM items WHERE item_type != ? GROUP BY listed, reached",
        (artifact_type,),
    ):
        if listed:
            counts["items"] += count
        elif reached:
            counts["indexed_items"] += count
    return counts


def is_listed(db: Any, item_id: str) -> bool:
    """Whether the Library lists the item *item_id* (`listed_by_source_sql`); False for none."""
    row = db.execute(
        f"SELECT {listed_by_source_sql('i')} FROM items i WHERE i.id = ?", (item_id,)
    ).fetchone()
    return bool(row and row[0])


def tag_counts_sql() -> str:
    """The ``usage_count`` and ``listed_count`` columns of a tag ``t``: every active item the tag is
    on, and the part the Library's tag filter lists, without an indexed source's files."""
    live = (
        "FROM item_tags it JOIN items i ON i.id = it.item_id WHERE it.tag_id = t.id "
        "AND i.status = 'active' AND COALESCE(i.is_archived, 0) = 0"
    )
    return (
        f"(SELECT COUNT(*) {live}) AS usage_count, "
        f"(SELECT COUNT(*) {live} AND {listed_by_source_sql('i')}) AS listed_count"
    )
