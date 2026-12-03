"""The library's counts are true: over a home of 5,000 things, ``total`` and every filter value's
count (the ``store`` facet among them) equal a count of the things that have that value, and every
one of the 5,000 is a row. The knowledge list used to answer 100 at a time, and the page counted
only what it had fetched."""

from __future__ import annotations

import json
import shutil
import uuid
from collections import Counter

import pytest
from library_shared import artifacts, client, isolate, knowledge_store

pytestmark = pytest.mark.deep


KNOWLEDGE, ARTIFACTS = 4_800, 200
TYPES = ("note", "bookmark", "pdf", "image", "journal")
TAGS = ("garden", "homelab", "travel")


@pytest.fixture
def home(tmp_path, monkeypatch):
    return isolate(tmp_path, monkeypatch)


_ARTIFACT_KINDS = ("markdown", "widget")


def _seed_artifacts(count: int) -> None:
    """*count* artifacts, ``Artifact <i>``, markdown and widget in turn, as the provider writes
    them: the first of each kind through `create`, and every other one a copy of that record (its
    ``meta.json`` named and slugged for it, its ``current.html`` and its first version) written
    straight to the store. 200 creates through the provider were most of this test's time, each
    one checking every path it touches; `test_a_seeded_artifact_reads_as_one_the_provider_wrote`
    holds the copies to the provider's own records."""
    prov = artifacts()
    written = {
        kind: prov.create(name=f"Artifact {i}", content="# A", kind=kind, source="manual")
        for i, kind in enumerate(_ARTIFACT_KINDS[:count])
    }
    for i in range(len(written), count):
        src = prov._root / written[_ARTIFACT_KINDS[i % 2]].slug
        dest = prov._root / f"artifact-{i}"
        shutil.copytree(src, dest)
        meta = json.loads((src / "meta.json").read_text(encoding="utf-8"))
        meta.update(slug=dest.name, name=f"Artifact {i}")
        (dest / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")


def _seed() -> dict:
    """4,800 knowledge items written straight to the store (its writer would take most of a minute)
    and 200 artifacts written as the provider writes them (`_seed_artifacts`); what each facet
    should count."""
    store = knowledge_store()
    tag_ids = {}
    for name in TAGS:
        store.db.execute(
            "INSERT INTO tags (name, created_at) VALUES (?, '2026-10-01T00:00:00+00:00')", (name,)
        )
        tag_ids[name] = store.db.execute("SELECT id FROM tags WHERE name = ?", (name,)).fetchone()[
            0
        ]
    expect: dict[str, Counter] = {"kind": Counter(), "tag": Counter(), "state": Counter()}
    kinds = {
        "note": "note",
        "journal": "note",
        "bookmark": "link",
        "pdf": "document",
        "image": "media",
    }
    rows, links = [], []
    for i in range(KNOWLEDGE):
        item_type = TYPES[i % len(TYPES)]
        read = ("unread", "reading", "read")[i % 3]
        item_id = uuid.uuid4().hex
        rows.append(
            (
                item_id,
                f"Item {i}",
                "body",
                item_type,
                read,
                f"2026-10-{1 + i % 28:02d}T10:00:00+00:00",
            )
        )
        expect["kind"][kinds[item_type]] += 1
        expect["state"][read] += 1
        tag = TAGS[i % len(TAGS)]
        links.append((item_id, tag_ids[tag]))
        expect["tag"][tag] += 1
    store.db.executemany(
        "INSERT INTO items (id, title, content, item_type, read_state, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?6)",
        rows,
    )
    store.db.executemany(
        "INSERT INTO item_tags (item_id, tag_id, added_at) "
        "VALUES (?, ?, '2026-10-01T00:00:00+00:00')",
        links,
    )
    _seed_artifacts(ARTIFACTS)
    for i in range(ARTIFACTS):
        expect["kind"]["document" if _ARTIFACT_KINDS[i % 2] == "markdown" else "page"] += 1
    return expect


def _as_read(prov) -> list[dict]:
    """Every artifact *prov* holds as a read of it gives it: its record, its body and its
    versions, the times it was made at left out."""
    rows = []
    for art in sorted(prov.list(), key=lambda a: a.slug):
        full = prov.get(art.slug)
        row = full.to_dict()
        for key in ("created_at", "updated_at"):
            row.pop(key)
        for event in row["events"]:
            event.pop("ts")
        rows.append({**row, "versions": prov.list_versions(art.slug)})
    return rows


def test_a_seeded_artifact_reads_as_one_the_provider_wrote(tmp_path, monkeypatch):
    """The seed's copies are the provider's own records: four artifacts seeded, and the same four
    made through `create` in another home, read the same, record, body and versions."""
    isolate(tmp_path / "seeded", monkeypatch)
    _seed_artifacts(4)
    seeded = _as_read(artifacts())
    isolate(tmp_path / "written", monkeypatch)
    prov = artifacts()
    for i in range(4):
        prov.create(
            name=f"Artifact {i}", content="# A", kind=_ARTIFACT_KINDS[i % 2], source="manual"
        )
    written = _as_read(prov)
    assert len(seeded) == 4 and seeded == written


# The seed writes its artifacts straight to the store (`_seed_artifacts`), so the time is the
# library's read of 5,000 things; a loaded run took the provider-written seed past 30 s, then 90.
@pytest.mark.timeout(60)
@pytest.mark.asyncio
async def test_the_total_and_every_count_are_true_over_5000_things(home):
    expect = _seed()
    async with client(home) as c:
        body = await (await c.get("/api/library")).json()
        narrowed = await (await c.get("/api/library?kind=link&store=knowledge")).json()
    assert body["total"] == KNOWLEDGE + ARTIFACTS
    assert len(body["items"]) == KNOWLEDGE + ARTIFACTS and body["complete"] is True
    facets = body["facets"]
    assert facets["store"] == {"knowledge": KNOWLEDGE, "artifacts": ARTIFACTS}
    assert facets["kind"] == dict(expect["kind"])
    assert {k: v for k, v in facets["tag"].items() if k in TAGS} == dict(expect["tag"])
    assert {k: v for k, v in facets["state"].items() if k in ("unread", "reading", "read")} == dict(
        expect["state"]
    )
    assert facets["made"] == {
        "not_recorded": 3 * KNOWLEDGE // 5,
        "you": 2 * KNOWLEDGE // 5 + ARTIFACTS,
    }
    assert facets["project"] == {"none": KNOWLEDGE + ARTIFACTS}
    # A filter narrows the rows, and a facet is counted over what every OTHER filter leaves, so
    # Kind still offers every kind of knowledge.
    assert narrowed["total"] == expect["kind"]["link"] == len(narrowed["items"])
    assert {r["kind"] for r in narrowed["items"]} == {"link"}
    assert narrowed["facets"]["kind"]["note"] == expect["kind"]["note"]
    assert narrowed["facets"]["store"] == {"knowledge": expect["kind"]["link"]}
