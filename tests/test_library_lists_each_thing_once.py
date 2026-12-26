"""The library lists each thing once.

An artifact and the search mirror the artifacts index keeps of it are one row, the artifact's. A
scheduled report is one row however many runs it has made. An intent that has kept findings is one
row, its findings log, and an intent with none is no row at all. What a followed feed or web page
brought in is listed; what any other source brought in (a watched folder's files, a source an app
adds, a kind its creator named) is found, not listed, until its source says to list it. Found means
wherever the user names it: a search, its source, an entity, a collection, Pinned or a project.
Browsing (the list, its kind, made, store, state and tag filters) leaves it out, and every count a
link shows is what the link opens. Removing a source keeps that answer for what it brought in,
and an undo keeps it too.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from library_shared import (
    artifacts,
    client,
    intent,
    isolate,
    knowledge_store,
    mirror,
    note,
    project,
    report,
    write_up,
)

from personalclaw.sqlite_compat import sqlite3


@pytest.fixture
def home(tmp_path, monkeypatch):
    return isolate(tmp_path, monkeypatch)


@pytest.mark.asyncio
async def test_each_thing_is_one_row(home):
    plan = artifacts().create(name="Lisbon trip plan", content="# Day one", kind="markdown")
    mirror(plan.slug, "Lisbon trip plan")
    kept = note("Router manual notes")
    weekly = report("Weekly perf digest")
    write_up("Weekly perf digest", "First run.")
    write_up("Weekly perf digest", "Second run.")
    intent("homelab", "Anything that could improve my homelab", "Use ZFS snapshots", "Add a UPS")
    intent("quiet", "Cheap ways to cut the power bill")
    async with client(home) as c:
        answer = await c.get("/api/library")
        body = await answer.json()
    refs = [r["ref"] for r in body["items"]]
    assert sorted(refs) == sorted(
        [f"artifact:{plan.slug}", f"knowledge:{kept}", f"report:{weekly.id}", "findings:homelab"]
    ), refs
    assert len(refs) == len(set(refs)) == body["total"] == 4
    assert body["complete"] is True and body["failed"] == []
    findings = next(r for r in body["items"] if r["ref"] == "findings:homelab")
    assert findings["title"] == "Anything that could improve my homelab"
    assert findings["excerpt"] == "Add a UPS"
    assert findings["kind"] == "report" and findings["format"] == "findings"


@pytest.mark.asyncio
async def test_every_row_has_one_shape(home):
    artifacts().create(name="Seed list", content="# Seeds", kind="markdown")
    note("A note")
    report("Weekly perf digest")
    intent("homelab", "Anything that could improve my homelab", "Use ZFS snapshots")
    async with client(home) as c:
        body = await (await c.get("/api/library")).json()
    shapes = {tuple(sorted(r)) for r in body["items"]}
    assert len(shapes) == 1, shapes
    assert {
        "ref",
        "title",
        "kind",
        "format",
        "store",
        "made",
        "made_label",
        "from",
        "contributor",
        "project",
        "collections",
        "tags",
        "created_at",
        "activity_at",
        "read",
        "state",
        "excerpt",
        "size",
        "version",
        "thumb",
    } <= set(next(iter(shapes)))


def _sighting(store, source: str, provider: str, title: str, content: str, kind: str, **kw) -> str:
    """An item of type *kind* that *source* brought in, as its poll keeps one."""
    item_id = store.create_typed_item(
        item_type=kind,
        title=title,
        content=content,
        provider=provider,
        source_id=source,
        guid=title,
        **kw,
    )
    assert item_id
    return item_id


async def _refs(c, **params: str) -> list[str]:
    body = await (await c.get("/api/library", params=params)).json()
    return sorted(r["ref"] for r in body["items"])


async def _item_ids(c) -> list[str]:
    body = await (await c.get("/api/knowledge/items")).json()
    return sorted(i["id"] for i in body["items"])


async def _home(c) -> dict:
    return await (await c.get("/api/knowledge/library-home")).json()


async def _home_ids(c) -> list[str]:
    return sorted(i["id"] for i in (await _home(c))["recently_added"])


# closest: test_each_thing_is_one_row; not extended because every row there is listed, and here the
# source that brought it in decides whether it is
@pytest.mark.asyncio
async def test_an_indexed_sources_files_are_found_not_listed(home):
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    repo = store.create_source(name="Repo", provider="git-repo", kind="external")
    feed = store.create_source(name="News", provider="watched-feed", kind="feed")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    readme = _sighting(store, repo, "git-repo", "README.md", "repo readme", "bookmark")
    post = _sighting(store, feed, "watched-feed", "Release notes", "a new release", "bookmark")
    mine = note("Groceries")
    async with client(home) as c:
        assert await _refs(c) == sorted([f"knowledge:{mine}", f"knowledge:{post}"])
        assert f"knowledge:{code}" in await _refs(c, q="handler")
        assert await _refs(c, source=folder) == [f"knowledge:{code}"]
        assert await _refs(c, source=repo) == [f"knowledge:{readme}"]
        assert await _refs(c, made="sources") == [f"knowledge:{post}"]
        assert store.get_stats()["items"] == 2
        answer = await c.patch(f"/api/knowledge/sources/{folder}", json={"listed": True})
        assert answer.status == 200
        assert (await answer.json())["source"]["lists_its_files"] is True
        assert await _refs(c) == sorted(f"knowledge:{i}" for i in (mine, post, code))
        answer = await c.patch(f"/api/knowledge/sources/{folder}", json={"listed": None})
        assert (await answer.json())["source"]["lists_its_files"] is False
        assert await _refs(c) == sorted([f"knowledge:{mine}", f"knowledge:{post}"])
    stamps = store.db.execute("SELECT source_listed FROM items").fetchall()
    assert [r[0] for r in stamps] == [None] * 4, "the switch writes no stamp"


@pytest.mark.asyncio
async def test_followed_feeds_and_pages_stay_listed_and_indexed_files_do_not(home):
    store = knowledge_store()
    feed = store.create_source(name="News", provider="watched-feed", kind="feed")
    page = store.create_source(name="Changelog", provider="watched-page", kind="web_page")
    code = store.create_source(
        name="Code", provider="watched-dir", kind="dir", spec={"path": "/code", "include": ["*.py"]}
    )
    post = _sighting(store, feed, "watched-feed", "Release notes", "a new release", "bookmark")
    entry = _sighting(store, page, "watched-page", "v2 shipped", "what changed", "bookmark")
    app = _sighting(store, code, "watched-dir", "app.py", "def handler(): pass", "gist")
    listed = sorted([post, entry])
    async with client(home) as c:
        assert await _refs(c) == [f"knowledge:{i}" for i in listed]
        items = await (await c.get("/api/knowledge/items")).json()
        assert sorted(i["id"] for i in items["items"]) == listed
        assert store.get_stats()["items"] == 2
        assert f"knowledge:{app}" in await _refs(c, q="handler")
        assert await _refs(c, source=code) == [f"knowledge:{app}"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["app", "made-up-kind"])
async def test_a_source_of_any_other_kind_is_found_not_listed_until_its_switch_lists_it(home, kind):
    store = knowledge_store()
    other = store.create_source(name="Other", provider="watched-feed", kind=kind)
    feed = store.create_source(name="News", provider="watched-feed", kind="feed")
    found = _sighting(store, other, "watched-feed", "Quarterly plan", "budget lines", "bookmark")
    post = _sighting(store, feed, "watched-feed", "Release notes", "a new release", "bookmark")
    async with client(home) as c:
        assert await _refs(c) == [f"knowledge:{post}"]
        items = await (await c.get("/api/knowledge/items")).json()
        assert [i["id"] for i in items["items"]] == [post]
        assert store.get_stats()["items"] == 1
        assert f"knowledge:{found}" in await _refs(c, q="budget")
        assert await _refs(c, source=other) == [f"knowledge:{found}"]
        answer = await c.patch(f"/api/knowledge/sources/{other}", json={"listed": True})
        assert answer.status == 200
        source = (await answer.json())["source"]
        assert (source["lists_its_files"], source["listed_by_default"]) == (True, False)
        assert await _refs(c) == sorted(f"knowledge:{i}" for i in (post, found))
        assert store.get_stats()["items"] == 2
        answer = await c.patch(f"/api/knowledge/sources/{other}", json={"listed": None})
        assert (await answer.json())["source"]["lists_its_files"] is False
        assert await _refs(c) == [f"knowledge:{post}"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("kind", "listed"),
    [
        ("dir", False),
        ("external", False),
        ("app", False),
        ("made-up-kind", False),
        ("feed", True),
        ("web_page", True),
    ],
)
async def test_each_door_lists_or_finds_a_kinds_items_alike(home, kind, listed):
    store = knowledge_store()
    source = store.create_source(name="Source", provider="watched-feed", kind=kind)
    item = _sighting(store, source, "watched-feed", "Quarterly plan", "budget lines", "bookmark")
    shown = [item] if listed else []
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == [f"knowledge:{i}" for i in shown]
        assert await _item_ids(c) == shown
        assert await _home_ids(c) == shown
        assert f"knowledge:{item}" in await _refs(c, q="budget")
        assert await _refs(c, source=source) == [f"knowledge:{item}"]
    stats = store.get_stats()
    assert (stats["items"], stats["indexed_items"]) == (len(shown), 1 - len(shown))


def test_the_kinds_listed_by_default_are_feeds_web_pages_and_the_artifacts_mirror(home):
    from personalclaw.dashboard.handlers.knowledge import _kind_descriptor
    from personalclaw.knowledge import semantics
    from personalclaw.knowledge.artifact_ingest import ARTIFACT_SOURCE_KIND
    from personalclaw.knowledge_providers.feed_source import FeedSourceProvider
    from personalclaw.knowledge_providers.web_source import WebSourceProvider

    listed = getattr(semantics, "LISTED_SOURCE_KINDS", None)
    assert listed == {"feed", "web_page", ARTIFACT_SOURCE_KIND}
    store = knowledge_store()
    named = {_kind_descriptor(p(store))["kind"] for p in (FeedSourceProvider, WebSourceProvider)}
    assert listed == named | {ARTIFACT_SOURCE_KIND}


def test_the_rule_for_a_row_and_the_rule_for_a_query_say_the_same():
    """`item_is_listed` answers for a row already read, `listed_by_source_sql` for a query: the list
    goes by the first and its counts by the second. They are held against each other for each
    owner, stamp and carrier an item can have, with text that is no JSON or holds no list."""
    from personalclaw.knowledge import listing, semantics

    sources = {
        "feed": ("feed", None),
        "folder": ("dir", None),
        "feed-off": ("feed", 0),
        "folder-on": ("dir", 1),
    }
    carried = (
        [],
        ["gone"],
        ["folder", "feed-off"],
        ["folder", "feed"],
        ["folder-on"],
        [None, 1],
        "feed",
        {"feed": 1},
        None,
    )
    texts = [None, "", "also_seen_in", "[]", '["also_seen_in"]', '"also_seen_in"', "{}"]
    texts += [json.dumps({"also_seen_in": c}) for c in carried]
    rows = [
        (owner, stamp, text)
        for owner in (None, "", "gone", *sources)
        for stamp in (None, 0, 1)
        for text in texts
    ]
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sources (id TEXT PRIMARY KEY, kind TEXT, listed INTEGER)")
    db.execute(
        "CREATE TABLE items (id INTEGER PRIMARY KEY, source_id TEXT, source_listed INTEGER, "
        "file_metadata TEXT)"
    )
    db.executemany(
        "INSERT INTO sources VALUES (?, ?, ?)", [(i, *how) for i, how in sources.items()]
    )
    db.executemany(
        "INSERT INTO items VALUES (?, ?, ?, ?)", [(n, *row) for n, row in enumerate(rows)]
    )
    query = semantics.listed_by_source_sql("i")
    asked = [bool(r[0]) for r in db.execute(f"SELECT {query} FROM items i ORDER BY i.id")]

    lists = {
        i: semantics.source_lists_its_items({"kind": kind, "listed": listed})
        for i, (kind, listed) in sources.items()
    }
    read = [
        semantics.item_is_listed(owner, stamp, listing._doc(text).get("also_seen_in"), lists)
        for owner, stamp, text in rows
    ]
    apart = [row for row, by_query, by_row in zip(rows, asked, read) if by_query != by_row]
    assert not apart, f"the two forms differ, {len(apart)} times: {apart[:3]}"
    assert len(read) == 336 and set(read) == {True, False}, "a case is missing"


def _columns(store, table: str) -> list[str]:
    return [r[1] for r in store.db.execute(f"PRAGMA table_info({table})")]


def _stored(store) -> dict[str, list[dict]]:
    return {
        "sources": [dict(r) for r in store.db.execute("SELECT * FROM sources ORDER BY id")],
        "items": [dict(r) for r in store.db.execute("SELECT * FROM items ORDER BY id")],
    }


@pytest.mark.asyncio
async def test_the_upgrade_lists_no_indexed_file_and_writes_no_rows(home):
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    mine = note("Groceries")
    for table, column in (("sources", "listed"), ("items", "source_listed")):
        if column in _columns(store, table):
            store.db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    before = _stored(store)
    store.close()
    upgraded = knowledge_store()
    assert "listed" in _columns(upgraded, "sources")
    assert "source_listed" in _columns(upgraded, "items")
    after = _stored(upgraded)
    assert [row.pop("listed") for row in after["sources"]] == [None]
    assert [row.pop("source_listed") for row in after["items"]] == [None, None]
    assert after == before
    async with client(home, knowledge=upgraded) as c:
        assert await _refs(c) == [f"knowledge:{mine}"]
        assert f"knowledge:{code}" in await _refs(c, q="handler")


def test_a_column_two_openers_both_add_is_added_once():
    from personalclaw.knowledge.columns import add_column

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE items (id TEXT)")
    add_column(db, "items", "source_listed INTEGER")
    add_column(db, "items", "source_listed INTEGER")
    assert [r[1] for r in db.execute("PRAGMA table_info(items)")] == ["id", "source_listed"]
    with pytest.raises(sqlite3.OperationalError):
        add_column(db, "no_such_table", "source_listed INTEGER")


@pytest.mark.asyncio
async def test_a_removed_source_keeps_the_librarys_answer_for_what_it_brought_in(home):
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    feed = store.create_source(name="News", provider="watched-feed", kind="feed")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    post = _sighting(store, feed, "watched-feed", "Release notes", "a new release", "bookmark")
    mine = note("Groceries")
    listed = sorted([mine, post])
    async with client(home, knowledge=store) as c:
        for source in (folder, feed):
            assert (await c.delete(f"/api/knowledge/sources/{source}")).status == 200
        assert store.list_sources() == []
        assert await _refs(c) == [f"knowledge:{i}" for i in listed]
        assert await _item_ids(c) == listed
        assert await _home_ids(c) == listed
        assert f"knowledge:{code}" in await _refs(c, q="handler")
    stats = store.get_stats()
    assert (stats["items"], stats["indexed_items"]) == (2, 1)


@pytest.mark.asyncio
async def test_an_item_whose_source_went_before_the_upgrade_stays_listed(home):
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    store.db.execute("DELETE FROM sources WHERE id = ?", (folder,))
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == [f"knowledge:{code}"]
        assert await _item_ids(c) == [code]
    assert store.get_stats()["indexed_items"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("removed", [("feed", "pack"), ("pack", "feed"), ("pack",)])
async def test_a_followed_feeds_story_stays_listed_when_a_hidden_source_had_it_first(home, removed):
    """A story a hidden source carried first is listed while a followed feed also carries it,
    and stays listed whichever of the two is removed first; the hidden source's other item, which
    no listed source carried, stays found but not listed, its stamp 0 once its source is gone."""
    store = knowledge_store()
    pack = store.create_source(name="Stories", provider="story-pack", kind="external")
    feed = store.create_source(name="Front page", provider="watched-feed", kind="feed")
    story = _sighting(store, pack, "story-pack", "A story", "story text", "bookmark")
    alone = _sighting(store, pack, "story-pack", "Another story", "pack only", "bookmark")
    sources = {"feed": feed, "pack": pack}
    ref = [f"knowledge:{story}"]
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == []
        assert store.record_also_seen_in(story, feed)
        for step in ("", *removed):
            if step:
                answer = await c.delete(f"/api/knowledge/sources/{sources[step]}")
                assert answer.status == 200
            assert await _refs(c) == ref, step
            assert await _item_ids(c) == [story], step
            stats = store.get_stats()
            assert (stats["items"], stats["indexed_items"]) == (1, 1), step
        assert f"knowledge:{alone}" in await _refs(c, q="pack")
    stamp = store.db.execute("SELECT source_listed FROM items WHERE id = ?", (alone,)).fetchone()
    assert stamp[0] == 0


@pytest.fixture
def providers(home):
    """The feed and folder providers registered as the gateway registers them, over this home's
    store; the registry is process-global, so they are taken out again."""
    from personalclaw.knowledge_providers import registry as prov_registry
    from personalclaw.knowledge_providers.dir_source import DirSourceProvider
    from personalclaw.knowledge_providers.feed_source import FeedSourceProvider

    store = knowledge_store()
    made = (FeedSourceProvider(store), DirSourceProvider(store))
    for prov in made:
        prov_registry.register_provider(prov)
    try:
        yield store
    finally:
        for prov in made:
            prov_registry.unregister_provider(prov.name)


FEED_SPEC = {"kind": "rss", "url": "https://feeds.example.com/a.xml"}


@pytest.mark.asyncio
async def test_a_source_made_through_the_api_keeps_the_listed_it_was_sent(
    home, providers, tmp_path
):
    notes, quiet = tmp_path / "notes", tmp_path / "quiet"
    notes.mkdir()
    quiet.mkdir()
    async with client(home, knowledge=providers) as c:
        catalog = (await (await c.get("/api/knowledge/sources")).json())["kinds"]
        assert {k["form"]: k["listed_by_default"] for k in catalog} == {"feed": True, "dir": False}
        made = {}
        for name, provider, spec, listed in (
            ("Notes", "watched-dir", {"path": str(notes)}, True),
            ("News", "watched-feed", FEED_SPEC, False),
            ("Quiet", "watched-dir", {"path": str(quiet)}, None),
        ):
            body = {"name": name, "provider": provider, "spec": spec}
            if listed is not None:
                body["listed"] = listed
            answer = await c.post("/api/knowledge/sources", json=body)
            assert answer.status == 201, await answer.text()
            made[name] = (await answer.json())["source"]
    shown = {
        n: (s["listed"], s["lists_its_files"], s["listed_by_default"]) for n, s in made.items()
    }
    assert shown == {
        "Notes": (True, True, False),
        "News": (False, False, True),
        "Quiet": (None, False, False),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["true", "false", 1, 0])
async def test_a_listed_sent_as_text_or_a_number_is_refused_and_changes_nothing(
    home, providers, value
):
    async with client(home, knowledge=providers) as c:
        answer = await c.post(
            "/api/knowledge/sources",
            json={"name": "News", "provider": "watched-feed", "spec": FEED_SPEC, "listed": value},
        )
        assert answer.status == 400
        assert "listed must be true or false" in (await answer.json())["error"]
        assert providers.list_sources() == []
        source = providers.create_source(name="Code", provider="watched-dir", kind="dir")
        answer = await c.patch(f"/api/knowledge/sources/{source}", json={"listed": value})
        assert answer.status == 400
        assert "listed must be true or false" in (await answer.json())["error"]
    assert providers.get_source(source)["listed"] is None


async def _facets_open_what_they_count(c, **query: str) -> None:
    """Each count the Library's facets show is the number of rows picking that value lists."""
    body = await (await c.get("/api/library", params=query)).json()
    for facet, counts in body["facets"].items():
        for value, count in counts.items():
            if not value:
                continue
            opened = await (await c.get("/api/library", params={**query, facet: value})).json()
            assert opened["total"] == count, (query, facet, value, count)


@pytest.mark.asyncio
async def test_an_indexed_file_is_found_where_it_is_named_and_not_where_it_is_browsed(home):
    store = knowledge_store()
    folder = store.create_source(name="Scripts", provider="watched-dir", kind="dir")
    script = _sighting(
        store, folder, "watched-dir", "backup.py", "nightly zfs snapshot", "gist", tags=["ops"]
    )
    mine = note("Runbook", "restore steps", tags=["ops"])
    homelab = project("Homelab")
    store.add_mention(script, store.add_entity("NAS", "device"))
    shelf = store.create_collection(name="Homelab bits")
    assert store.add_to_collection(shelf, script) and store.add_to_collection(shelf, mine)
    smart = store.create_collection(name="Snapshots", kind="smart", query="snapshot")
    assert store.set_favorited(script, True)
    ref = f"knowledge:{script}"
    async with client(home, knowledge=store) as c:
        moved = await c.patch(f"/api/knowledge/items/{script}", json={"project_id": homelab})
        assert moved.status == 200, await moved.text()
        row = (await (await c.get("/api/library", params={"q": "zfs"})).json())["items"][0]
        assert row["ref"] == ref
        for named in (
            {"q": "zfs"},
            {"source": folder},
            {"entity": "NAS"},
            {"collection": smart},
            {"state": "pinned"},
            {"project": homelab},
        ):
            assert await _refs(c, **named) == [ref], named
        assert await _refs(c, collection=shelf) == sorted([ref, f"knowledge:{mine}"])
        for browsed in (
            {},
            {"kind": row["kind"]},
            {"made": row["made"]},
            {"store": row["store"]},
            {"state": row["read"]},
            {"tag": "ops"},
        ):
            assert ref not in await _refs(c, **browsed), browsed
        for query in ({}, {"q": "snapshot"}, {"collection": shelf}, {"project": homelab}):
            await _facets_open_what_they_count(c, **query)
        home_read = await _home(c)
        assert [i["id"] for i in home_read["favorites"]] == [script]
        assert script not in {i["id"] for i in home_read["recently_added"]}
        for listed in home_read["collections"]:
            opened = await (await c.get("/api/library", params={"collection": listed["id"]})).json()
            assert opened["total"] == listed["count"], listed
        tags = (await (await c.get("/api/knowledge/tag-tree")).json())["tags"]
        ops = next(t for t in tags if t["name"] == "ops")
        assert (ops["usage_count"], ops["listed_count"]) == (2, 1)
        assert await _refs(c, tag="ops") == [f"knowledge:{mine}"]


@pytest.mark.asyncio
async def test_the_stats_count_ready_items_over_the_rows_they_count(home, monkeypatch):
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    mine = note("Groceries")
    store.db.execute("UPDATE items SET embedding = ? WHERE id IN (?, ?)", (b"\x00", code, mine))
    embedder = SimpleNamespace(is_available=lambda: True, model_name="test-embedder")
    monkeypatch.setattr("personalclaw.dashboard.handlers.knowledge._embedder", lambda: embedder)
    async with client(home, knowledge=store) as c:
        stats = await (await c.get("/api/knowledge/stats")).json()
    assert (stats["items"], stats["indexed_items"]) == (1, 1)
    assert stats["embeddings"]["embedded_items"] == 1


def test_a_file_its_folder_archived_is_no_longer_counted_as_one_search_reaches(home):
    """A watched folder's file deleted on disk is archived by its source, and search no longer
    reaches it, so the indexed files the stats count leave it out."""
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    gone = _sighting(store, folder, "watched-dir", "old.py", "def old(): pass", "gist")
    assert store.get_stats()["indexed_items"] == 2
    assert store.archive_source_item(gone)
    assert store.get_stats()["indexed_items"] == 1


def test_an_indexed_file_is_counted_on_its_own_shelf():
    from personalclaw.knowledge import searchability as s
    from personalclaw.knowledge.artifact_ingest import ARTIFACT_ITEM_TYPE

    assert s.shelf_of("gist", "", listed=False) == s.INDEXED_SHELF
    assert s.shelf_of(ARTIFACT_ITEM_TYPE, "", listed=False) == s.ARTIFACT_SHELF
    assert s.shelf_of("note", "") == s.LIBRARY_SHELF
    summary = s.reach_summary(s.NOT_INDEXED, 2, {s.INDEXED_SHELF: 1, s.ARTIFACT_SHELF: 1})
    assert summary.startswith("2 items, 1 artifact and 1 indexed file have no embeddings"), summary


def test_a_reader_of_an_older_file_shelves_each_row_by_the_columns_the_file_has():
    from personalclaw.knowledge import searchability as s

    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sources (id TEXT PRIMARY KEY, kind TEXT)")
    db.execute(
        "CREATE TABLE items (id TEXT, title TEXT, file_metadata TEXT, item_type TEXT, kind TEXT, "
        "source_id TEXT)"
    )
    db.execute("INSERT INTO sources VALUES ('src-dir', 'dir'), ('src-feed', 'feed')")
    db.executemany(
        "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("code", "app.py", "{}", "gist", "", "src-dir"),
            ("post", "Release notes", "not json", "bookmark", "", "src-feed"),
            ("mine", "Groceries", None, "note", "", None),
        ],
    )

    def shelves(sources: list[str]) -> dict[str, str]:
        present = [r[1] for r in db.execute("PRAGMA table_info(items)")]
        select = s.row_select(present, sources)
        records = [tuple(r) for r in db.execute(f"SELECT {select} FROM items ORDER BY id")]
        return {r.item_id: r.shelf for r in s.rows_from(records, model_bound=False)}

    columns = [r[1] for r in db.execute("PRAGMA table_info(sources)")]
    assert shelves(columns) == {
        "code": s.INDEXED_SHELF,
        "mine": s.LIBRARY_SHELF,
        "post": s.LIBRARY_SHELF,
    }
    assert set(shelves([]).values()) == {s.LIBRARY_SHELF}


def _stamps(store) -> dict[str, int | None]:
    return {r[0]: r[1] for r in store.db.execute("SELECT id, source_listed FROM items")}


def _carriers(store, item_id: str) -> list[str]:
    row = store.db.execute("SELECT file_metadata FROM items WHERE id = ?", (item_id,)).fetchone()
    return json.loads(row[0] or "{}").get("also_seen_in", [])


@pytest.mark.asyncio
async def test_an_undo_keeps_a_removals_stamp_and_a_carrier_written_since(home):
    """An undo puts items back as the snapshot held them, and the Library's answer for each as it
    is now: a file of a hidden source removed since stays found, not listed; a story a removed
    followed feed carried stays listed; and a story a followed feed carried since stays listed."""
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    pack = store.create_source(name="Stories", provider="story-pack", kind="external")
    feed = store.create_source(name="Front page", provider="watched-feed", kind="feed")
    later = store.create_source(name="Evening paper", provider="watched-feed", kind="feed")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    carried = _sighting(store, pack, "story-pack", "A story", "story text", "bookmark")
    picked = _sighting(store, pack, "story-pack", "Another story", "more text", "bookmark")
    assert store.record_also_seen_in(carried, feed)
    snapshot = store.snapshot_items([code, carried, picked])
    assert store.record_also_seen_in(picked, later)
    for source in (folder, feed):
        assert store.delete_source(source)
    store.restore_items_snapshot(snapshot)
    assert _stamps(store) == {code: 0, carried: 1, picked: None}
    assert _carriers(store, picked) == [later]
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == sorted(f"knowledge:{i}" for i in (carried, picked))
        assert f"knowledge:{code}" in await _refs(c, q="handler")


@pytest.mark.asyncio
async def test_an_undo_that_adds_a_removed_sources_file_again_stamps_it_as_its_siblings(home):
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    sibling = _sighting(store, folder, "watched-dir", "util.py", "def helper(): pass", "gist")
    snapshot = store.snapshot_items([code])
    store.delete_item(code)
    assert store.delete_source(folder)
    store.restore_items_snapshot(snapshot)
    assert _stamps(store) == {code: 0, sibling: 0}
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == []
        assert f"knowledge:{code}" in await _refs(c, q="handler")


@pytest.mark.asyncio
async def test_an_undo_that_adds_again_a_story_a_removed_feed_carried_keeps_it_listed(home):
    """A hidden source's story a followed feed carried, deleted and then put back by an undo after
    the feed is removed, stays listed: the feed's removal stamped listed what it carried, and the
    story takes that stamp though it was not there to receive it."""
    store = knowledge_store()
    pack = store.create_source(name="Stories", provider="story-pack", kind="external")
    feed = store.create_source(name="Front page", provider="watched-feed", kind="feed")
    story = _sighting(store, pack, "story-pack", "A story", "story text", "bookmark")
    assert store.record_also_seen_in(story, feed)
    snapshot = store.snapshot_items([story])
    store.delete_item(story)
    assert store.delete_source(feed)
    store.restore_items_snapshot(snapshot)
    assert _stamps(store) == {story: 1}
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == [f"knowledge:{story}"]


@pytest.mark.asyncio
async def test_an_undo_never_lowers_a_stamp_a_removal_raised_since_the_snapshot(home):
    """A hidden source's story a followed feed carried is stamped 0 when the hidden source goes, and
    1 when the feed goes after the snapshot. The undo keeps the 1: the snapshot's 0 put back would
    leave the story off the list with no source left to list it."""
    store = knowledge_store()
    pack = store.create_source(name="Stories", provider="story-pack", kind="external")
    feed = store.create_source(name="Front page", provider="watched-feed", kind="feed")
    story = _sighting(store, pack, "story-pack", "A story", "story text", "bookmark")
    assert store.record_also_seen_in(story, feed)
    assert store.delete_source(pack)
    snapshot = store.snapshot_items([story])
    assert _stamps(store) == {story: 0}
    assert store.delete_source(feed)
    assert _stamps(store) == {story: 1}
    store.restore_items_snapshot(snapshot)
    assert _stamps(store) == {story: 1}
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == [f"knowledge:{story}"]


@pytest.mark.asyncio
async def test_an_undo_of_a_note_with_no_source_keeps_its_stamp_null_and_lists_it(home):
    """A note no source brought in has no stamp, live or in the snapshot, and no stamp is what
    lists an item with no source. The undo keeps it NULL, not 0, which would leave the note off the
    list."""
    store = knowledge_store()
    mine = note("Groceries")
    snapshot = store.snapshot_items([mine])
    store.update_item(mine, title="Groceries for the week")
    store.restore_items_snapshot(snapshot)
    assert store.get_item(mine)["title"] == "Groceries"
    assert _stamps(store) == {mine: None}
    async with client(home, knowledge=store) as c:
        assert await _refs(c) == [f"knowledge:{mine}"]


def _no_embedder(monkeypatch) -> None:
    monkeypatch.setattr("personalclaw.dashboard.handlers.knowledge._embedder", lambda: None)


@pytest.mark.asyncio
async def test_the_graph_counts_every_row_it_builds_from_and_the_library_the_rows_it_lists(
    home, monkeypatch
):
    """The graph builds from every item, the indexed files too, so its tally counts them; the
    Library settings row beside the listed counts gets the listed half."""
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    store.db.execute(
        "UPDATE items SET processing_status = '', file_metadata = json_set("
        "CASE WHEN json_valid(file_metadata) THEN file_metadata ELSE '{}' END, "
        "'$.node_phases.entities.status', 'failed') WHERE id = ?",
        (code,),
    )
    _no_embedder(monkeypatch)
    monkeypatch.setattr(
        "personalclaw.providers.provider_bridge.can_resolve_use_case", lambda _use_case: False
    )
    async with client(home, knowledge=store) as c:
        enrichment = (await (await c.get("/api/knowledge/stats")).json())["enrichment"]
    assert enrichment["model_available"] is False
    assert enrichment["entities"]["failed"] == 1, "the graph says the file's extraction failed"
    assert enrichment["entities_listed"] == {
        "ran": 0,
        "failed": 0,
        "running": 0,
        "skipped": 0,
        "not_run": 0,
    }


@pytest.mark.asyncio
async def test_the_stats_count_stale_vectors_apart_by_what_the_library_lists(home, monkeypatch):
    from personalclaw.knowledge.searchability import INDEXED_SHELF, LIBRARY_SHELF

    store = knowledge_store()
    rows = [SimpleNamespace(shelf=s) for s in (LIBRARY_SHELF, INDEXED_SHELF, INDEXED_SHELF)]
    monkeypatch.setattr(store, "stale_vector_item_rows", lambda **_kw: rows)
    embedder = SimpleNamespace(is_available=lambda: True, model_name="test-embedder")
    monkeypatch.setattr("personalclaw.dashboard.handlers.knowledge._embedder", lambda: embedder)
    async with client(home, knowledge=store) as c:
        embeddings = (await (await c.get("/api/knowledge/stats")).json())["embeddings"]
    assert (embeddings["stale_items"], embeddings["stale_indexed_items"]) == (1, 2)


@pytest.mark.asyncio
async def test_an_artifacts_stale_mirror_alone_still_asks_for_the_re_index(home, monkeypatch):
    """An artifact's search mirror is indexed, not listed: a stale one counts with the indexed
    files, so the re-index is still offered when it is the only stale vector."""
    from personalclaw.knowledge.searchability import ARTIFACT_SHELF

    store = knowledge_store()
    rows = [SimpleNamespace(shelf=ARTIFACT_SHELF)]
    monkeypatch.setattr(store, "stale_vector_item_rows", lambda **_kw: rows)
    embedder = SimpleNamespace(is_available=lambda: True, model_name="test-embedder")
    monkeypatch.setattr("personalclaw.dashboard.handlers.knowledge._embedder", lambda: embedder)
    async with client(home, knowledge=store) as c:
        embeddings = (await (await c.get("/api/knowledge/stats")).json())["embeddings"]
    assert (embeddings["stale_items"], embeddings["stale_indexed_items"]) == (0, 1)


@pytest.mark.asyncio
async def test_an_indexed_file_is_found_by_its_address_and_a_feed_lists_what_it_carried(home):
    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    pack = store.create_source(name="Stories", provider="story-pack", kind="external")
    feed = store.create_source(name="Front page", provider="watched-feed", kind="feed")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    story = _sighting(store, pack, "story-pack", "A story", "story text", "bookmark")
    assert store.record_also_seen_in(story, feed)
    mine = note("Groceries")
    ref = f"knowledge:{code}"
    async with client(home, knowledge=store) as c:
        assert await _refs(c, item=ref) == [ref]
        assert await _refs(c, item=f"knowledge:{mine}") == [f"knowledge:{mine}"]
        assert await _refs(c) == sorted([f"knowledge:{mine}", f"knowledge:{story}"])
        assert await _refs(c, source=feed) == [f"knowledge:{story}"]
        assert await _refs(c, source=pack) == [f"knowledge:{story}"]
        await _facets_open_what_they_count(c, source=feed)


@pytest.mark.asyncio
async def test_a_home_of_indexed_files_only_has_knowledge_and_says_both_counts(home, monkeypatch):
    from personalclaw.inbound import tools as inbound_tools
    from personalclaw.legibility import discover

    stats = {"items": 0, "indexed_items": 5000}
    state = SimpleNamespace(knowledge_store=SimpleNamespace(get_stats=lambda: stats))
    assert discover._engaged_knowledge(state) is True
    monkeypatch.setattr("personalclaw.knowledge.get_knowledge_store", lambda: state.knowledge_store)
    status = await inbound_tools._status({}, None)
    assert "knowledge items: 0 listed, 5,000 indexed" in status.splitlines(), status
    stats["indexed_items"] = 0
    assert discover._engaged_knowledge(state) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["all", "missing"])
async def test_reading_again_says_how_many_of_what_it_queued_are_indexed_files(
    home, monkeypatch, scope
):
    from aiohttp import web
    from aiohttp.test_utils import make_mocked_request

    from personalclaw.dashboard.handlers import knowledge as handlers

    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    note("Groceries")
    monkeypatch.setattr(
        "personalclaw.providers.provider_bridge.can_resolve_use_case", lambda _use_case: True
    )
    queued: list[str] = []
    app = web.Application()
    app["state"] = SimpleNamespace(
        knowledge_store=store,
        knowledge_ingest_queue=lambda: SimpleNamespace(
            enqueue=queued.append, enqueue_background=queued.append
        ),
    )
    request = make_mocked_request("POST", "/api/knowledge/regenerate-intelligence", app=app)

    async def _body():
        return {"scope": scope}

    request.json = _body
    answer = json.loads((await handlers.regenerate_intelligence(request)).body)
    assert (answer["queued"], answer["queued_indexed"]) == (2, 1)
    assert len(queued) == 2


def test_a_merge_that_would_leave_what_it_folds_in_off_the_list_says_so(home):
    from personalclaw.knowledge import restructure

    store = knowledge_store()
    folder = store.create_source(name="Code", provider="watched-dir", kind="dir")
    code = _sighting(store, folder, "watched-dir", "app.py", "def handler(): pass", "gist")
    mine = note("Groceries")
    warned = list(restructure.plan(store, "merge", code, {"merge_id": mine}).breaks)
    assert [(b.kind, b.relinkable) for b in warned if b.kind == "listing"] == [("listing", False)]
    assert "Merge the other way round to keep it listed" in warned[-1].message
    other_way = restructure.plan(store, "merge", mine, {"merge_id": code})
    assert "listing" not in {b.kind for b in other_way.breaks}
